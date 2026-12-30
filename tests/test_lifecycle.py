import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import toolchains
from studio.config import ConfigError, load_config
from studio.lifecycle import check_commands, image_build_command, native_command, run
from test_config import CONFIG, MACOS

MULTI_COMPONENT_CONFIG = '''schema: 1
product: example
repository: studio/example
owner_repository: studio/release-engineering
components:
  - id: web-config
    kind: pnpm
    path: .
  - id: web-tokens
    kind: pnpm
    path: packages/tokens
development:
  component: web-config
release: {}
'''


WEAR_PROJECT_CONFIG = '''schema: 1
product: example
repository: studio/example
owner_repository: studio/release-engineering
components:
  - id: wear
    kind: gradle
    path: app/wear
release: {}
'''


def fake_tool(name):
    return f'/tools/{name}'


def fake_config(name):
    return f'/standard/{name}'


def fake_eslint_config(kind, frameworks):
    return f'/standard/eslint.{kind}.{"-".join(sorted(frameworks)) or "plain"}.config.mjs'


@patch('studio.lifecycle.tool_path', fake_tool)
@patch('studio.lifecycle.lint_config', fake_config)
@patch('studio.toolchains.lint_config', fake_config)
@patch('studio.toolchains._install_prettier', lambda: Path('/fmt/node_modules/prettier/bin/prettier.cjs'))
@patch('studio.lifecycle.eslint_config', fake_eslint_config)
@patch('studio.lifecycle.toolchains.node_modules', lambda: '/tools/node_modules')
@patch('studio.lifecycle.toolchains.prettier_plugins', lambda modules: ['--plugin', f'{modules}/astro.js'])
class LifecycleTests(unittest.TestCase):
    def test_validation_build_does_not_require_a_signing_credential(self):
        command = native_command({'kind': 'macos', 'project': 'App.xcodeproj', 'scheme': 'App', 'build': {'configuration': 'Release'}}, 'build')
        self.assertIn('CODE_SIGNING_ALLOWED=NO', command)
        self.assertIn('CODE_SIGNING_REQUIRED=NO', command)
        self.assertIn('Release', command)

    def test_native_build_commands_bound_parallelism(self):
        self.assertEqual(native_command({'kind': 'swiftpm', 'build': {'configuration': 'release'}}, 'build'), ['swift', 'build', '-c', 'release', '--jobs', '2'])
        self.assertEqual(native_command({'kind': 'pnpm'}, 'build'), ['pnpm', 'run', 'build'])
        self.assertEqual(native_command({'kind': 'gradle'}, 'build'), ['./gradlew', 'assemble', '--max-workers=2', '--no-daemon'])
        self.assertIn('bundleRelease', native_command({'kind': 'gradle', 'distribution': 'play'}, 'build'))
        self.assertIn('bundleGmsRelease', native_command({'kind': 'gradle', 'distribution': 'play', 'release_variant': 'gmsRelease'}, 'build'))

    def test_macos_checks_come_from_the_kind_with_shared_configs(self):
        component = {'id': 'app', 'kind': 'macos', 'project': 'Curfew.xcodeproj', 'scheme': 'Curfew', 'test_plan': 'Curfew'}
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'App.swift').write_text('let value = 1\n')
            commands = check_commands(component, Path(directory))
        # --config, unlike --base-config, ignores any .swiftformat a product commits.
        self.assertEqual(commands[0][:4], ['/tools/swiftformat', '--lint', '--config', '/standard/swiftformat'])
        self.assertEqual(commands[0][-1], '.')
        self.assertEqual(commands[1][:5], ['/tools/swiftlint', 'lint', '--strict', '--config', '/standard/swiftlint.yml'])
        self.assertEqual(commands[2][:2], ['xcodebuild', 'test'])
        self.assertIn('-testPlan', commands[2])
        self.assertIn('platform=macOS', commands[2])
        self.assertEqual(commands[3][-1], 'build')

    def test_ios_checks_test_on_the_pinned_simulator_and_build_unsigned(self):
        component = {'id': 'phone', 'kind': 'ios', 'project': 'App.xcodeproj', 'scheme': 'App', 'test_plan': 'AppTests'}
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'App.swift').write_text('let value = 1\n')
            commands = check_commands(component, Path(directory))
        self.assertEqual(commands[0][:2], ['/tools/swiftformat', '--lint'])
        self.assertEqual(commands[1][:3], ['/tools/swiftlint', 'lint', '--strict'])
        test = commands[2]
        self.assertEqual(test[:2], ['xcodebuild', 'test'])
        self.assertEqual(test[test.index('-destination') + 1], 'platform=iOS Simulator,name=iPhone 17,OS=latest')
        self.assertIn('-testPlan', test)
        self.assertIn('CODE_SIGNING_ALLOWED=NO', test)
        build = commands[3]
        self.assertEqual(build[build.index('-destination') + 1], 'generic/platform=iOS Simulator')
        self.assertIn('CODE_SIGNING_ALLOWED=NO', build)
        self.assertEqual(native_command(component, 'setup'), ['xcodebuild', '-resolvePackageDependencies', '-project', 'App.xcodeproj', '-scheme', 'App'])

    def test_lanes_build_and_test_apple_apps_with_their_staging_settings(self):
        component = {'id': 'app', 'kind': 'macos', 'project': 'App.xcodeproj', 'scheme': 'App',
                     'build_settings': {'staging': {'API_ORIGIN': 'https://staging.example.com'}, 'production': {'API_ORIGIN': 'https://example.com'}}}
        with tempfile.TemporaryDirectory() as directory:
            commands = check_commands(component, Path(directory))
        for command in (commands[-2], commands[-1], native_command(component, 'build')):
            self.assertIn('API_ORIGIN=https://staging.example.com', command)
            self.assertNotIn('API_ORIGIN=https://example.com', command)

    def test_swiftpm_gradle_and_web_checks_are_fixed_per_kind(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'Kit.swift').write_text('let value = 1\n')
            swift = check_commands({'id': 'kit', 'kind': 'swiftpm'}, Path(directory))
        self.assertEqual(swift[2], ['swift', 'test', '--jobs', '2'])
        self.assertEqual(swift[3], ['swift', 'build', '-c', 'release', '--jobs', '2'])
        gradle = check_commands({'id': 'app', 'kind': 'gradle'})
        self.assertEqual(gradle[0][:6], ['java', '-Xmx512m', '-jar', '/tools/ktlint', '--editorconfig', '/standard/ktlint.editorconfig'])
        self.assertEqual(gradle[1][:7], ['java', '-jar', '/tools/detekt', '--config', '/standard/detekt.yml',
                                         '--analysis-mode', 'full'])
        self.assertIn('**/build/**', gradle[1][gradle[1].index('--excludes') + 1].split(','))
        # detekt matches excludes against the path below the working directory, where
        # **/ needs at least one parent, so a top-level generated tree needs its own pattern.
        detekt_excludes = check_commands({'id': 'app', 'kind': 'gradle'}, generated=('src/gen',))[1]
        detekt_excludes = detekt_excludes[detekt_excludes.index('--excludes') + 1].split(',')
        self.assertIn('generated/**', detekt_excludes)
        self.assertIn('build/**', detekt_excludes)
        self.assertIn('src/gen/**', detekt_excludes)
        self.assertEqual(gradle[2], ['./gradlew', 'check', '--init-script', '/standard/verification.init.gradle',
                                     '--max-workers=2', '--no-daemon'])
        package = tempfile.TemporaryDirectory()
        self.addCleanup(package.cleanup)
        (Path(package.name) / 'package.json').write_text(
            '{"scripts": {"typecheck": "tsc", "test": "vitest run", "build": "vite build"}}')
        for kind in ('pnpm', 'cloudflare-worker', 'static-site'):
            web = check_commands({'id': 'web', 'kind': kind, 'frameworks': ['next']}, Path(package.name))
            # eslint-plugin-astro finds jsx-a11y and the TypeScript parser from the working
            # directory, so the engine's own packages must be on Node's fallback path.
            self.assertEqual(web[0][:5], ['env', 'NODE_PATH=/tools/node_modules', '/tools/eslint', '--config',
                                          f'/standard/eslint.{kind}.next.config.mjs'])
            # A component whose sources are all shell, Rust or Markdown has nothing for ESLint,
            # and that is not a failure.
            self.assertIn('--no-error-on-unmatched-pattern', web[0])
            # The lane checks with exactly the Prettier invocation that ./run format writes with.
            expected = toolchains.formatter('prettier', check=True)
            self.assertEqual(web[1][:len(expected) - 1], expected[:-1])
            self.assertIn('--no-editorconfig', web[1])
            self.assertEqual(web[1][web[1].index('--plugin') + 1], '/fmt/node_modules/astro.js')
            # --skip-infer keeps the engine's pinned Turbo even when the product installs its own.
            self.assertEqual(web[2], ['/tools/turbo', '--skip-infer', 'run', 'typecheck', 'test', 'build',
                                      '--single-package', '--concurrency=2'])
            # Every web product fails on a known high-severity advisory in what it ships.
            self.assertEqual(web[-1], ['pnpm', 'audit', '--prod', '--audit-level', 'high'])

    def test_lint_and_format_checks_skip_every_git_ignored_path(self):
        # cf writes .cloudflare/ inside a Worker, and a product ignores it in Git rather than in any lint config.
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            worker = repository / 'web/worker'
            files = {'.gitignore': 'web/worker/.cloudflare/\n*.local.js\n', 'web/worker/.gitignore': 'scratch/\n',
                     'web/worker/package.json': '{}', 'web/worker/src/index.ts': 'export {}\n',
                     'web/worker/.cloudflare/output/v1/bundle.js': 'var x\n', 'web/worker/scratch/a.py': 'x = 1\n',
                     'web/worker/src/debug.local.js': 'var y\n', 'web/worker/tools/check.py': 'x = 1\n'}
            for relative, text in files.items():
                (repository / relative).parent.mkdir(parents=True, exist_ok=True)
                (repository / relative).write_text(text)
            subprocess.run(['git', 'init', '-q', str(repository)], check=True)
            for kind in ('cloudflare-worker', 'scripts'):
                with self.subTest(kind=kind):
                    commands = check_commands({'id': 'license', 'kind': kind, 'path': 'web/worker'}, worker)
                    eslint, prettier = commands[0], commands[1]
                    ignored = {eslint[index + 1] for index, argument in enumerate(eslint) if argument == '--ignore-pattern'}
                    self.assertTrue({'.cloudflare/**', 'scratch/**', 'src/debug.local.js'} <= ignored, ignored)
                    self.assertTrue({'!.cloudflare/**', '!scratch/**', '!src/debug.local.js'} <= set(prettier), prettier)
                    self.assertFalse(any('src/index.ts' in pattern or 'tools' in pattern for pattern in ignored))
                    if kind == 'scripts':
                        ruff = next(command for command in commands if command[0] == '/tools/ruff')
                        self.assertEqual(ruff[-1:], ['tools/check.py'])

    def test_lint_and_format_checks_skip_docs_json_beside_docs_site_json(self):
        with tempfile.TemporaryDirectory() as directory:
            site = Path(directory)
            files = {
                'package.json': '{}',
                'docs.site.json': '{}\n',
                'docs.json': '{}\n',
                'nested/docs.site.json': '{}\n',
                'nested/docs.json': '{}\n',
                'standalone/docs.json': '{}\n',
            }
            for relative, text in files.items():
                (site / relative).parent.mkdir(parents=True, exist_ok=True)
                (site / relative).write_text(text)
            commands = check_commands({'id': 'docs', 'kind': 'static-site'}, site)
            eslint, prettier = commands[0], commands[1]
            ignored = {eslint[index + 1] for index, argument in enumerate(eslint) if argument == '--ignore-pattern'}
            self.assertTrue({'docs.json', 'nested/docs.json'} <= ignored, ignored)
            self.assertTrue({'!docs.json', '!nested/docs.json'} <= set(prettier), prettier)
            self.assertNotIn('standalone/docs.json', ignored)
            self.assertNotIn('!standalone/docs.json', prettier)

    def turbo(self, files):
        with tempfile.TemporaryDirectory() as directory:
            for relative, text in files.items():
                (Path(directory) / relative).parent.mkdir(parents=True, exist_ok=True)
                (Path(directory) / relative).write_text(text)
            commands = check_commands({'id': 'web', 'kind': 'cloudflare-worker'}, Path(directory))
        self.assertEqual(commands[-1], ['pnpm', 'audit', '--prod', '--audit-level', 'high'])
        return next((command for command in commands if command[0] == '/tools/turbo'), None)

    def test_a_package_runs_only_the_tasks_it_has_scripts_for(self):
        # Curfew's license Worker has typecheck and test scripts and nothing to build.
        worker = self.turbo({'package.json': '{"scripts": {"test": "vitest run", "typecheck": "tsc", "dev": "cf dev"}}'})
        self.assertEqual(worker, ['/tools/turbo', '--skip-infer', 'run', 'typecheck', 'test', '--single-package',
                                  '--concurrency=2'])
        self.assertIsNone(self.turbo({'package.json': '{"scripts": {"dev": "cf dev"}}'}))
        self.assertIsNone(self.turbo({'package.json': '{}'}))

    def test_a_workspace_runs_the_tasks_turbo_defines_for_its_packages(self):
        workspace = {'package.json': '{"scripts": {"test": "node --test", "build": "pnpm -r build"}}',
                     'pnpm-workspace.yaml': 'packages:\n  - apps/*\n  - "!apps/legacy"\n',
                     'apps/site/package.json': '{"scripts": {"build": "astro build"}}',
                     'apps/legacy/package.json': '{"scripts": {"typecheck": "tsc"}}',
                     'turbo.json': '{\n  // Root tests run as //#test.\n  "tasks": {"build": {}, "//#test": {}}\n}\n'}
        self.assertEqual(self.turbo(workspace), ['/tools/turbo', '--skip-infer', 'run', 'test', 'build', '--concurrency=2'])
        # A root script reaches Turbo only through a //# task, so an undeclared one is not a task.
        workspace['turbo.json'] = '{"tasks": {"build": {}}}'
        self.assertEqual(self.turbo(workspace), ['/tools/turbo', '--skip-infer', 'run', 'build', '--concurrency=2'])

    def test_a_workspace_of_only_the_root_package_is_a_single_package(self):
        # Curfew Sync keeps pnpm-workspace.yaml for pnpm settings and lists only itself.
        for listed in ("'.'", '"./"'):
            with self.subTest(listed=listed):
                sync = {'package.json': '{"scripts": {"test": "vitest run", "typecheck": "tsc"}}',
                        'pnpm-workspace.yaml': f'packages:\n  - {listed}\nallowBuilds:\n  esbuild: true\n',
                        'turbo.json': '{"tasks": {"typecheck": {}, "test": {}, "build": {}}}'}
                self.assertEqual(self.turbo(sync), ['/tools/turbo', '--skip-infer', 'run', 'typecheck', 'test',
                                                    '--single-package', '--concurrency=2'])

    def test_a_workspace_without_turbo_json_runs_its_package_scripts(self):
        # Curfew's landing site is a pnpm workspace with no turbo.json, and only a build script.
        landing = {'package.json': '{"scripts": {"build": "astro build", "dev": "astro dev"}}',
                   'pnpm-workspace.yaml': 'packages:\n  - hosting\n', 'hosting/package.json': '{"name": "hosting"}'}
        self.assertEqual(self.turbo(landing), ['/tools/turbo', '--skip-infer', 'run', 'build',
                                               '--experimental-allow-no-turbo-json', '--concurrency=2'])

    def test_nested_components_split_one_workspace_without_running_a_package_twice(self):
        # Docket is one pnpm workspace whose deployable apps are their own components.
        from studio.config import load_config
        from studio.lifecycle import run
        files = {'package.json': '{"scripts": {"test": "node --test repo", "typecheck": "tsc"}}',
                 'pnpm-workspace.yaml': 'packages:\n  - apps/*\n  - packages/*\n',
                 'turbo.json': '{"tasks": {"typecheck": {}, "test": {}, "build": {}, "//#test": {}}}',
                 'apps/api/package.json': '{"scripts": {"test": "vitest run", "build": "tsc"}}',
                 'apps/web/package.json': '{"scripts": {"typecheck": "tsc", "build": "next build"}}',
                 'packages/ui/package.json': '{"scripts": {"typecheck": "tsc", "test": "vitest run"}}',
                 'studio.yaml': 'schema: 1\nproduct: docket\nrepository: o/docket\nowner_repository: o/docket\n'
                                'components:\n  - {id: workspace, kind: pnpm, path: .}\n'
                                '  - {id: api, kind: cloudflare-worker, path: apps/api}\n'
                                '  - {id: web, kind: cloudflare-worker, path: apps/web}\nrelease: {}\n'}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for relative, text in files.items():
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text(text)
            config = load_config(root / 'studio.yaml')
            calls = {}
            for component in ('workspace', 'api', 'web'):
                commands = []
                run(config, 'check', component=component, gate=False,
                    runner=lambda argv, cwd: commands.append((argv, cwd)) or 0)
                calls[component] = commands
        def turbo(component):
            return next(argv for argv, _ in calls[component] if argv[0] == '/tools/turbo')
        self.assertEqual(turbo('workspace'), ['/tools/turbo', '--skip-infer', 'run', 'typecheck', 'test',
                                              '--filter=//', '--filter=./packages/ui', '--concurrency=2'])
        self.assertEqual(turbo('api'), ['/tools/turbo', '--skip-infer', 'run', 'test', 'build', '--cwd', str(root),
                                        '--filter=./apps/api', '--concurrency=2'])
        self.assertEqual(turbo('web'), ['/tools/turbo', '--skip-infer', 'run', 'typecheck', 'build', '--cwd', str(root),
                                        '--filter=./apps/web', '--concurrency=2'])
        lint = next(argv for argv, _ in calls['workspace'] if 'eslint' in ' '.join(argv))
        ignored = [lint[index + 1] for index, value in enumerate(lint) if value == '--ignore-pattern']
        self.assertIn('apps/api/**', ignored)
        self.assertIn('apps/web/**', ignored)
        api_lint = next(argv for argv, _ in calls['api'] if 'eslint' in ' '.join(argv))
        self.assertNotIn('apps/web/**', api_lint)

    def test_cloud_run_checks_its_image_and_its_node_sources_only_when_it_has_them(self):
        pins = {'node': '24.20.0', 'pnpm': '12.11.2'}
        with tempfile.TemporaryDirectory() as directory, patch('studio.toolchains.load', return_value=pins):
            root = Path(directory)
            (root / 'server').mkdir()
            service = {'id': 'server', 'kind': 'cloud-run', 'path': 'server', 'build': {'dockerfile': 'Dockerfile'}}
            # A Gradle or plain Docker service has no Node sources, so it gets no Node linters
            # and no pnpm install; its image build runs every native build and test it declares.
            self.assertEqual(check_commands(service, root / 'server'), [])
            self.assertEqual(native_command(service, 'setup', root=root / 'server'), ['docker', 'version'])
            self.assertEqual(native_command(service, 'build', root=root / 'server'), image_build_command(service))
            (root / 'server' / 'package.json').write_text('{}')
            commands = check_commands(service, root / 'server')
            self.assertEqual(commands[0][2:5], ['/tools/eslint', '--config', '/standard/eslint.cloud-run.plain.config.mjs'])
            self.assertEqual(native_command(service, 'setup', root=root / 'server'), ['pnpm', 'install', '--frozen-lockfile'])
            self.assertEqual(native_command(service, 'build', root=root / 'server'), image_build_command(service))

    def test_images_build_from_the_repository_root_with_the_pinned_node_and_pnpm(self):
        pins = {'node': '24.20.0', 'pnpm': '12.11.2'}
        with patch('studio.toolchains.load', return_value=pins):
            nested = image_build_command({'id': 'server', 'kind': 'cloud-run', 'path': 'services/api',
                                          'build': {'dockerfile': 'Dockerfile', 'arguments': {'SERVICE': 'api'}}},
                                         tag='registry/api:candidate-1', labels={'org.opencontainers.image.revision': 'abc'})
            root = image_build_command({'id': 'server', 'kind': 'cloud-run', 'path': '.'})
        # The command runs in the component directory, so the context climbs back to the repository root.
        self.assertEqual(nested[:4], ['docker', 'build', '--file', 'Dockerfile'])
        self.assertEqual(nested[-1], '../..')
        self.assertEqual(root[-1], '.')
        for argument in ('NODE_VERSION=24.20.0', 'PNPM_VERSION=12.11.2', 'SERVICE=api'):
            self.assertIn(argument, nested)
            if argument != 'SERVICE=api':
                self.assertIn(argument, root)
        self.assertEqual(nested[nested.index('--tag') + 1], 'registry/api:candidate-1')
        self.assertIn('org.opencontainers.image.revision=abc', nested)
        self.assertNotIn('--tag', root)

    def test_lint_skips_generated_directories_at_any_depth(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ('Sources/App.swift', 'Kit/.build/checkouts/Dep.swift', 'App/build/Generated.swift',
                             'Tools/DerivedData/Cache.swift', 'web/node_modules/pkg/Vendored.swift', 'build/Top.swift'):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text('let value = 1\n')
            swift = check_commands({'id': 'app', 'kind': 'macos', 'project': 'App.xcodeproj', 'scheme': 'App'}, root)
            # SwiftFormat resolves excludes inside a --config file against the config's own
            # directory, so they must arrive on the command line relative to the product.
            excluded = swift[0][swift[0].index('--exclude') + 1].split(',')
            for name in ('build', '.build', 'DerivedData', 'node_modules'):
                self.assertIn(f'**/{name}', excluded)
            # SwiftLint has no command-line exclude, so it receives the product's own sources.
            self.assertEqual(swift[1][swift[1].index('--') + 1:], ['Sources/App.swift'])
            web = check_commands({'id': 'web', 'kind': 'pnpm'}, root)
            for name in ('build', '.build', 'DerivedData', 'node_modules'):
                self.assertIn(f'**/{name}/**', web[0])
                self.assertIn(f'!**/{name}/**', web[1])
            kotlin = check_commands({'id': 'android', 'kind': 'gradle'}, root)
            self.assertIn('!**/node_modules/**', kotlin[0])
            self.assertIn('!**/build/**', kotlin[0])
            # React Router writes route types into .react-router on every typecheck.
            self.assertIn('**/.react-router/**', web[0])
            self.assertIn('!**/.react-router/**', web[1])

    def test_swift_lint_without_sources_skips_swiftlint(self):
        with tempfile.TemporaryDirectory() as directory:
            commands = check_commands({'id': 'kit', 'kind': 'swiftpm'}, Path(directory))
            self.assertNotIn('/tools/swiftlint', [command[0] for command in commands])

    def test_connected_tests_run_on_declared_emulators_only(self):
        self.assertEqual(native_command({'kind': 'gradle', 'emulator': {'api_levels': [34]}}, 'connected'), ['./gradlew', 'connectedCheck', '--max-workers=2', '--no-daemon'])

    def test_a_failed_device_test_is_named_in_the_log(self):
        report = '''<testsuite><testcase name="opensToday" classname="app.TodayTest"><failure>java.lang.AssertionError: no title
        at app.TodayTest.opensToday(TodayTest.kt:12)</failure></testcase><testcase name="passes" classname="app.TodayTest"/></testsuite>'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'studio.yaml').write_text(WEAR_PROJECT_CONFIG.replace('    kind: gradle\n', '    kind: gradle\n    emulator: {api_levels: [35]}\n', 1))
            (root / 'app/wear').mkdir(parents=True)
            (root / 'gradlew').write_text('#!/bin/sh\n')
            results = root / 'app/wear/build/outputs/androidTest-results/connected/debug'
            results.mkdir(parents=True)
            old = results / 'TEST-old.xml'
            old.write_text(report.replace('opensToday', 'earlierRun'))
            os.utime(old, (1, 1))

            def fail(command, cwd):
                (results / 'TEST-device.xml').write_text(report)
                (results / 'TEST-crashed.xml').write_text('<testsuite><testcase')
                return 1
            with contextlib.redirect_stderr(io.StringIO()) as log, self.assertRaises(RuntimeError):
                run(load_config(root / 'studio.yaml'), 'connected', runner=fail)
        self.assertIn('studio: failed device test app.TodayTest.opensToday\n  | java.lang.AssertionError: no title\n', log.getvalue())
        self.assertIn('TEST-crashed.xml is incomplete', log.getvalue())
        self.assertNotIn('passes', log.getvalue())
        self.assertNotIn('earlierRun', log.getvalue())
        self.assertIn('studio: device tests: 2 ran, 1 failed, 0 skipped\n', log.getvalue())

    def test_a_passing_device_run_says_how_many_tests_ran(self):
        report = '<testsuite><testcase name="a" classname="T"/><testcase name="b" classname="T"><skipped/></testcase></testsuite>'
        for target, written, expected in (({'variant': 'debug'}, True, 'device tests: 1 ran, 0 failed, 1 skipped'),
                                          ({'variant': 'debug'}, False, 'device tests: 0 ran, 0 failed, 0 skipped'),
                                          ({'variant': 'debug', 'build_only': True}, False, None)):
            with self.subTest(target=target, written=written), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'studio.yaml').write_text(WEAR_PROJECT_CONFIG.replace(
                    '    kind: gradle\n', '    kind: gradle\n    emulator: {api_levels: [35], variants: [debug]}\n', 1))
                (root / 'app/wear').mkdir(parents=True)
                (root / 'gradlew').write_text('#!/bin/sh\n')
                results = root / 'app/wear/build/outputs/androidTest-results/connected/debug'
                results.mkdir(parents=True)

                def succeed(command, cwd):
                    if written:
                        (results / 'TEST-device.xml').write_text(report)
                    return 0
                with contextlib.redirect_stderr(io.StringIO()) as log:
                    run(load_config(root / 'studio.yaml'), 'connected', runner=succeed, target=target)
                if expected:
                    self.assertIn(expected, log.getvalue())
                else:
                    self.assertNotIn('device tests', log.getvalue())

    def test_connected_tests_leave_benchmark_modules_to_the_recording(self):
        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory) / 'benchmark/app'
            module.mkdir(parents=True)
            (module / 'build.gradle.kts').write_text('')
            command = native_command({'kind': 'gradle', 'emulator': {'api_levels': [33]}}, 'connected', root=Path(directory))
        self.assertEqual(command[:4], ['./gradlew', 'connectedCheck', '--exclude-task', 'benchmark:app:connectedCheck'])

    def test_gradle_dev_installs_an_app_or_runs_a_service(self):
        self.assertEqual(native_command({'kind': 'gradle', 'application_id': 'app.logdate'}, 'dev'),
                         ['./gradlew', 'installDebug', '--max-workers=2', '--no-daemon'])
        flavored = {'kind': 'gradle', 'application_id': 'app.logdate', 'emulator': {'api_levels': [35], 'variants': ['plainDebug', 'gmsDebug']}}
        self.assertEqual(native_command(flavored, 'dev', '../gradlew')[:2], ['../gradlew', 'installPlainDebug'])
        self.assertEqual(native_command({'kind': 'gradle'}, 'dev')[:2], ['./gradlew', 'run'])

    def test_connected_tests_select_a_variant_or_a_managed_device(self):
        component = {'kind': 'gradle', 'emulator': {'api_levels': [34], 'variants': ['plainDebug'], 'managed_devices': ['phoneApi34']}}
        self.assertEqual(native_command(component, 'connected', target={'variant': 'plainDebug'})[:2],
                         ['./gradlew', 'connectedPlainDebugAndroidTest'])
        managed = native_command(component, 'connected', target={'device': 'phoneApi34', 'variant': 'plainDebug'})
        self.assertEqual(managed[:2], ['./gradlew', 'phoneApi34PlainDebugAndroidTest'])
        # Hosted runners have no GPU, so every managed emulator renders in software.
        self.assertIn('-Pandroid.testoptions.manageddevices.emulator.gpu=swiftshader_indirect', managed)
        for target in ({'variant': 'gmsDebug'}, {'device': 'tabletApi34', 'variant': 'plainDebug'}):
            with self.subTest(target=target), self.assertRaises(ConfigError):
                native_command(component, 'connected', target=target)
        # Prebuilding APKs compiles before the emulator starts, freeing compiler daemons.
        self.assertEqual(native_command(component, 'connected', target={'variant': 'plainDebug', 'build_only': True}),
                         ['./gradlew', 'assemblePlainDebug', 'assemblePlainDebugAndroidTest', '--max-workers=2', '--no-daemon'])
        with tempfile.TemporaryDirectory() as directory:
            module = Path(directory) / 'benchmark/app'
            module.mkdir(parents=True)
            (module / 'build.gradle.kts').write_text('')
            self.assertEqual(
                native_command({'kind': 'gradle', 'emulator': {'api_levels': [35]}}, 'connected',
                               root=Path(directory), target={'build_only': True})[:4],
                ['./gradlew', 'assembleAndroidTest', '--exclude-task', 'benchmark:app:assembleAndroidTest'],
            )
        with self.assertRaises(ConfigError):
            native_command(component, 'connected', target={'device': 'phoneApi34', 'variant': 'plainDebug', 'build_only': True})

    def test_check_dispatches_kind_commands_at_component_root_and_propagates_failure(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'studio.yaml'
            path.write_text(CONFIG)
            config = load_config(path)
            calls = []
            run(config, 'check', gate=False, runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            self.assertEqual(calls[0][1], Path(root).resolve())
            self.assertEqual(calls[0][0][0], '/tools/swiftformat')
            with self.assertRaises(RuntimeError):
                run(config, 'check', gate=False, runner=lambda argv, cwd: 1)

    def test_declared_inputs_reach_every_command_of_their_component_only(self):
        declaration = MULTI_COMPONENT_CONFIG.replace('    path: .\n', '    path: .\n    inputs:\n      WEB_API_ORIGIN: https://api.example.com\n', 1)
        with tempfile.TemporaryDirectory() as directory:
            config = self._load_multi_component_config(Path(directory), declaration)
            seen = []
            run(config, 'build', runner=lambda argv, cwd: seen.append(os.environ.get('WEB_API_ORIGIN')) or 0)
            self.assertEqual(seen, ['https://api.example.com', None])
            self.assertNotIn('WEB_API_ORIGIN', os.environ)

    def test_a_gradle_project_inside_a_larger_build_runs_through_the_root_wrapper(self):
        declaration = WEAR_PROJECT_CONFIG
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'app/wear').mkdir(parents=True)
            (root / 'gradlew').write_text('#!/bin/sh\n')
            (root / 'studio.yaml').write_text(declaration)
            calls = []
            run(load_config(root / 'studio.yaml'), 'build', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            self.assertEqual(calls, [(['../../gradlew', 'assemble', '--max-workers=2', '--no-daemon'], (root / 'app/wear').resolve())])
            calls.clear()
            run(load_config(root / 'studio.yaml'), 'check', gate=False, runner=lambda argv, cwd: calls.append(argv) or 0)
            self.assertEqual(calls[-1][:2], ['../../gradlew', 'check'])

    def test_check_runs_the_conformance_gate_first(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'studio.yaml'
            path.write_text(CONFIG)
            calls = []
            with self.assertRaises(ValueError):
                run(load_config(path), 'check', runner=lambda argv, cwd: calls.append(argv) or 0)
            self.assertEqual(calls, [])

    def test_lint_skips_lockfiles_conventional_and_declared_generated_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in ('Sources/App.swift', 'Sources/Generated/Model.swift', 'generated/swift/Schema.swift'):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text('let value = 1\n')
            generated = ['Sources/Generated', 'apps/web/public/bundles', 'src/validators.js']
            swift = check_commands({'id': 'app', 'kind': 'swiftpm'}, root, generated=generated)
            self.assertIn('Sources/Generated', swift[0][swift[0].index('--exclude') + 1].split(','))
            self.assertIn('**/generated', swift[0][swift[0].index('--exclude') + 1].split(','))
            self.assertEqual(swift[1][swift[1].index('--') + 1:], ['Sources/App.swift'])
            # Declared paths are relative to the repository; tools run in the component folder.
            web = check_commands({'id': 'web', 'kind': 'pnpm', 'path': 'apps/web'}, root, generated=generated)
            self.assertIn('public/bundles/**', web[0])
            self.assertNotIn('src/validators.js', web[0])
            for pattern in ('!public/bundles/**', '!**/pnpm-lock.yaml', '!**/package-lock.json',
                            '!**/worker-configuration.d.ts', '!**/.astro/**', '!**/generated/**'):
                self.assertIn(pattern, web[1])
            for pattern in ('**/worker-configuration.d.ts', '**/.astro/**', '**/generated/**'):
                self.assertIn(pattern, web[0])
            kotlin = check_commands({'id': 'kotlin', 'kind': 'gradle', 'path': '.'}, root, generated=['generated/kotlin'])
            self.assertIn('!generated/kotlin/**', kotlin[0])

    def _load_multi_component_config(self, root, declaration=MULTI_COMPONENT_CONFIG):
        (root / 'packages' / 'tokens').mkdir(parents=True)
        path = root / 'studio.yaml'
        path.write_text(declaration)
        return load_config(path)

    def test_dev_uses_declared_development_component_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            calls = []
            run(config, 'dev', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            self.assertEqual(calls, [(['pnpm', 'run', 'dev'], root.resolve())])

    def test_explicit_component_overrides_development_selector(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            calls = []
            run(config, 'dev', component='web-tokens', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            self.assertEqual(calls, [(['pnpm', 'run', 'dev'], (root / 'packages' / 'tokens').resolve())])

    def test_build_still_runs_all_components_with_development_selector(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            calls = []
            run(config, 'build', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            self.assertEqual([call[0] for call in calls], [['pnpm', 'run', 'build'], ['pnpm', 'run', 'build']])

    def test_setup_brings_the_launcher_and_caller_workflow_up_to_the_standard(self):
        from studio.conformance import template
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            (root / '.github/workflows').mkdir(parents=True)
            (root / '.github/workflows/studio.yml').write_text('# an older caller\n')
            with patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'), \
                    patch.dict(os.environ, {'GITHUB_ACTIONS': ''}):
                run(config, 'setup', runner=lambda argv, cwd: 0)
            self.assertEqual((root / '.github/workflows/studio.yml').read_bytes(), template('studio.yml'))
            self.assertEqual((root / 'run').read_bytes(), template('run'))
            self.assertTrue(os.access(root / 'run', os.X_OK))

    def test_setup_in_a_workflow_run_leaves_the_committed_files_alone(self):
        # A candidate refuses a checkout that differs from its commit, so a new template stopped every release.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            (root / '.github/workflows').mkdir(parents=True)
            (root / '.github/workflows/studio.yml').write_text('# an older caller\n')
            with patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'), \
                    patch.dict(os.environ, {'GITHUB_ACTIONS': 'true'}):
                run(config, 'setup', runner=lambda argv, cwd: 0)
            self.assertEqual((root / '.github/workflows/studio.yml').read_text(), '# an older caller\n')

    def test_setup_never_runs_a_product_script(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            bootstrap = root / 'bootstrap'
            bootstrap.write_text('#!/bin/sh\nexit 1\n')
            bootstrap.chmod(0o755)
            calls = []
            with patch('studio.lifecycle.toolchains.ensure', return_value={}):
                run(config, 'setup', runner=lambda argv, cwd: calls.append(argv) or 0)
            self.assertNotIn([str(bootstrap), 'worktree', 'prepare'], calls)

    def test_setup_writes_the_standard_package_manager_into_each_web_component(self):
        from studio import toolchains
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            (root / 'package.json').write_text('{\n    "name": "web",\n    "packageManager": "pnpm@9.0.0",\n    "private": true\n}\n')
            (root / 'packages/tokens/package.json').write_text('{\n  "name": "tokens"\n}\n')
            with patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'):
                run(config, 'setup', runner=lambda argv, cwd: 0)
            expected = toolchains.package_manager()
            self.assertEqual((root / 'package.json').read_text(),
                             '{\n    "name": "web",\n    "packageManager": "' + expected + '",\n    "private": true\n}\n')
            self.assertEqual((root / 'packages/tokens/package.json').read_text(),
                             '{\n  "name": "tokens",\n  "packageManager": "' + expected + '"\n}\n')

    def test_setup_writes_the_standard_cloudflare_tools_wherever_a_component_declares_them(self):
        from studio import toolchains
        pins = toolchains.load()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            manager = toolchains.package_manager()
            (root / 'package.json').write_text(json.dumps({'name': 'web', 'packageManager': manager}, indent=2) + '\n')
            (root / 'packages/tokens/package.json').write_text(json.dumps({'name': 'tokens', 'packageManager': manager}, indent=2) + '\n')
            nested = root / 'packages/tokens/hosting/package.json'
            nested.parent.mkdir(parents=True)
            nested.write_text(json.dumps({'name': 'hosting', 'devDependencies': {'cf': '1.0.0-beta.16', 'wrangler': '4.148.0'}},
                                         indent=2) + '\n')
            ignored = root / 'packages/tokens/node_modules/wrangler/package.json'
            ignored.parent.mkdir(parents=True)
            ignored.write_text(json.dumps({'name': 'wrangler', 'dependencies': {'cf': '0.1.0'}}))
            calls = []
            with patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'):
                run(config, 'setup', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            self.assertEqual(json.loads(nested.read_text())['devDependencies'], {'cf': pins['cf'], 'wrangler': pins['wrangler']})
            self.assertEqual(json.loads(ignored.read_text())['dependencies'], {'cf': '0.1.0'})
            installs = {cwd: argv for argv, cwd in calls if argv[:2] == ['pnpm', 'install']}
            self.assertEqual(installs[(root / 'packages/tokens').resolve()], ['pnpm', 'install', '--no-frozen-lockfile'])
            self.assertEqual(installs[root.resolve()], ['pnpm', 'install', '--frozen-lockfile'])

    def test_setup_refreshes_the_lockfile_only_where_it_wrote_the_package_manager(self):
        from studio import toolchains
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            (root / 'package.json').write_text('{\n  "name": "web",\n  "packageManager": "pnpm@9.0.0"\n}\n')
            (root / 'packages/tokens/package.json').write_text(
                '{\n  "name": "tokens",\n  "packageManager": "' + toolchains.package_manager() + '"\n}\n')
            calls = []
            with patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'):
                run(config, 'setup', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
            installs = {cwd: argv for argv, cwd in calls if argv[:2] == ['pnpm', 'install']}
            self.assertEqual(installs[root.resolve()], ['pnpm', 'install', '--no-frozen-lockfile'])
            self.assertEqual(installs[(root / 'packages/tokens').resolve()], ['pnpm', 'install', '--frozen-lockfile'])

    def test_setup_signs_pnpm_in_to_github_packages_when_a_token_is_present(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = self._load_multi_component_config(root)
            seen = []

            def runner(argv, cwd):
                seen.append(os.environ.get('NPM_CONFIG_USERCONFIG'))
                return 0
            environment = {'NODE_AUTH_TOKEN': 'fake-token', 'RUNNER_TEMP': directory, 'PATH': os.environ.get('PATH', '')}
            with patch.dict(os.environ, environment, clear=True), \
                    patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'):
                run(config, 'setup', runner=runner)
                npmrc = Path(os.environ['NPM_CONFIG_USERCONFIG'])
            self.assertEqual(npmrc.read_text(), '//npm.pkg.github.com/:_authToken=${NODE_AUTH_TOKEN}\n')
            self.assertTrue(seen and all(value == str(npmrc) for value in seen))
    def test_setup_installs_no_node_tools_for_an_image_only_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'studio.yaml').write_text(CONFIG.replace('kind: swiftpm', 'kind: cloud-run').replace('    path: .', '    path: .\n    distribution: cloud-run').replace('    build:\n      configuration: release\n', ''))
            config = load_config(root / 'studio.yaml')
            with patch('studio.lifecycle.toolchains.ensure', return_value={}) as ensure, patch('studio.hooks.install'):
                run(config, 'setup', runner=lambda argv, cwd: 0)
            ensure.assert_called_once_with(set())
            (root / 'package.json').write_text('{}')
            with patch('studio.lifecycle.toolchains.ensure', return_value={}) as ensure, patch('studio.hooks.install'):
                run(config, 'setup', runner=lambda argv, cwd: 0)
            ensure.assert_called_once_with({'cloud-run'})

    def test_setup_tries_a_failed_component_once_more_and_a_build_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'studio.yaml').write_text(CONFIG)
            config = load_config(root / 'studio.yaml')
            with patch('studio.lifecycle.toolchains.ensure', return_value={}), patch('studio.hooks.install'), \
                    patch('studio.lifecycle.time.sleep') as sleep:
                results = iter([1, 0])
                run(config, 'setup', runner=lambda argv, cwd: next(results))
                self.assertEqual((list(results), sleep.call_count), ([], 1))
                calls = []
                with self.assertRaisesRegex(RuntimeError, 'setup failed'):
                    run(config, 'setup', runner=lambda argv, cwd: calls.append(argv) or 1)
                self.assertEqual(len(calls), 2)
                calls.clear()
                with self.assertRaisesRegex(RuntimeError, 'build failed'):
                    run(config, 'build', gate=False, runner=lambda argv, cwd: calls.append(argv) or 1)
                self.assertEqual(len(calls), 1)

    def test_provision_requires_environment(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'studio.yaml'
            path.write_text(CONFIG)
            with self.assertRaises(ValueError):
                run(load_config(path), 'provision')

    def test_provision_stops_when_terraform_init_returns_failure(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            infrastructure = root / 'infrastructure'
            infrastructure.mkdir()
            (infrastructure / 'production.tfvars').write_text('')
            path = root / 'studio.yaml'
            path.write_text(CONFIG.replace('release:', 'infrastructure:\n  path: infrastructure\n  variable_files:\n    production: production.tfvars\nrelease:'))
            calls = []

            def failed_init(argv, cwd):
                calls.append(argv)
                return 1

            with self.assertRaises(RuntimeError):
                run(load_config(path), 'provision', env='production', runner=failed_init)
            self.assertEqual(calls, [['terraform', 'init', '-input=false']])

    def test_cli_promotion_dispatches_the_standard_workflow_with_review_evidence(self):
        import hashlib
        import io
        import json
        from contextlib import redirect_stdout
        from studio.candidate import write_candidate
        from studio.__main__ import main
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / 'studio.yaml').write_text(MACOS)
            (root / 'app.zip').write_bytes(b'app')
            (root / 'release-notes.md').write_text('# Curfew 1.0.1\n\n- Fixed an issue.\n')
            notes_bytes = (root / 'release-notes.md').read_bytes()
            candidate = write_candidate(
                root / 'candidate.json',
                dict(
                    schema=1,
                    id='12-1',
                    product='curfew',
                    repository='TheHypertextStudio/curfew',
                    source_sha='a' * 40,
                    tooling_revision='b' * 40,
                    workflow_run_id=12,
                    workflow_run_attempt=1,
                    version='1.0.1',
                    build_number=12,
                    artifacts=[
                        dict(component='app', channel='direct', path='app.zip', sha256=hashlib.sha256(b'app').hexdigest(), size=3),
                        dict(component='_policy', channel='release-notes', path='release-notes.md', sha256=hashlib.sha256(notes_bytes).hexdigest(), size=len(notes_bytes)),
                    ],
                    checks={'app': 'passed'},
                    prerequisites={'signed': 'passed'},
                    compatibility={},
                ),
            )
            (root / 'review.json').write_text(json.dumps({'schema': 1, 'manifest_sha256': candidate.digest, 'reviewer': 'willie', 'checks': []}))
            args = ['--root', str(root), 'release', 'promote', '--candidate', 'candidate.json', '--evidence', 'review.json', '--track', 'beta', '--rollout', '0.5']
            with patch('studio.__main__.subprocess.run') as dispatch, redirect_stdout(io.StringIO()):
                self.assertEqual(main(args), 0)
                command = dispatch.call_args.args[0]
                self.assertEqual(command[:4], ['gh', 'workflow', 'run', 'studio.yml'])
                self.assertIn('promote=12-1', command)
                self.assertIn('action=promote', command)
                self.assertIn('track=beta', command)
                self.assertIn('rollout=0.5', command)
                self.assertTrue(any(item.startswith('evidence=') for item in command))
                self.assertNotIn('build', command)
