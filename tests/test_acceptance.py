import json
import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import acceptance, installer
from studio.config import ConfigError, load_config
from studio.lifecycle import check_commands, run

BASE = '''schema: 1
product: curfew
repository: TheHypertextStudio/curfew
owner_repository: TheHypertextStudio/curfew
components:
{components}
release: {{}}
'''
APP = '''  - id: app
    kind: macos
    path: .
    distribution: direct
    project: Curfew.xcodeproj
    scheme: Curfew
    test_plan: CurfewTests
    ui_test_plan: CurfewUITests
    bundle_id: studio.hypertext.apps.curfew
'''


def tool(name):
    return f'/tools/{name}'


def config_for(root, components):
    (root / 'studio.yaml').write_text(BASE.format(components=components))
    return load_config(root / 'studio.yaml')


@patch('studio.lifecycle.tool_path', tool)
@patch('studio.lifecycle.lint_config', lambda name: f'/standard/{name}')
@patch('studio.acceptance.tool_path', tool)
@patch('studio.toolchains._install_prettier', lambda: Path('/fmt/node_modules/prettier/bin/prettier.cjs'))
class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def test_ui_test_plan_is_a_mac_fact(self):
        self.assertEqual(config_for(self.root, APP).components[0]['ui_test_plan'], 'CurfewUITests')
        with self.assertRaisesRegex(ConfigError, 'ui_test_plan'):
            config_for(self.root, '  - id: kit\n    kind: swiftpm\n    path: .\n    ui_test_plan: KitUITests\n')

    def test_mac_acceptance_runs_the_declared_ui_plan_and_keeps_its_screenshots(self):
        config = config_for(self.root, APP)
        calls = []
        run(config, 'acceptance', component='app', runner=lambda argv, cwd: calls.append(argv) or 0)
        test, export = calls
        self.assertEqual(test[:2], ['xcodebuild', 'test'])
        self.assertEqual(test[test.index('-testPlan') + 1], 'CurfewUITests')
        self.assertIn('build/ui-tests.xcresult', test)
        self.assertEqual(export[:4], ['xcrun', 'xcresulttool', 'export', 'attachments'])
        self.assertIn('build/screenshots', export)

    def test_screenshots_stay_inside_the_artifact_budget(self):
        shots = self.root / 'build/screenshots'
        shots.mkdir(parents=True)
        for index in range(5):
            (shots / f'{index}.png').write_bytes(b'x' * 400)
        (shots / 'manifest.json').write_text('{}')
        kept = acceptance.trim_screenshots(shots, budget=1000)
        self.assertEqual(kept, ['0.png', '1.png'])
        self.assertEqual(sorted(path.name for path in shots.iterdir()), ['0.png', '1.png'])

    def test_web_acceptance_checks_links_and_runs_playwright_when_declared_natively(self):
        config = config_for(self.root, '  - id: website\n    kind: static-site\n    path: landing\n    distribution: workers\n')
        site = self.root / 'landing'
        assets = site / '.cloudflare/output/v1/workers/default/assets'
        (assets / 'releases').mkdir(parents=True)
        (assets / 'index.html').write_text('<a href="/releases/">Notes</a><a href="/docs/start">Docs</a><img src="/logo.png">')
        (assets / 'releases/index.html').write_text('<a href="0.0.26.html">0.0.26</a><a href="../">Home</a>')
        (site / 'cloudflare.config.ts').write_text('export default {}\n')
        calls = []
        with self.assertRaisesRegex(RuntimeError, 'logo.png'):
            run(config, 'acceptance', component='website', runner=lambda argv, cwd: calls.append(argv) or 0)
        (assets / 'logo.png').write_bytes(b'png')
        with self.assertRaisesRegex(RuntimeError, '0.0.26.html'):
            run(config, 'acceptance', component='website', runner=lambda argv, cwd: 0)
        (assets / 'releases/0.0.26.html').write_text('notes')
        run(config, 'acceptance', component='website', runner=lambda argv, cwd: calls.append(argv) or 0)
        self.assertEqual(calls, [])
        (site / 'playwright.config.mjs').write_text('export default {}\n')
        with patch.object(acceptance, 'can_install_system_packages', return_value=True):
            run(config, 'acceptance', component='website', runner=lambda argv, cwd: calls.append(argv) or 0)
        self.assertEqual(calls, [['pnpm', 'exec', 'playwright', 'install', '--with-deps'],
                                 ['pnpm', 'exec', 'playwright', 'test', '--workers=2']])
        # A self-hosted guest has no sudo and its image already carries the browser libraries.
        calls.clear()
        with patch.object(acceptance, 'can_install_system_packages', return_value=False):
            run(config, 'acceptance', component='website', runner=lambda argv, cwd: calls.append(argv) or 0)
        self.assertEqual(calls, [['pnpm', 'exec', 'playwright', 'install'],
                                 ['pnpm', 'exec', 'playwright', 'test', '--workers=2']])

    def test_system_packages_need_root_or_sudo_without_a_password(self):
        with patch.object(acceptance.os, 'geteuid', return_value=0), \
                patch.object(acceptance.subprocess, 'run') as sudo:
            self.assertTrue(acceptance.can_install_system_packages())
            sudo.assert_not_called()
        with patch.object(acceptance.os, 'geteuid', return_value=1001):
            for code, expected in ((0, True), (1, False)):
                with patch.object(acceptance.subprocess, 'run') as sudo:
                    sudo.return_value.returncode = code
                    self.assertEqual(acceptance.can_install_system_packages(), expected)
                    self.assertEqual(sudo.call_args.args[0], ['sudo', '-n', 'true'])
            with patch.object(acceptance.subprocess, 'run', side_effect=FileNotFoundError('sudo')):
                self.assertFalse(acceptance.can_install_system_packages())

    def test_repository_scripts_are_a_component_kind_with_native_test_runners(self):
        config = config_for(self.root, '  - id: tooling\n    kind: scripts\n    path: scripts\n')
        scripts = self.root / 'scripts'
        (scripts / 'node_modules/dep').mkdir(parents=True)
        (scripts / 'release.test.mjs').write_text('')
        (scripts / 'node_modules/dep/ignored.test.mjs').write_text('')
        (scripts / 'ownership.test.sh').write_text('true\n')
        commands = check_commands(config.components[0], scripts)
        self.assertEqual(commands[0][0], 'env')
        self.assertEqual(commands[0][2:4], ['/tools/eslint', '--config'])
        self.assertEqual(commands[1][0], 'node')
        self.assertIn('--check', commands[1])
        self.assertIn(['node', '--test', 'release.test.mjs'], commands)
        self.assertIn(['bash', 'ownership.test.sh'], commands)
        with self.assertRaisesRegex(ConfigError, 'distribution'):
            config_for(self.root, '  - id: tooling\n    kind: scripts\n    path: scripts\n    distribution: npm\n')

    def test_repository_scripts_lint_shell_and_python_and_run_python_tests(self):
        import sys
        config = config_for(self.root, '  - id: tooling\n    kind: scripts\n    path: scripts\n')
        scripts = self.root / 'scripts'
        (scripts / 'tests').mkdir(parents=True)
        (scripts / 'vm.sh').write_text('#!/bin/sh\n')
        (scripts / 'route.py').write_text('')
        (scripts / 'tests/test_route.py').write_text('')
        (scripts / 'capture_test.py').write_text('')
        commands = check_commands(config.components[0], scripts)
        self.assertIn(['/tools/shellcheck', '--rcfile', '/standard/shellcheckrc', '--', 'vm.sh'], commands)
        self.assertIn(['/tools/ruff', 'check', '--config', '/standard/ruff.toml', '--', 'capture_test.py', 'route.py',
                       'tests/test_route.py'], commands)
        self.assertIn([sys.executable, '-m', 'unittest', 'capture_test.py', 'tests/test_route.py'], commands)

    def test_repository_scripts_install_the_tools_their_checks_run(self):
        from studio import toolchains
        self.assertTrue({'shellcheck', 'ruff'} <= toolchains.required_tools({'scripts'}))


class InstallerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        config_for(self.root, APP.replace('    bundle_id', '    macos:\n      app_name: Curfew\n    bundle_id'))
        text = (self.root / 'studio.yaml').read_text().replace('release: {}', "release:\n  macos:\n    sparkle:\n      feed_url: https://thecurfew.app/appcast.xml\n      public_key: KEY=\n")
        (self.root / 'studio.yaml').write_text(text)
        self.config = load_config(self.root / 'studio.yaml')
        self.candidate = self.root / 'candidate'
        (self.candidate / 'app/direct').mkdir(parents=True)
        (self.candidate / 'app/direct/Curfew-0.0.27-9.dmg').write_bytes(b'dmg')
        import hashlib
        (self.candidate / 'candidate.json').write_text(json.dumps({'artifacts': [
            {'component': 'app', 'channel': 'direct', 'path': 'app/direct/Curfew-0.0.27-9.dmg', 'sha256': hashlib.sha256(b'dmg').hexdigest()}]}))
        self.applications = self.root / 'Applications'
        self.applications.mkdir()
        self.info = {'CFBundleIdentifier': 'studio.hypertext.apps.curfew', 'SUFeedURL': 'https://thecurfew.app/appcast.xml', 'SUPublicEDKey': 'KEY='}

    def runner(self, calls):
        def run(command, **kwargs):
            calls.append(command)
            if command[:2] == ['hdiutil', 'attach']:
                mount = Path(command[command.index('-mountpoint') + 1])
                app = mount / 'Curfew.app/Contents'
                app.mkdir(parents=True)
                (app / 'Info.plist').write_bytes(plistlib.dumps(self.info))
            if command[:2] == ['ditto', '--noqtn'] or command[0] == 'ditto':
                import shutil
                shutil.copytree(command[-2], command[-1])
            if command[0] == 'pgrep':
                return '4242\n'
            return ''
        return run

    def test_the_signed_dmg_installs_verifies_and_launches_on_a_clean_mac(self):
        calls = []
        result = installer.accept(self.config, self.candidate, runner=self.runner(calls), applications=self.applications, settle=0)
        names = [' '.join(command[:3]) for command in calls]
        for expected in ('hdiutil attach -nobrowse', 'codesign --verify --deep', 'spctl --assess --type', 'xcrun stapler validate', 'open -n'):
            self.assertTrue(any(name.startswith(expected) for name in names), expected)
        self.assertEqual(result['app']['state'], 'passed')

    def test_a_feed_key_that_differs_from_the_declaration_fails(self):
        self.info['SUPublicEDKey'] = 'OTHER='
        with self.assertRaisesRegex(installer.InstallerError, 'SUPublicEDKey'):
            installer.accept(self.config, self.candidate, runner=self.runner([]), applications=self.applications, settle=0)

    def test_bytes_that_differ_from_the_manifest_never_install(self):
        (self.candidate / 'app/direct/Curfew-0.0.27-9.dmg').write_bytes(b'tampered')
        calls = []
        with self.assertRaisesRegex(installer.InstallerError, 'digest'):
            installer.accept(self.config, self.candidate, runner=self.runner(calls), applications=self.applications, settle=0)
        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()
