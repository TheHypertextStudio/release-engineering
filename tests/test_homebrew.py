"""The homebrew-tap kind: a Homebrew tap's casks are styled, tested and installed on a clean Mac."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import homebrew
from studio.acceptance import run as acceptance
from studio.config import ConfigError, load_config
from studio.lifecycle import check_commands
from studio.plan import plan
from studio.toolchains import load

TAP = '''schema: 1
product: homebrew-tap
repository: TheHypertextStudio/homebrew-tap
owner_repository: TheHypertextStudio/homebrew-tap
components:
  - id: casks
    kind: homebrew-tap
    path: .
release: {}
'''

CASK = '''cask "curfew" do
  version "0.0.25"
  sha256 "f274e6a8b87d7dd45cdb840896aea9b4872aadc52c2d989eda93bd02f2cb59d1"

  url "https://github.com/TheHypertextStudio/curfew/releases/download/v#{version}/Curfew-v#{version}.dmg"
  name "Curfew"
  app "Curfew.app"
end
'''

HOSTED = {'GITHUB_ACTIONS': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted', 'RUNNER_OS': 'macOS'}


class TapProduct(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'Casks').mkdir()
        (self.root / 'Casks/curfew.rb').write_text(CASK)
        (self.root / 'Tests/Packaging').mkdir(parents=True)
        (self.root / 'Tests/Packaging/cask_cli_test.rb').write_text('puts "ok"\n')

    def config(self, text=TAP):
        (self.root / 'studio.yaml').write_text(text)
        return load_config(self.root / 'studio.yaml')


class TapConfigTests(TapProduct):
    def test_a_tap_is_a_component_kind_without_distribution(self):
        self.assertEqual(self.config().components[0]['kind'], 'homebrew-tap')
        with self.assertRaisesRegex(ConfigError, 'distribution'):
            self.config(TAP.replace('    path: .\n', '    path: .\n    distribution: direct\n'))

    def test_the_tap_name_comes_from_the_homebrew_repository_name(self):
        self.assertEqual(homebrew.tap_name('TheHypertextStudio/homebrew-tap'), 'thehypertextstudio/tap')
        with self.assertRaisesRegex(ConfigError, 'homebrew-'):
            self.config(TAP.replace('repository: TheHypertextStudio/homebrew-tap\nowner', 'repository: TheHypertextStudio/casks\nowner'))

    def test_tap_lanes_run_on_a_hosted_mac(self):
        lane = plan(self.config())['lanes'][0]
        self.assertEqual((lane['runner'], lane['apple']), (load()['xcode_runner'], False))


class TapCheckTests(TapProduct):
    def test_checks_style_every_cask_then_run_every_ruby_test_under_homebrew(self):
        commands = check_commands(self.config().components[0], self.root)
        self.assertEqual(commands[0], [*homebrew.BREW, 'style', 'Casks/curfew.rb'])
        self.assertEqual(commands[1], [*homebrew.BREW, 'ruby', 'Tests/Packaging/cask_cli_test.rb'])

    def test_a_cask_must_pin_its_version_and_digest(self):
        for line in ('  sha256 :no_check\n', '  version :latest\n'):
            with self.subTest(line=line):
                text = CASK.replace('  sha256 "f274e6a8b87d7dd45cdb840896aea9b4872aadc52c2d989eda93bd02f2cb59d1"\n', line) \
                    if 'sha256' in line else CASK.replace('  version "0.0.25"\n', line)
                (self.root / 'Casks/curfew.rb').write_text(text)
                with self.assertRaisesRegex(ConfigError, 'pin'):
                    check_commands(self.config().components[0], self.root)

    def test_a_tap_without_casks_fails(self):
        (self.root / 'Casks/curfew.rb').unlink()
        with self.assertRaisesRegex(ConfigError, 'Casks'):
            check_commands(self.config().components[0], self.root)


class TapAcceptanceTests(TapProduct):
    def fake(self, installed, history=()):
        calls = []
        info = {'casks': [{'token': 'curfew', 'version': '0.0.25', 'artifacts': [{'app': ['Curfew.app']}, {'uninstall': [{}]}]}]}
        tapped = self.root / 'tapped'
        state = {}

        def runner(command, cwd):
            calls.append(command)
            if command[-3:-1] == ['install', '--cask']:
                installed.mkdir(parents=True, exist_ok=True)
                state['version'] = homebrew.PINNED_VERSION.search((tapped / 'Casks/curfew.rb').read_text()).group(0).split('"')[1]
            if command[-3:-1] == ['upgrade', '--cask']:
                state['version'] = '0.0.25'
            if command[-3:-1] == ['uninstall', '--cask']:
                installed.rmdir()
            return 0

        def capture(command):
            calls.append(command)
            if command[-2:] == ['--repository', 'thehypertextstudio/tap']:
                return str(tapped)
            if 'log' in command:
                return '\n'.join(commit for commit, _ in history)
            if 'show' in command:
                return next(text for commit, text in history if command[-1] == f'{commit}:./Casks/curfew.rb')
            if 'info' in command:
                return json.dumps(info)
            if 'list' in command:
                return f'curfew {state["version"]}'
            raise AssertionError(command)

        return calls, runner, capture, tapped

    def test_every_cask_installs_verifies_reinstalls_and_uninstalls_on_a_clean_mac(self):
        applications = self.root / 'Applications'
        calls, runner, capture, tapped = self.fake(applications / 'Curfew.app')
        with patch.dict(os.environ, HOSTED), patch('studio.homebrew.APPLICATIONS', applications):
            homebrew.acceptance(self.config(), self.config().components[0], self.root, runner, capture)
        self.assertEqual((tapped / 'Casks/curfew.rb').read_text(), CASK)
        lines = [' '.join(command) for command in calls]
        self.assertIn(' '.join([*homebrew.BREW, 'tap-new', '--no-git', 'thehypertextstudio/tap']), lines)
        app = str(applications / 'Curfew.app')
        order = [next(i for i, line in enumerate(lines) if needle in line) for needle in (
            'install --cask thehypertextstudio/tap/curfew', f'codesign --verify --deep --strict --verbose=2 {app}',
            f'spctl --assess --type execute --verbose {app}', f'stapler validate {app}', 'uninstall --cask thehypertextstudio/tap/curfew')]
        self.assertEqual(order, sorted(order))
        self.assertEqual(sum('install --cask thehypertextstudio/tap/curfew' in line and 'uninstall' not in line for line in lines), 2)

    def test_a_cask_upgrades_from_the_version_people_have_now(self):
        applications = self.root / 'Applications'
        calls, runner, capture, tapped = self.fake(applications / 'Curfew.app', [
            ('c3', CASK), ('c2', CASK + '# reworded\n'), ('c1', CASK.replace('0.0.25', '0.0.24')), ('c0', CASK.replace('0.0.25', '0.0.23'))])
        with patch.dict(os.environ, HOSTED), patch('studio.homebrew.APPLICATIONS', applications):
            homebrew.acceptance(self.config(), self.config().components[0], self.root, runner, capture)
        brewed = [command[len(homebrew.BREW)] for command in calls if command[-1] == 'thehypertextstudio/tap/curfew']
        self.assertEqual([verb for verb in brewed if verb != 'info'], [
            'install', 'install', 'uninstall', 'install', 'upgrade', 'uninstall'])
        self.assertEqual((tapped / 'Casks/curfew.rb').read_text(), CASK)

    def test_an_upgrade_that_keeps_the_old_version_fails(self):
        applications = self.root / 'Applications'
        calls, runner, capture, tapped = self.fake(applications / 'Curfew.app', [('c1', CASK.replace('0.0.25', '0.0.24'))])

        def stuck(command, cwd):
            return 0 if 'upgrade' in command else runner(command, cwd)

        with patch.dict(os.environ, HOSTED), patch('studio.homebrew.APPLICATIONS', applications):
            with self.assertRaisesRegex(RuntimeError, '0.0.24 instead of curfew 0.0.25'):
                homebrew.acceptance(self.config(), self.config().components[0], self.root, stuck, capture)

    def test_a_cask_that_installs_another_version_fails(self):
        applications = self.root / 'Applications'
        calls, runner, capture, tapped = self.fake(applications / 'Curfew.app')

        def other(command):
            return 'curfew 0.0.24' if 'list' in command else capture(command)

        with patch.dict(os.environ, HOSTED), patch('studio.homebrew.APPLICATIONS', applications):
            with self.assertRaisesRegex(RuntimeError, '0.0.25'):
                homebrew.acceptance(self.config(), self.config().components[0], self.root, runner, other)

    def test_acceptance_never_touches_a_developer_mac(self):
        calls = []
        with patch.dict(os.environ, {'RUNNER_ENVIRONMENT': 'self-hosted', 'RUNNER_OS': 'macOS'}):
            homebrew.acceptance(self.config(), self.config().components[0], self.root,
                                lambda command, cwd: calls.append(command), lambda command: calls.append(command))
        self.assertEqual(calls, [])

    def test_the_lane_acceptance_step_reaches_the_tap(self):
        with patch('studio.homebrew.acceptance') as tap:
            acceptance(self.root, self.config().components[0], lambda command, cwd: 0)
        tap.assert_called_once()


if __name__ == '__main__':
    unittest.main()
