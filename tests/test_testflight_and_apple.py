"""Tests for TestFlight beta setup, resolved Store entitlements, headless Apple tests, and hyphenated script tests."""
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch

from studio import store, testflight
from studio.config import ConfigError, load_config
from studio.lifecycle import check_commands
from test_ios_store import APPLE_ENV, IOSRunner, ios_fixture

APP_YAML = '''schema: 1
product: example
repository: TheHypertextStudio/example
owner_repository: TheHypertextStudio/example
components:
  - id: mac
    kind: macos
    path: .
    distribution: app-store
    project: App.xcodeproj
    scheme: App
    bundle_id: studio.hypertext.apps.example
    app_name: Example
    app_store_id: "123456"
    test_mode: headless
    testflight:
      group: Mac beta
      description: Beta build
      feedback_email: beta@example.com
      marketing_url: https://example.com
      privacy_policy_url: https://example.com/privacy
      review_notes: No demo account required
      what_to_test: Test syncing
      public_link: true
release:
  macos:
    team_id: TEAM
    store:
      application_identity: "Apple Distribution: Studio (TEAM)"
      installer_identity: "3rd Party Mac Developer Installer: Studio (TEAM)"
'''


class FakeASC:
    def __init__(self, *, internal=False, link_error=None, existing_submission=None):
        self.calls = []
        self.internal = internal
        self.link_error = link_error
        self.existing_submission = existing_submission
        self.group = {
            'id': 'grp-1',
            'attributes': {
                'name': 'Mac beta',
                'isInternalGroup': internal,
                'publicLinkEnabled': False,
                'publicLink': None,
            },
        }
        self.groups_created = False

    def request(self, method, path, data=None):
        self.calls.append((method, path, data))
        if method == 'GET' and path.endswith('/betaAppLocalizations'):
            return {'data': []}
        if method == 'POST' and path == '/v1/betaAppLocalizations':
            return {'data': {'id': 'loc-1', 'attributes': data['data']['attributes']}}
        if method == 'GET' and path.endswith('/betaAppReviewDetail'):
            return {'data': {'id': 'rev-1', 'attributes': {}}}
        if method == 'PATCH' and path.startswith('/v1/betaAppReviewDetails/'):
            return {'data': {'id': 'rev-1', 'attributes': data['data']['attributes']}}
        if method == 'GET' and path.endswith('/betaBuildLocalizations'):
            return {'data': []}
        if method == 'POST' and path == '/v1/betaBuildLocalizations':
            return {'data': {'id': 'bloc-1', 'attributes': data['data']['attributes']}}
        if method == 'GET' and '/betaGroups?' in path:
            return {'data': [self.group] if (self.internal or self.groups_created) else []}
        if method == 'POST' and path == '/v1/betaGroups':
            self.groups_created = True
            return {'data': self.group}
        if method == 'GET' and path.endswith('/relationships/builds?limit=200'):
            return {'data': []}
        if method == 'POST' and path.endswith('/relationships/builds'):
            return {}
        if method == 'GET' and path.endswith('/betaAppReviewSubmission'):
            return {'data': self.existing_submission}
        if method == 'POST' and path == '/v1/betaAppReviewSubmissions':
            return {'data': {'id': 'sub-1', 'attributes': {'betaReviewState': 'WAITING_FOR_REVIEW'}}}
        if method == 'PATCH' and path == '/v1/betaGroups/grp-1':
            if self.link_error:
                raise self.link_error
            self.group['attributes'].update({
                'publicLinkEnabled': True,
                'publicLink': 'https://testflight.apple.com/join/ABCDEF12',
            })
            return {'data': self.group}
        raise AssertionError(f'Unexpected ASC call: {method} {path}')


class AppleStandardizationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def _config(self, text=APP_YAML):
        path = self.root / 'studio.yaml'
        path.write_text(text)
        return load_config(path)

    def test_store_entitlement_check_expands_team_prefix_placeholders(self):
        config, component = ios_fixture(self.root)
        (self.root / 'store.entitlements').write_bytes(plistlib.dumps({
            'aps-environment': 'production',
            'keychain-access-groups': ['$(AppIdentifierPrefix)studio.hypertext.example.app'],
        }))
        runner = IOSRunner(entitlements={
            'aps-environment': 'production',
            'keychain-access-groups': ['TEAM.studio.hypertext.example.app'],
        })
        with patch.dict(os.environ, APPLE_ENV):
            artifacts = store.prepare(config, component, self.root / 'out', '1.2.3', 42, runner=runner)
        self.assertEqual([path.name for path in artifacts], ['App-1.2.3-42.ipa'])

    def test_testflight_configures_metadata_group_review_and_public_link(self):
        component = self._config().components[0]
        client = FakeASC()
        result = testflight.configure(
            component,
            client=client,
            build_id='bld-9',
            contact={'contactEmail': 'owner@example.com'},
        )
        self.assertEqual(result, {
            'group_id': 'grp-1',
            'review_state': 'WAITING_FOR_REVIEW',
            'testflight_url': 'https://testflight.apple.com/join/ABCDEF12',
        })
        paths = [(method, path) for method, path, _ in client.calls]
        self.assertIn(('POST', '/v1/betaAppLocalizations'), paths)
        self.assertIn(('PATCH', '/v1/betaAppReviewDetails/rev-1'), paths)
        self.assertIn(('POST', '/v1/betaBuildLocalizations'), paths)
        self.assertIn(('POST', '/v1/betaGroups'), paths)
        self.assertIn(('POST', '/v1/betaGroups/grp-1/relationships/builds'), paths)
        self.assertIn(('POST', '/v1/betaAppReviewSubmissions'), paths)
        self.assertIn(('PATCH', '/v1/betaGroups/grp-1'), paths)

    def test_testflight_refuses_internal_group_and_tolerates_pending_public_link(self):
        component = self._config().components[0]
        with self.assertRaisesRegex(testflight.TestFlightError, 'internal group'):
            testflight.configure(component, client=FakeASC(internal=True), build_id='bld-9')

        client = FakeASC(link_error=store.StoreError('App Store Connect request failed (HTTP 409)'))
        result = testflight.configure(component, client=client, build_id='bld-9')
        self.assertEqual(result['group_id'], 'grp-1')
        self.assertNotIn('testflight_url', result)

    def test_testflight_config_validation_rejects_bad_urls_and_channels(self):
        with self.assertRaisesRegex(ConfigError, 'https URL'):
            self._config(APP_YAML.replace('https://example.com/privacy', 'http://example.com/privacy'))
        with self.assertRaisesRegex(ConfigError, 'app-store'):
            self._config(APP_YAML.replace('distribution: app-store', 'distribution: direct'))
        with self.assertRaisesRegex(ConfigError, 'test_mode'):
            self._config(APP_YAML.replace('test_mode: headless', 'test_mode: magic'))

    @patch('studio.lifecycle.tool_path', lambda name: f'/tools/{name}')
    @patch('studio.lifecycle.lint_config', lambda name: f'/standard/{name}')
    def test_headless_test_mode_runs_swift_test_then_unsigned_xcode_build(self):
        config = self._config()
        commands = check_commands(config.components[0], self.root)
        swift_test = next(cmd for cmd in commands if cmd[:2] == ['swift', 'test'])
        self.assertIn('--jobs', swift_test)
        self.assertFalse(any(cmd[:2] == ['xcodebuild', 'test'] for cmd in commands))
        build = commands[-1]
        self.assertEqual(build[0], 'xcodebuild')
        self.assertIn('CODE_SIGNING_ALLOWED=NO', build)

    @patch('studio.lifecycle.tool_path', lambda name: f'/tools/{name}')
    @patch('studio.lifecycle.lint_config', lambda name: f'/standard/{name}')
    @patch('studio.toolchains._install_prettier', lambda: Path('/fmt/node_modules/prettier/bin/prettier.cjs'))
    def test_scripts_component_runs_hyphenated_python_tests(self):
        yaml_text = '''schema: 1
product: example
repository: TheHypertextStudio/example
owner_repository: TheHypertextStudio/example
components:
  - id: tooling
    kind: scripts
    path: scripts
release: {}
'''
        config = self._config(yaml_text)
        scripts = self.root / 'scripts'
        (scripts / 'tests').mkdir(parents=True)
        (scripts / 'tests/test-migration.py').write_text('assert True\n')
        (scripts / 'tests/test_unit.py').write_text('')
        commands = check_commands(config.components[0], scripts)
        self.assertIn([sys.executable, '-m', 'unittest', 'tests/test_unit.py'], commands)
        self.assertIn([sys.executable, '-B', 'tests/test-migration.py'], commands)


if __name__ == '__main__':
    unittest.main()
