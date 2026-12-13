"""iPhone and iPad apps ship through TestFlight and the App Store like Mac App Store apps."""
import hashlib
import io
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from studio import ci, macos, store
from studio.candidate import write_candidate
from studio.config import Config, packaged
from studio.plan import plan
import test_config
from test_store import AppleAPI

APPLE_ENV = {'APPLE_API_PRIVATE_KEY': 'pem', 'APPLE_API_KEY_ID': 'ABC', 'APPLE_API_ISSUER': 'issuer'}


def ios_fixture(root):
    (root / 'store.entitlements').write_bytes(plistlib.dumps({'aps-environment': 'production'}))
    component = {'id': 'phone', 'kind': 'ios', 'path': '.', 'distribution': 'app-store', 'project': 'App.xcodeproj',
                 'scheme': 'App', 'app_store_id': '123', 'bundle_id': 'studio.hypertext.example.app', 'app_name': 'App',
                 'entitlements': 'store.entitlements', 'store_provisioning_profiles': {'studio.hypertext.example.app': 'App Store'}}
    config = Config(root, {'product': 'app', 'repository': 'studio/app', 'owner_repository': 'studio/app', 'components': [component],
                           'release': {'macos': {'team_id': 'TEAM', 'store': {'application_identity': 'Apple Distribution: Studio (TEAM)'}}}})
    return config, component


class IOSRunner:
    def __init__(self, entitlements=None):
        self.calls = []
        self.entitlements = entitlements or {'aps-environment': 'production'}

    def __call__(self, command, cwd, **kwargs):
        self.calls.append(command)
        if command[:2] == ['security', 'find-identity']:
            return 'Apple Distribution: Studio (TEAM)'
        if '-exportArchive' in command:
            export = Path(command[command.index('-exportPath') + 1])
            export.mkdir(parents=True)
            info = {'CFBundleIdentifier': 'studio.hypertext.example.app', 'CFBundleShortVersionString': '1.2.3', 'CFBundleVersion': '42',
                    'CFBundleExecutable': 'App'}
            with zipfile.ZipFile(export / 'App.ipa', 'w') as archive:
                archive.writestr('Payload/App.app/Info.plist', plistlib.dumps(info))
                archive.writestr('Payload/App.app/App', b'\xcf\xfa\xed\xfe' + b'binary')
        if command[:2] == ['codesign', '-d']:
            return plistlib.dumps(self.entitlements).decode()
        if command[:2] == ['lipo', '-archs']:
            return 'arm64'
        return ''


def ios_candidate(root):
    (root / 'App.ipa').write_bytes(b'ipa')
    return write_candidate(root / 'candidate.json', dict(
        schema=1, id='candidate-42', product='app', repository='studio/app', source_sha='a' * 40, workflow_run_id=42,
        workflow_run_attempt=1, tooling_revision='b' * 40, version='1.2.3', build_number=42,
        artifacts=[dict(component='phone', channel='app-store', path='App.ipa', sha256=hashlib.sha256(b'ipa').hexdigest(), size=3)],
        checks={'phone': 'passed'}, prerequisites={}, compatibility={}))


class IOSAPI(AppleAPI):
    def request(self, method, path, data=None):
        result = super().request(method, path, data)
        for record in [*result.get('included', []), *result.get('data', [])] if isinstance(result.get('data'), list) else []:
            attributes = record.get('attributes', {})
            if attributes.get('platform') == 'MAC_OS':
                attributes['platform'] = 'IOS'
        return result


class IOSDistributionTests(unittest.TestCase):
    def test_ios_apps_ship_only_through_the_app_store(self):
        ios = test_config.MACOS.replace('kind: macos', 'kind: ios')
        loader = test_config.ConfigTests()
        self.assertEqual(loader.load(ios.replace('distribution: direct', 'distribution: app-store')).components[0]['distribution'], 'app-store')
        with self.assertRaisesRegex(Exception, 'distribution'):
            loader.load(ios)

    def test_store_package_is_a_signed_ipa_without_mac_packaging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            runner = IOSRunner()
            with patch.dict(os.environ, APPLE_ENV):
                artifacts = store.prepare(config, component, root / 'out', '1.2.3', 42, runner=runner)
            self.assertEqual([path.name for path in artifacts], ['App-1.2.3-42.ipa'])
            archive = next(command for command in runner.calls if command[0] == 'xcodebuild' and 'archive' in command)
            self.assertEqual(archive[archive.index('-destination') + 1], 'generic/platform=iOS')
            self.assertFalse(any(command[0] in {'productbuild', 'pkgutil'} for command in runner.calls))
            self.assertFalse(any('find-certificate' in command for command in runner.calls))
            # iPhone builds are arm64 only, so the Mac universal requirement does not apply.
            self.assertFalse(any(argument.startswith('ARCHS=') for argument in archive))

    def test_candidate_archives_with_production_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            component['build_settings'] = {'staging': {'API_ORIGIN': 'https://staging.example.com'}, 'production': {'API_ORIGIN': 'https://example.com'}}
            runner = IOSRunner()
            with patch.dict(os.environ, APPLE_ENV):
                store.prepare(config, component, root / 'out', '1.2.3', 42, runner=runner)
            archive = next(command for command in runner.calls if command[0] == 'xcodebuild' and 'archive' in command)
            self.assertIn('API_ORIGIN=https://example.com', archive)
            self.assertNotIn('API_ORIGIN=https://staging.example.com', archive)
            # Engine-owned settings come last, so a product setting cannot replace them.
            self.assertLess(archive.index('API_ORIGIN=https://example.com'), archive.index('DEVELOPMENT_TEAM=TEAM'))

    def test_store_package_rejects_an_ipa_that_differs_from_the_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            component['bundle_id'] = 'studio.hypertext.example.other'
            with patch.dict(os.environ, APPLE_ENV), self.assertRaisesRegex(macos.MacOSError, 'bundle identifier'):
                store.prepare(config, component, root / 'out', '1.2.3', 42, runner=IOSRunner())

    def test_store_package_must_carry_the_declared_entitlement_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            runner = IOSRunner(entitlements={'aps-environment': 'development'})
            with patch.dict(os.environ, APPLE_ENV), self.assertRaisesRegex(store.StoreError, 'declared entitlements'):
                store.prepare(config, component, root / 'out', '1.2.3', 42, runner=runner)

    def test_upload_sends_the_ipa_as_an_ios_build(self):
        class Missing(AppleAPI):
            def request(self, method, path, data=None):
                return {'data': []} if path.startswith('/v1/builds?') else super().request(method, path, data)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            artifact = ios_candidate(root)
            calls = []
            with patch.dict(os.environ, APPLE_ENV):
                result = store.upload(config, artifact, component, authorized_digest=artifact.digest, client=Missing(),
                                      runner=lambda command, cwd, **kwargs: calls.append(command))
            self.assertEqual(result['state'], 'completed')
            upload = next(command for command in calls if '--upload-app' in command)
            self.assertEqual(upload[upload.index('--type') + 1], 'ios')
            self.assertTrue(upload[upload.index('--file') + 1].endswith('App.ipa'))

    def test_review_submission_uses_the_ios_platform(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            artifact = ios_candidate(root)
            api = IOSAPI()
            result = store.submit(config, artifact, component, authorized_digest=artifact.digest, client=api)
            self.assertEqual(result['state'], 'apple-pending')
            self.assertTrue(any('filter%5Bplatform%5D=IOS' in path for _, path, _ in api.calls))
            review = next(data for method, path, data in api.calls if method == 'POST' and path == '/v1/reviewSubmissions')
            self.assertEqual(review['data']['attributes']['platform'], 'IOS')

    def test_an_app_without_a_store_record_is_checked_but_not_delivered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            self.assertTrue(packaged(component))
            del component['app_store_id']
            self.assertFalse(packaged(component))
            self.assertFalse(plan(config)['candidate'])
            self.assertFalse(plan(config)['app_store'])
            self.assertTrue(plan(config)['lanes'][0]['apple'])
            artifact = ios_candidate(root)
            with self.assertRaisesRegex(store.StoreError, 'app_store_id'):
                store.submit(config, artifact, component, authorized_digest=artifact.digest, client=IOSAPI())

    def test_candidate_delivers_store_builds_to_testflight(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = ios_fixture(root)
            unrecorded = {**component, 'id': 'tablet'}
            del unrecorded['app_store_id']
            config.data['components'].append(unrecorded)
            artifact = ios_candidate(root)
            uploaded = []
            with patch('studio.store.upload', lambda config, candidate, component, **kwargs: uploaded.append(component['id']) or {'state': 'completed'}):
                results = ci.testflight(config, artifact)
            self.assertEqual(uploaded, ['phone'])
            self.assertEqual(results, {'phone': {'state': 'completed'}})

    def test_promotion_orders_ios_apps_with_mac_apps(self):
        ordered = ci.promotion_order([{'id': 'site', 'kind': 'static-site'}, {'id': 'phone', 'kind': 'ios'}, {'id': 'api', 'kind': 'cloud-run'}])
        self.assertEqual([item['kind'] for item in ordered], ['cloud-run', 'ios', 'static-site'])


if __name__ == '__main__':
    unittest.main()
