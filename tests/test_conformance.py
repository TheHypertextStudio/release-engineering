import json
import shutil
import tempfile
import unittest
from pathlib import Path

from studio import toolchains
from studio.config import load_config
from studio.conformance import FORBIDDEN, check, template
from readme_fixture import README
from test_config import MACOS

ROOT = Path(__file__).resolve().parents[1]


class ConformanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'studio.yaml').write_text(MACOS)
        workflows = self.root / '.github/workflows'
        workflows.mkdir(parents=True)
        shutil.copyfile(ROOT / 'templates/studio.yml', workflows / 'studio.yml')
        shutil.copyfile(ROOT / 'templates/run', self.root / 'run')
        (self.root / 'run').chmod(0o755)
        (self.root / 'README.md').write_text(README)

    def config(self):
        return load_config(self.root / 'studio.yaml')

    def test_canonical_product_passes_and_reports_no_pin(self):
        result = check(self.config())
        self.assertEqual(result['status'], 'passed')
        self.assertNotIn('tooling_revision', result)

    def test_release_notes_that_describe_the_implementation_fail(self):
        (self.root / 'release-notes').mkdir()
        (self.root / 'release-notes/0.1.0.md').write_text('Licensing now runs on the production D1 database.\n')
        with self.assertRaisesRegex(ValueError, 'how the product is built'):
            check(self.config())

    def assert_readme_fails(self, text, problem):
        (self.root / 'README.md').write_text(text)
        with self.assertRaisesRegex(ValueError, problem):
            check(self.config())

    def test_a_missing_readme_fails(self):
        (self.root / 'README.md').unlink()
        with self.assertRaisesRegex(ValueError, 'requires a README.md'):
            check(self.config())

    def test_a_readme_in_another_shape_fails_and_names_the_line(self):
        self.assert_readme_fails(README.replace('## Status\n\nNobody uses it.\n\n', ''), 'Add a "Status" section')
        self.assert_readme_fails(README.replace('## Code', '## Layout'), 'line 17: "Layout" is not a README section')
        self.assert_readme_fails(README.replace('An example product.\n\n', ''), 'Say what this is in one sentence')
        self.assert_readme_fails(README.replace('```sh', '```bash'), 'Mark shell commands as "sh"')
        self.assert_readme_fails(README.replace('(docs/DEVELOPMENT.md) has', '(docs/other.md) has'), 'from "Build"')
        status = '## Status\n\nNobody uses it.\n\n'
        moved = README.replace(status, '').replace('## Documentation', status + '## Documentation')
        self.assert_readme_fails(moved, '"Status" belongs before "Code"')

    def test_a_readme_links_the_license_file_it_has(self):
        (self.root / 'LICENSE').write_text('MIT')
        self.assert_readme_fails(README, 'Link LICENSE')
        (self.root / 'README.md').write_text(README.replace('Proprietary.', '[MIT](LICENSE)'))
        self.assertEqual(check(self.config())['status'], 'passed')

    def test_headings_inside_a_code_block_are_not_sections(self):
        (self.root / 'README.md').write_text(README.replace('./run build', '## Build it\n./run build'))
        self.assertEqual(check(self.config())['status'], 'passed')

    def test_templates_are_what_products_must_copy(self):
        self.assertEqual(template('studio.yml'), (ROOT / 'templates/studio.yml').read_bytes())
        self.assertEqual(template('run'), (ROOT / 'templates/run').read_bytes())

    def test_any_other_workflow_fails(self):
        (self.root / '.github/workflows/release.yml').write_text('on: workflow_dispatch\njobs: {}\n')
        with self.assertRaisesRegex(ValueError, 'release.yml'):
            check(self.config())

    def test_local_composite_actions_fail(self):
        action = self.root / '.github/actions/setup/action.yml'
        action.parent.mkdir(parents=True)
        action.write_text('runs: {using: composite, steps: []}\n')
        with self.assertRaisesRegex(ValueError, 'action'):
            check(self.config())

    def test_caller_workflow_and_launcher_bytes_must_match(self):
        workflow = self.root / '.github/workflows/studio.yml'
        workflow.write_bytes(workflow.read_bytes() + b'\n# local tweak\n')
        with self.assertRaisesRegex(ValueError, 'studio.yml'):
            check(self.config())
        shutil.copyfile(ROOT / 'templates/studio.yml', workflow)
        launcher = self.root / 'run'
        launcher.write_bytes(launcher.read_bytes().replace(b'v1', b'v2'))
        with self.assertRaisesRegex(ValueError, 'run'):
            check(self.config())

    def test_the_callers_a_template_change_replaced_still_pass_with_a_notice(self):
        import io
        from contextlib import redirect_stderr
        workflow = self.root / '.github/workflows/studio.yml'
        # The caller from before screenshots-record and journey dispatch inputs.
        previous = (
            template('studio.yml')
            .replace(b'tracks, screenshots-record]', b'tracks]')
            .replace(
                b"      journey:\n"
                b"        description: Optional single acceptance journey id (skips full acceptance record when set)\n"
                b"        type: string\n"
                b"        default: ''\n",
                b'',
            )
        )
        # The caller from before merge_group as well.
        earlier = previous.replace(b'  merge_group:\n', b'')
        for candidate in (previous, earlier):
            workflow.write_bytes(candidate)
            output = io.StringIO()
            with redirect_stderr(output):
                check(self.config())
            self.assertIn('conform --fix', output.getvalue())

    def test_conform_fix_rewrites_drifted_missing_and_unexecutable_canonical_files(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from studio.__main__ import main
        workflow = self.root / '.github/workflows/studio.yml'
        workflow.write_bytes(b'# the template before the last standard change\n')
        (self.root / 'run').unlink()
        with self.assertRaisesRegex(ValueError, r'\./run conform --fix'):
            check(self.config())
        output = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(output):
            self.assertEqual(main(['--root', str(self.root), 'conform', '--fix']), 0)
        self.assertIn('run', output.getvalue())
        self.assertIn('.github/workflows/studio.yml', output.getvalue())
        self.assertEqual(workflow.read_bytes(), template('studio.yml'))
        self.assertEqual((self.root / 'run').read_bytes(), template('run'))
        (self.root / 'run').chmod(0o644)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(['--root', str(self.root), 'conform', '--fix']), 0)
        self.assertEqual(check(self.config())['status'], 'passed')

    def test_conform_fix_leaves_every_other_problem_to_the_gate(self):
        import io
        from contextlib import redirect_stderr
        from studio.__main__ import main
        (self.root / '.nvmrc').write_text('24\n')
        with redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main(['--root', str(self.root), 'conform', '--fix']), 1)
        self.assertIn('.nvmrc', errors.getvalue())
        self.assertTrue((self.root / '.nvmrc').is_file())

    def test_launcher_must_be_executable(self):
        (self.root / 'run').chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'executable'):
            check(self.config())

    def test_missing_caller_workflow_fails(self):
        (self.root / '.github/workflows/studio.yml').unlink()
        with self.assertRaisesRegex(ValueError, 'studio.yml'):
            check(self.config())

    def test_every_forbidden_toolchain_lint_and_pin_file_fails(self):
        for name in ('.nvmrc', '.node-version', '.tool-versions', '.java-version', '.xcode-version', '.swiftlint.yml',
                     '.swiftformat', '.eslintrc.json', 'eslint.config.mjs', '.prettierrc', 'prettier.config.js', 'studio.lock.json'):
            with self.subTest(name=name):
                self.assertTrue(any(pattern.match(name) for pattern in FORBIDDEN), name)
                path = self.root / 'web' / name
                path.parent.mkdir(exist_ok=True)
                path.write_text('{}')
                with self.assertRaisesRegex(ValueError, 'forbidden'):
                    check(self.config())
                path.unlink()

    def test_vendored_standard_code_fails(self):
        for name in ('.hypertext/commits.json', '.hypertext/format.py', '.hypertext/formatter-tools/native.py',
                     '.githooks/pre-commit', 'scripts/hypertext.py', 'core/format.py', 'core/git_policy.py',
                     'core/gate.py', 'core/git_setup.py'):
            with self.subTest(name=name):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('# copy\n')
                with self.assertRaisesRegex(ValueError, 'vendored'):
                    check(self.config())
                path.unlink()

    def test_a_product_module_named_core_is_not_vendored_code(self):
        (self.root / 'core/src').mkdir(parents=True)
        (self.root / 'core/src/main.py').write_text('print(1)\n')
        self.assertEqual(check(self.config())['status'], 'passed')

    def test_python_format_configuration_is_forbidden(self):
        for name in ('ruff.toml', '.ruff.toml'):
            with self.subTest(name=name):
                (self.root / name).write_text('line-length = 120\n')
                with self.assertRaisesRegex(ValueError, 'forbidden'):
                    check(self.config())
                (self.root / name).unlink()

    def test_package_manager_must_be_the_standard_pnpm(self):
        (self.root / 'package.json').write_text(json.dumps({'name': 'site', 'packageManager': 'pnpm@11.9.0'}))
        with self.assertRaisesRegex(ValueError, 'packageManager'):
            check(self.config())
        (self.root / 'package.json').write_text(json.dumps({'name': 'site', 'packageManager': toolchains.package_manager()}))
        self.assertEqual(check(self.config())['status'], 'passed')

    def test_web_components_declare_the_standard_package_manager(self):
        # Turbo refuses to run a workspace whose package.json names no package manager.
        (self.root / 'studio.yaml').write_text(MACOS.replace('release:', '  - id: site\n    kind: pnpm\n    path: site\nrelease:'))
        (self.root / 'site').mkdir()
        (self.root / 'site/package.json').write_text(json.dumps({'name': 'site'}))
        with self.assertRaisesRegex(ValueError, r'site/package.json.*\./run setup'):
            check(self.config())
        (self.root / 'site/package.json').write_text(json.dumps({'name': 'site', 'packageManager': toolchains.package_manager()}))
        self.assertEqual(check(self.config())['status'], 'passed')

    def test_a_second_package_manager_pin_fails(self):
        manifest = {'name': 'site', 'packageManager': toolchains.package_manager(),
                    'devEngines': {'packageManager': {'name': 'pnpm', 'version': '11.9.0'}}}
        (self.root / 'package.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'devEngines'):
            check(self.config())

    def test_cloudflare_tools_a_product_declares_must_be_the_standard_versions(self):
        # cf runs the Wrangler a component installs, and the standard cf reads only what the standard Wrangler writes.
        pins = toolchains.load()
        for name in ('wrangler', 'cf'):
            for section in ('dependencies', 'devDependencies'):
                with self.subTest(name=name, section=section):
                    manifest = self.root / 'site/hosting/package.json'
                    manifest.parent.mkdir(parents=True, exist_ok=True)
                    manifest.write_text(json.dumps({'name': 'hosting', section: {name: '4.148.0'}}))
                    with self.assertRaisesRegex(ValueError, rf'site/hosting/package.json.*{name}.*{pins[name]}.*\./run setup'):
                        check(self.config())
                    manifest.write_text(json.dumps({'name': 'hosting', section: {name: pins[name]}}))
                    self.assertEqual(check(self.config())['status'], 'passed')

    def test_gradle_wrapper_must_use_the_standard_gradle(self):
        properties = self.root / 'gradle/wrapper/gradle-wrapper.properties'
        properties.parent.mkdir(parents=True)
        properties.write_text('distributionUrl=https\\://services.gradle.org/distributions/gradle-9.7.1-bin.zip\n')
        with self.assertRaisesRegex(ValueError, 'Gradle'):
            check(self.config())

    def test_release_and_signing_scripts_fail(self):
        (self.root / 'scripts').mkdir()
        (self.root / 'scripts/release.sh').write_text('xcrun notarytool submit app.zip --wait\n')
        with self.assertRaisesRegex(ValueError, 'shared release policy'):
            check(self.config())

    def test_invalid_declaration_fails(self):
        (self.root / 'studio.yaml').write_text(MACOS.replace('components:', 'toolchain:\n  node: "22"\ncomponents:'))
        from studio.config import ConfigError
        with self.assertRaises(ConfigError):
            check(self.config())

    def test_declared_apple_team_rejects_a_personal_debug_override(self):
        (self.root / 'studio.yaml').write_text(MACOS + '  macos:\n    team_id: T95VDD3A4W\n')
        project = self.root / 'Curfew.xcodeproj/project.pbxproj'
        project.parent.mkdir()
        project.write_text('DEVELOPMENT_TEAM = T95VDD3A4W;\n"DEVELOPMENT_TEAM" = "39AB9DY3K8";\n')
        with self.assertRaisesRegex(ValueError, 'team'):
            check(self.config())
        project.write_text('DEVELOPMENT_TEAM = T95VDD3A4W;\n')
        self.assertEqual(check(self.config())['status'], 'passed')


    def test_xcode_profiles_use_the_engine_build_settings(self):
        project = self.root / 'Curfew.xcodeproj/project.pbxproj'
        project.parent.mkdir()
        project.write_text('PROVISIONING_PROFILE_SPECIFIER = "$(STUDIO_PROFILE_STUDIO_HYPERTEXT_CURFEW)";\nPROVISIONING_PROFILE_SPECIFIER = "";\n')
        self.assertEqual(check(self.config())['status'], 'passed')
        project.write_text('PROVISIONING_PROFILE_SPECIFIER = "$(CURFEW_APP_PROFILE)";\n')
        with self.assertRaisesRegex(ValueError, 'STUDIO_PROFILE_'):
            check(self.config())

    def test_product_manifests_must_use_semver(self):
        (self.root / 'package.json').write_text(json.dumps({'name': 'site', 'version': '1.0', 'packageManager': toolchains.package_manager()}))
        with self.assertRaisesRegex(ValueError, 'SemVer'):
            check(self.config())
        (self.root / 'package.json').write_text(json.dumps({'name': 'site', 'version': '0.1.0-dev', 'packageManager': toolchains.package_manager()}))
        self.assertEqual(check(self.config())['status'], 'passed')

        gradle = self.root / 'app/build.gradle.kts'
        gradle.parent.mkdir(parents=True)
        gradle.write_text('android {\n    defaultConfig {\n        versionName = "1.0"\n    }\n}\n')
        with self.assertRaisesRegex(ValueError, 'SemVer'):
            check(self.config())
        gradle.write_text('android {\n    defaultConfig {\n        versionName = "0.1.0"\n    }\n}\n')
        self.assertEqual(check(self.config())['status'], 'passed')

        cargo = self.root / 'Cargo.toml'
        cargo.write_text('[package]\nname = "app"\nversion = "1.0"\n')
        with self.assertRaisesRegex(ValueError, 'SemVer'):
            check(self.config())
        cargo.write_text('[package]\nname = "app"\nversion = "0.1.0"\n')
        self.assertEqual(check(self.config())['status'], 'passed')

        project = self.root / 'Curfew.xcodeproj/project.pbxproj'
        project.parent.mkdir()
        project.write_text('MARKETING_VERSION = 1.0;\n')
        with self.assertRaisesRegex(ValueError, 'SemVer'):
            check(self.config())
        project.write_text('MARKETING_VERSION = 0.1.0;\n')
        self.assertEqual(check(self.config())['status'], 'passed')

if __name__ == '__main__':
    unittest.main()
