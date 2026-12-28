import json
import os
import tempfile
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import toolchains
from studio.lifecycle import check_commands

ROOT = Path(__file__).resolve().parents[1]


class ToolchainPinTests(unittest.TestCase):
    def test_package_tests_run_one_at_a_time_only_on_the_spare_mac(self):
        package = {'id': 'kit', 'kind': 'swiftpm', 'path': 'Kit'}
        for flag, serial in (('false', []), ('true', ['--no-parallel'])):
            with self.subTest(flag=flag), patch.dict(os.environ, {'STUDIO_SPARE_MAC': flag}), \
                    patch('studio.lifecycle.tool_path', side_effect=lambda name: name), \
                    tempfile.TemporaryDirectory() as root:
                self.assertIn(['swift', 'test', '--jobs', '2', *serial], check_commands(package, root=root))

    def test_the_spare_mac_uses_its_own_xcode_and_only_there(self):
        pins = toolchains.load()
        versions = {'Xcode.app': pins['xcode'], 'Xcode_spare.app': pins['spare_mac']['xcode']}

        def version(command, env, **_):
            app = Path(env['DEVELOPER_DIR']).parents[1].name
            return subprocess.CompletedProcess(command, 0, f'Xcode {versions[app]}\nBuild version 1\n', '')

        for flag, app in (('false', 'Xcode.app'), ('true', 'Xcode_spare.app')):
            with self.subTest(flag=flag), patch.dict(os.environ, {'STUDIO_SPARE_MAC': flag}), \
                    patch.object(toolchains.subprocess, 'run', side_effect=version), \
                    patch.object(Path, 'glob', return_value=[Path('/Applications') / name for name in versions]):
                self.assertEqual(toolchains._select_xcode(), Path('/Applications') / app / 'Contents/Developer')

    def test_one_file_pins_every_standard_tool_exactly(self):
        pins = toolchains.load()
        # LogDate's project format needs Xcode 27, and GitHub's xcode-27 image is the
        # only hosted image that carries it, so every Apple product moves together.
        self.assertEqual(pins['xcode'], '27.2')
        self.assertEqual(pins['xcode_build'], '27B52')
        self.assertEqual(pins['xcode_runner'], 'xcode-27')
        # The xcode-27 image carries this device on every iOS runtime it installs.
        self.assertEqual(pins['ios_simulator'], 'iPhone 17')
        self.assertIn('ios', toolchains.APPLE)
        self.assertIn('xcode', toolchains.required_tools({'ios'}))
        self.assertEqual(pins['swiftformat']['version'], '0.64.8')
        self.assertEqual(pins['node'], '24.20.0')
        self.assertEqual(pins['pnpm'], '12.11.2')
        self.assertEqual(pins['python'], '3.14.11')
        self.assertEqual(pins['java']['distribution'], 'temurin')
        self.assertTrue(pins['java']['version'].startswith('21.'))
        # actions/setup-java compares Temurin's full semver, build metadata
        # included, so CI must ask for the pinned build in that exact form.
        self.assertEqual(pins['java']['setup_java'], pins['java']['version'] + '.0.LTS')
        self.assertEqual(toolchains.github_outputs()['java'], pins['java']['setup_java'])
        for name in ('swiftlint', 'turbo', 'wrangler', 'ktlint', 'gradle', 'kotlin', 'android_gradle_plugin', 'eslint', 'prettier'):
            value = pins[name]['version'] if isinstance(pins[name], dict) else pins[name]
            self.assertRegex(value, r'^\d+\.\d+\.\d+$', name)
        for name in ('swiftformat', 'swiftlint', 'ktlint'):
            self.assertRegex(pins[name]['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(pins[name]['url'].startswith('https://github.com/'))

    def test_formatters_have_a_verified_build_for_each_ci_and_developer_platform(self):
        pins = toolchains.load()
        self.assertRegex(pins['ruff']['version'], r'^\d+\.\d+\.\d+$')
        for name in ('swiftformat', 'ruff'):
            for platform in ('darwin-arm64', 'linux-x64'):
                with self.subTest(name=name, platform=platform):
                    asset = toolchains.asset(name, platform)
                    self.assertRegex(asset['sha256'], r'^[0-9a-f]{64}$')
                    self.assertTrue(asset['url'].startswith('https://github.com/'))
                    self.assertIn(pins[name]['version'], asset['url'])

    def test_platform_builds_install_the_named_archive_member(self):
        import hashlib, io, tarfile
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz') as archive:
            body = b'#!/bin/sh\necho tool\n'
            info = tarfile.TarInfo('tool-x86_64-unknown-linux-gnu/tool')
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        archive = data.getvalue()
        pins = {'tool': {'version': '1.0.0', 'binary': 'tool', 'platforms': {'linux-x64': {
            'url': 'https://github.com/example/tool/releases/download/1.0.0/tool.tar.gz',
            'sha256': hashlib.sha256(archive).hexdigest()}}}}
        with tempfile.TemporaryDirectory() as folder, \
                patch('studio.toolchains.load', return_value=pins), \
                patch('studio.toolchains._platform', return_value=('linux', 'x64')), \
                patch('studio.toolchains.download', return_value=archive), \
                patch.dict('os.environ', {'XDG_CACHE_HOME': folder}):
            binary = toolchains._install_binary('tool')
            self.assertEqual(binary.read_bytes(), b'#!/bin/sh\necho tool\n')
            self.assertTrue(os.access(binary, os.X_OK))

    def test_the_jdk_is_a_digest_pinned_temurin_build_for_each_platform(self):
        pins = toolchains.load()
        tag = 'jdk-' + pins['java']['version'].replace('+', '%2B')
        for platform in ('darwin-arm64', 'darwin-x64', 'linux-x64', 'linux-arm64'):
            with self.subTest(platform=platform):
                asset = toolchains.asset('java', platform)
                self.assertTrue(asset['url'].startswith(f'https://github.com/adoptium/temurin21-binaries/releases/download/{tag}/'))
                self.assertTrue(asset['url'].endswith('.tar.gz'))
                self.assertRegex(asset['sha256'], r'^[0-9a-f]{64}$')

    def test_java_installs_the_pinned_archive_without_asking_an_api(self):
        import hashlib, io, tarfile
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz') as archive:
            body = b'#!/bin/sh\n'
            info = tarfile.TarInfo('jdk-21/bin/java')
            info.size = len(body)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(body))
        archive = data.getvalue()
        pins = {'java': {'distribution': 'temurin', 'version': '21.0.0+1', 'platforms': {'linux-x64': {
            'url': 'https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.0%2B1/jdk.tar.gz',
            'sha256': hashlib.sha256(archive).hexdigest()}}}}
        with tempfile.TemporaryDirectory() as folder, \
                patch('studio.toolchains.load', return_value=pins), \
                patch('studio.toolchains._platform', return_value=('linux', 'x64')), \
                patch('studio.toolchains.download', return_value=archive) as download, \
                patch.dict('os.environ', {'XDG_CACHE_HOME': folder}):
            home = toolchains._install_java()
            self.assertTrue((home / 'bin/java').is_file())
        self.assertEqual([call.args[0] for call in download.call_args_list], [pins['java']['platforms']['linux-x64']['url']])

    def test_downloaded_tool_must_match_its_pinned_digest(self):
        with patch('studio.toolchains.download', return_value=b'tampered'):
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                toolchains.fetch_verified('https://example.invalid/tool', '0' * 64)

    def test_github_outputs_flatten_versions_for_workflow_setup_actions(self):
        outputs = toolchains.github_outputs()
        self.assertEqual(outputs['node'], '24.20.0')
        self.assertEqual(outputs['python'], '3.14.11')
        self.assertEqual(outputs['java_distribution'], 'temurin')
        self.assertEqual(outputs['xcode'], '27.2')
        self.assertEqual(outputs['xcode_runner'], 'xcode-27')

    def test_doctor_rejects_any_version_other_than_the_pin(self):
        def fake(command):
            return {'node': 'v22.1.0', 'pnpm': '12.11.2'}.get(command[0], '')
        report = toolchains.version_report({'node', 'pnpm'}, probe=fake)
        self.assertFalse(report['version:node'])
        self.assertTrue(report['version:pnpm'])

    def test_no_other_file_in_this_repository_pins_a_standard_version(self):
        pins = toolchains.load()
        literals = {pins['node'], pins['pnpm'], pins['python'], pins['swiftformat']['version'], pins['xcode'], pins['xcode_runner']}
        offenders = []
        for path in [*ROOT.glob('.github/workflows/*.yml'), *ROOT.glob('templates/*'), *ROOT.glob('studio/*.py')]:
            text = path.read_text()
            offenders += [f'{path.name}:{value}' for value in literals if re.search(r'(?<![\d.])' + re.escape(value) + r'(?![\d.])', text)]
        self.assertEqual(offenders, [])


class GeneratedDocsTests(unittest.TestCase):
    def test_only_docs_json_beside_docs_site_json_file_is_generated(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for relative in ('docs.site.json', 'docs.json', 'apps/docs/docs.site.json', 'apps/docs/docs.json',
                             'standalone/docs.json', 'parent/docs.site.json', 'parent/child/docs.json',
                             'node_modules/pkg/docs.site.json', 'node_modules/pkg/docs.json', 'dir-sibling/docs.json'):
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('{}\n')
            (root / 'dir-sibling/docs.site.json').mkdir()
            self.assertEqual(toolchains.generated_docs(root), ['apps/docs/docs.json', 'docs.json'])
            self.assertTrue(toolchains.is_generated_docs('apps/docs/docs.json', lambda p: p == 'apps/docs/docs.site.json'))
            self.assertFalse(toolchains.is_generated_docs('standalone/docs.json', lambda p: False))
            self.assertFalse(toolchains.is_generated_docs('apps/docs/docs.site.json', lambda p: True))


if __name__ == '__main__':
    unittest.main()


class EslintStandardTests(unittest.TestCase):
    def test_every_eslint_plugin_is_pinned_once(self):
        pins = toolchains.load()
        dependencies = toolchains._node_tools_manifest(pins)['dependencies']
        for package, key in (('globals', 'eslint_globals'), ('@eslint-react/eslint-plugin', 'eslint_react'),
                             ('eslint-plugin-jsx-a11y-x', 'eslint_jsx_a11y'), ('@next/eslint-plugin-next', 'eslint_next'),
                             ('eslint-plugin-astro', 'eslint_astro')):
            self.assertEqual(dependencies[package], pins[key])
            self.assertRegex(pins[key], r'^\d+\.\d+\.\d+$')

    def test_each_component_gets_a_config_for_its_kind_and_frameworks(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict('os.environ', {'XDG_CACHE_HOME': folder}):
            toolchains._node_tools_dir().mkdir(parents=True)
            path = Path(toolchains.eslint_config('cloudflare-worker', ['react', 'next']))
            self.assertEqual(path.parent, toolchains._node_tools_dir())
            self.assertTrue((path.parent / 'eslint.config.mjs').is_file())
            text = path.read_text()
            self.assertIn("from './eslint.config.mjs'", text)
            self.assertIn('"kind": "cloudflare-worker"', text)
            self.assertIn('"frameworks": ["next", "react"]', text)
            self.assertEqual(toolchains.eslint_config('cloudflare-worker', ['next', 'react']), str(path))


ESLINT_FIXTURES = {
    'scripts/build.mjs': "import { readFileSync } from 'node:fs';\nconsole.log(process.env.HOME, Buffer.from(readFileSync('x')));\n",
    'public/design/menu.js': "document.querySelector('nav')?.addEventListener('click', () => window.scrollTo(0, 0));\n",
    'worker/src/index.js': "export default { async fetch(request) { return new Response(String(await caches.default.match(request))); } };\n",
    'src/omit.ts': ("export function omit(record: { secret: string; name: string }, _unused: number) {\n"
                    "  const { secret, ...rest } = record;\n  try { return rest; } catch (_error) { return null; }\n}\n"),
    'app/page.tsx': ("import { useState } from 'react';\nexport default function Page({ flag }: { flag: boolean }) {\n"
                     "  if (flag) { useState(0); }\n  return <img src=\"/a.png\" />;\n}\n"),
    'pages/index.astro': "---\nconst title: string = 'Hi';\n---\n<h1>{title}</h1>\n<img src=\"/a.png\" />\n",
}


def _installed_eslint():
    try:
        toolchains.tool_path('eslint')
        return all((toolchains._node_tools_dir() / 'node_modules' / name).is_dir()
                   for name in toolchains._node_tools_manifest(toolchains.load())['dependencies'])
    except ValueError:
        return False


@unittest.skipUnless(_installed_eslint(), 'needs the standard web tools from ./run setup')
class EslintBehaviorTests(unittest.TestCase):
    def lint(self, kind, frameworks):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in ESLINT_FIXTURES.items():
                (Path(folder) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(folder) / name).write_text(text)
            result = subprocess.run(['env', 'NODE_PATH=' + toolchains.node_modules(), toolchains.tool_path('eslint'),
                                     '--config', toolchains.eslint_config(kind, frameworks), '--format', 'json', '.'],
                                    cwd=folder, capture_output=True, text=True, env=toolchains.environment())
            self.assertIn(result.returncode, (0, 1), result.stderr)
            return {(Path(item['filePath']).relative_to(Path(folder).resolve()).as_posix(), message['ruleId'])
                    for item in json.loads(result.stdout) for message in item['messages']}

    def test_a_component_without_javascript_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            # Shell files under tests/ and scripts/ match the Node globals globs by directory,
            # and ESLint must still leave them alone.
            # ownership.test.sh matches only the test-file glob, as in Curfew's scripts component.
            for name in ('vm.sh', 'tests/vm.test.sh', 'scripts/tool.sh', 'public/serve.sh', 'ownership.test.sh',
                         'tests/acceptance/serve.spec.sh', 'e2e/boot.sh'):
                (Path(folder) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(folder) / name).write_text('#!/bin/sh\necho "$1"\n')
            command = next(command for command in check_commands({'id': 'tools', 'kind': 'scripts'}, Path(folder))
                           if toolchains.tool_path('eslint') in command)
            result = subprocess.run(command, cwd=folder, capture_output=True, text=True, env=toolchains.environment())
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_runtime_globals_and_unused_conventions_need_no_product_config(self):
        self.assertEqual(self.lint('cloudflare-worker', []), set())

    def test_playwright_specs_see_node_and_browser_globals(self):
        # page.evaluate callbacks run in the browser, while the spec itself runs in Node.
        spec = ("import { test } from '@playwright/test';\n"
                "test('fits', async ({ page }) => {\n  console.log(process.env.BASE_URL);\n"
                "  await page.evaluate(() => [document.title, window.scrollY, getComputedStyle(document.body), innerHeight]);\n"
                "});\n")
        for kind in ('static-site', 'pnpm', 'scripts'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as folder:
                for name in ('tests/acceptance/site.spec.mjs', 'e2e/home.js', 'landing.spec.js'):
                    (Path(folder) / name).parent.mkdir(parents=True, exist_ok=True)
                    (Path(folder) / name).write_text(spec)
                result = subprocess.run(['env', 'NODE_PATH=' + toolchains.node_modules(), toolchains.tool_path('eslint'),
                                         '--config', toolchains.eslint_config(kind, []), '.'],
                                        cwd=folder, capture_output=True, text=True, env=toolchains.environment())
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_declared_frameworks_add_their_rules(self):
        found = self.lint('static-site', ['astro', 'next'])
        self.assertIn(('app/page.tsx', '@eslint-react/rules-of-hooks'), found)
        self.assertIn(('app/page.tsx', 'jsx-a11y-x/alt-text'), found)
        self.assertIn(('app/page.tsx', '@next/next/no-img-element'), found)
        self.assertIn(('pages/index.astro', 'astro/jsx-a11y/alt-text'), found)
