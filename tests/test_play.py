import os
import re
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import zipfile

from studio import maven, play
from studio.config import Config

COMPONENT = {'id': 'android', 'kind': 'gradle', 'path': '.', 'distribution': 'play', 'application_id': 'app.logdate'}


def _proto_bytes(field_number, payload):
    def varint(n):
        out = bytearray()
        while True:
            byte = n & 0x7F
            n >>= 7
            if n:
                out.append(byte | 0x80)
            else:
                out.append(byte)
                return bytes(out)

    return varint((field_number << 3) | 2) + varint(len(payload)) + payload


def _fake_manifest(code, name):
    ns = play.ANDROID_NS.encode('utf-8')
    attr_code = _proto_bytes(1, ns) + _proto_bytes(2, b'versionCode') + _proto_bytes(3, str(code).encode('utf-8'))
    attr_name = _proto_bytes(1, ns) + _proto_bytes(2, b'versionName') + _proto_bytes(3, str(name).encode('utf-8'))
    element = _proto_bytes(3, b'manifest') + _proto_bytes(4, attr_code) + _proto_bytes(4, attr_name)
    return _proto_bytes(1, element)


class Client:
    def __init__(self):
        self.calls = []

    def request(self, method, path, data=None, upload=None):
        self.calls.append((method, path, data, upload))
        if path.endswith('/edits') and method == 'POST':
            return {'id': 'edit-1'}
        if method == 'GET':
            return getattr(self, 'published', {}).get(path.rsplit('/', 1)[-1], {})
        if '/bundles' in path:
            return {'versionCode': getattr(self, 'version_code', 1201)}
        return {}


class PlayTests(unittest.TestCase):
    def test_candidate_bundle_is_signed_and_versioned_by_the_engine(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'), init_script=Path('/tmp/signing.init.gradle'))
        self.assertEqual(command[:2], ['./gradlew', 'bundleRelease'])
        self.assertIn('-Pandroid.injected.version.code=1201', command)
        self.assertIn('-Pandroid.injected.version.name=1.4.0', command)
        self.assertIn('--init-script', command)
        self.assertIn('/tmp/signing.init.gradle', command)
        self.assertFalse(any('signing.store' in item for item in command))
        self.assertFalse(any('PASSWORD' in item and '=' in item and not item.endswith('_PASSWORD') for item in command))
        with self.assertRaisesRegex(ValueError, 'init_script'):
            play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'))

    def test_a_flavored_app_bundles_the_variant_it_ships(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'), variant='gmsRelease', init_script=Path('/tmp/signing.init.gradle'))
        self.assertEqual(command[:2], ['./gradlew', 'bundleGmsRelease'])
        self.assertEqual(play.bundle_directory({'release_variant': 'gmsRelease'}), 'gmsRelease')
        self.assertEqual(play.bundle_directory({}), 'release')

    def test_an_unsigned_bundle_needs_no_upload_key(self):
        command = play.bundle_command('1.4.0', 1201, None)
        self.assertFalse(any('signing' in item or 'init-script' in item for item in command))
        self.assertEqual(play.bundle_env({'PATH': '/bin'}, signed=False), {'PATH': '/bin'})
        with self.assertRaisesRegex(ValueError, 'Play signing requires'):
            play.bundle_env({'PATH': '/bin'})

    def test_bundle_env_uses_only_posix_safe_variable_names(self):
        env = play.bundle_env(
            {'PATH': '/bin', 'ANDROID_UPLOAD_KEYSTORE_PASSWORD': 'store-pw', 'ANDROID_UPLOAD_KEY_ALIAS': 'upload', 'ANDROID_UPLOAD_KEY_PASSWORD': 'key-pw'},
            signed=True,
            keystore=Path('/tmp/upload.jks'),
            variant='gmsRelease',
        )
        self.assertEqual(env['ANDROID_UPLOAD_KEYSTORE_PATH'], '/tmp/upload.jks')
        self.assertEqual(env['STUDIO_PLAY_VARIANT'], 'gmsRelease')
        for key in env:
            self.assertRegex(key, r'^[A-Za-z_][A-Za-z0-9_]*$')

    def test_signing_init_script_creates_and_removes_private_gradle_script(self):
        with play.signing_init_script() as script:
            self.assertTrue(script.is_file())
            self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o600)
            content = script.read_text(encoding='utf-8')
            self.assertIn('androidComponents', content)
            self.assertIn('studioRelease', content)
            self.assertIn('ANDROID_UPLOAD_KEYSTORE_PATH', content)
            self.assertIn("debugSymbolLevel = 'FULL'", content)
        self.assertFalse(script.exists())

    def test_verify_signed_bundle_rejects_unsigned_and_accepts_signed_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            unsigned = Path(directory) / 'unsigned.aab'
            with zipfile.ZipFile(unsigned, 'w') as archive:
                archive.writestr('base/manifest/AndroidManifest.xml', _fake_manifest(1, '0.1.0'))
            with self.assertRaisesRegex(ValueError, 'unsigned'):
                play.verify_signed_bundle(unsigned, verify_tool=False)

            signed = Path(directory) / 'signed.aab'
            with zipfile.ZipFile(signed, 'w') as archive:
                archive.writestr('base/manifest/AndroidManifest.xml', _fake_manifest(2, '0.1.1'))
                archive.writestr('META-INF/MANIFEST.MF', b'Manifest-Version: 1.0\n')
                archive.writestr('META-INF/UPLOAD.SF', b'Signature-Version: 1.0\n')
                archive.writestr('META-INF/UPLOAD.RSA', b'pkcs7')
            play.verify_signed_bundle(signed, verify_tool=False, expected_version_code=2, expected_version_name='0.1.1')

            with self.assertRaisesRegex(ValueError, 'versionCode is 2, expected 3'):
                play.verify_signed_bundle(signed, verify_tool=False, expected_version_code=3)

            with self.assertRaisesRegex(ValueError, 'versionName'):
                play.verify_signed_bundle(signed, verify_tool=False, expected_version_name='0.2.0')

            with mock.patch('studio.play.shutil.which', return_value='/usr/bin/jarsigner'), \
                    mock.patch('studio.play.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout='jar verified.\n', stderr='')):
                play.verify_signed_bundle(signed, verify_tool=True)

            with mock.patch('studio.play.shutil.which', return_value='/usr/bin/jarsigner'), \
                    mock.patch('studio.play.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout='', stderr='jar is unsigned')):
                with self.assertRaisesRegex(ValueError, 'jarsigner verification failed'):
                    play.verify_signed_bundle(signed, verify_tool=True)

    def test_build_local_bundle_discovers_keystore_password_and_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'product'
            root.mkdir()
            state_home = Path(directory) / 'state'
            signing_dir = state_home / 'hypertext-studio' / 'signing' / 'example-android'
            signing_dir.mkdir(parents=True)
            keystore = signing_dir / 'upload.jks'
            keystore.write_bytes(b'jks')
            (signing_dir / 'upload-keystore.password').write_text('secret-pass\n', encoding='utf-8')
            output_aab = Path(directory) / 'out' / 'docket.aab'

            config = Config(root, {
                'product': 'example-android',
                'components': [{
                    'id': 'app',
                    'kind': 'gradle',
                    'path': '.',
                    'distribution': 'play',
                    'application_id': 'studio.hypertext.example',
                    'inputs': {'EXAMPLE_API_URL': 'https://api.example.com'},
                }],
            })
            recorded = {}

            def fake_gradle(command, cwd, check, env):
                recorded['command'] = command
                recorded['env'] = dict(env)
                recorded['init_exists'] = Path(command[command.index('--init-script') + 1]).is_file()
                built = Path(cwd) / 'app' / 'build' / 'outputs' / 'bundle' / 'release' / 'app-release.aab'
                built.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(built, 'w') as archive:
                    archive.writestr('base/manifest/AndroidManifest.xml', _fake_manifest(2, '0.1.0'))
                    archive.writestr('META-INF/MANIFEST.MF', b'Manifest-Version: 1.0\n')
                    archive.writestr('META-INF/UPLOAD.SF', b'Signature-Version: 1.0\n')
                    archive.writestr('META-INF/UPLOAD.RSA', b'pkcs7')
                    archive.writestr('BUNDLE-METADATA/com.android.tools.build.obfuscation/proguard.map', b'map')
                    archive.writestr('base/lib/arm64-v8a/libexample.so', b'elf')
                    archive.writestr('BUNDLE-METADATA/com.android.tools.build.debugsymbols/arm64-v8a/libexample.so.sym', b'sym')

            with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(state_home)}, clear=True), \
                    mock.patch('studio.play.subprocess.run', side_effect=fake_gradle), \
                    mock.patch('studio.play.shutil.which', return_value=None):
                client = Client()
                client.published = {'bundles': {'bundles': [{'versionCode': 1}]}}
                result = play.build_local_bundle(config, version='0.1.0', output=output_aab, client=client)

            self.assertTrue(recorded['init_exists'])
            self.assertEqual(recorded['env']['ANDROID_UPLOAD_KEYSTORE_PATH'], str(keystore.resolve()))
            self.assertEqual(recorded['env']['ANDROID_UPLOAD_KEYSTORE_PASSWORD'], 'secret-pass')
            self.assertEqual(recorded['env']['ANDROID_UPLOAD_KEY_ALIAS'], 'upload')
            self.assertEqual(recorded['env']['STUDIO_PLAY_VERSION_CODE'], '2')
            self.assertEqual(recorded['env']['STUDIO_PLAY_VERSION_NAME'], '0.1.0')
            self.assertEqual(recorded['env']['EXAMPLE_API_URL'], 'https://api.example.com')
            self.assertTrue(output_aab.is_file())
            self.assertEqual(result['version_code'], 2)
            self.assertTrue(result['signed'])
            self.assertTrue(result['proguard_map'])
            self.assertEqual(result['native_libs'], ['base/lib/arm64-v8a/libexample.so'])
            self.assertTrue(result['native_debug_symbols'])

            for invalid in ('1.0', '0.1.0-beta.1', 'v0.1.0'):
                with self.subTest(version=invalid), self.assertRaisesRegex(ValueError, 'SemVer'):
                    play.bundle_command(invalid, 1, None)
                with self.subTest(version=invalid), \
                        mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(state_home)}, clear=True), \
                        self.assertRaisesRegex(ValueError, 'SemVer'):
                    play.build_local_bundle(config, version=invalid, client=Client())

    def test_beta_uploads_the_candidate_bundle_to_the_internal_track(self):
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / 'app-release.aab'
            bundle.write_bytes(b'aab')
            play.upload(COMPONENT, bundle, 1201, client=client)
        # Nobody gets the upload until it is released on its own.
        self.assertFalse(any('/tracks/' in path for _, path, _, _ in client.calls))
        result = play.release_internal(COMPONENT, 1201, client=client)
        self.assertEqual(result['state'], 'completed')
        methods = [(method, path.split('/applications/app.logdate')[-1]) for method, path, _, _ in client.calls]
        self.assertEqual(methods[0], ('POST', '/edits'))
        self.assertTrue(any('/bundles' in path for _, path in methods))
        track = next(data for method, path, data, _ in client.calls if path.endswith('/tracks/internal'))
        self.assertEqual(track['releases'][0]['versionCodes'], ['1201'])
        self.assertEqual(methods[-1], ('POST', '/edits/edit-1:commit'))

    def test_production_moves_the_reviewed_version_code_without_uploading(self):
        client = Client()
        result = play.promote(COMPONENT, 1201, client=client)
        self.assertEqual(result['state'], 'completed')
        self.assertFalse(any(upload for _, _, _, upload in client.calls))
        track = next(data for method, path, data, _ in client.calls if path.endswith('/tracks/production'))
        self.assertEqual(track['releases'][0], {'versionCodes': ['1201'], 'status': 'completed'})

    def test_alpha_and_beta_promotions_target_testing_tracks_with_notes_and_rollouts(self):
        client = Client()
        alpha = play.promote(COMPONENT, 1201, target_track='alpha', release_name='alpha 1.4.0', release_notes='Alpha test', client=client)
        self.assertEqual(alpha, {'state': 'completed', 'track': 'alpha', 'version_code': 1201, 'status': 'completed'})
        payload = next(data for method, path, data, _ in client.calls if path.endswith('/tracks/alpha'))
        self.assertEqual(payload['releases'][0]['name'], 'alpha 1.4.0')
        self.assertEqual(payload['releases'][0]['releaseNotes'], [{'language': 'en-US', 'text': 'Alpha test'}])

        client = Client()
        beta = play.promote(COMPONENT, 1201, target_track='beta', user_fraction=0.25, status='inProgress', client=client)
        self.assertEqual(beta, {'state': 'pending', 'track': 'beta', 'version_code': 1201, 'status': 'inProgress', 'user_fraction': 0.25})
        payload = next(data for method, path, data, _ in client.calls if path.endswith('/tracks/beta'))
        self.assertEqual(payload['releases'][0]['userFraction'], 0.25)

    def test_tracks_inspection_reads_tracks_and_always_deletes_ephemeral_edit(self):
        class TracksClient(Client):
            def request(self, method, path, data=None, upload=None):
                result = super().request(method, path, data, upload)
                if path.endswith('/tracks') and method == 'GET':
                    return {'tracks': [{'track': 'internal', 'releases': [{'name': 'internal 1.0', 'status': 'completed', 'versionCodes': ['1201']}]}]}
                return result

        client = TracksClient()
        summary = play.tracks(COMPONENT, client=client)
        self.assertEqual(summary['application_id'], 'app.logdate')
        self.assertEqual(summary['tracks'][0]['releases'][0]['version_codes'], [1201])
        self.assertEqual(client.calls[-1][0], 'DELETE')
        self.assertTrue(client.calls[-1][1].endswith('/edits/edit-1'))

        class FailingTracksClient(Client):
            def request(self, method, path, data=None, upload=None):
                result = super().request(method, path, data, upload)
                if path.endswith('/tracks') and method == 'GET':
                    raise RuntimeError('api error')
                return result

        failing = FailingTracksClient()
        with self.assertRaises(RuntimeError):
            play.tracks(COMPONENT, client=failing)
        self.assertEqual(failing.calls[-1][0], 'DELETE')

    def test_inspect_bundle_metadata_reports_mapping_and_native_debug_symbols(self):
        with tempfile.TemporaryDirectory() as directory:
            minimal = Path(directory) / 'minimal.aab'
            with zipfile.ZipFile(minimal, 'w') as archive:
                archive.writestr('base/manifest/AndroidManifest.xml', _fake_manifest(1, '0.1.0'))
            self.assertEqual(
                play.inspect_bundle_metadata(minimal),
                {'proguard_map': False, 'native_libs': [], 'native_debug_symbols': False},
            )

            complete = Path(directory) / 'complete.aab'
            with zipfile.ZipFile(complete, 'w') as archive:
                archive.writestr('base/manifest/AndroidManifest.xml', _fake_manifest(1, '0.1.0'))
                archive.writestr('BUNDLE-METADATA/com.android.tools.build.obfuscation/proguard.map', b'map')
                archive.writestr('base/lib/armeabi-v7a/liba.so', b'elf')
                archive.writestr('base/lib/arm64-v8a/liba.so', b'elf')
                archive.writestr('BUNDLE-METADATA/com.android.tools.build.debugsymbols/arm64-v8a/liba.so.sym', b'sym')
            self.assertEqual(
                play.inspect_bundle_metadata(complete),
                {
                    'proguard_map': True,
                    'native_libs': ['base/lib/arm64-v8a/liba.so', 'base/lib/armeabi-v7a/liba.so'],
                    'native_debug_symbols': True,
                },
            )


WEAR = {**COMPONENT, 'id': 'wear', 'form_factor': 'wear'}


class FormFactorTests(unittest.TestCase):
    def test_each_form_factor_has_its_own_track(self):
        self.assertEqual(play.track('internal', COMPONENT), 'internal')
        self.assertEqual(play.track('production', WEAR), 'wear:production')


class VersionCodeTests(unittest.TestCase):
    def published(self, bundles=(), apks=(), tracks=()):
        client = Client()
        client.published = {
            'bundles': {'bundles': [{'versionCode': code} for code in bundles]},
            'apks': {'apks': [{'versionCode': code} for code in apks]},
            'tracks': {'tracks': [{'track': 'internal', 'releases': [{'versionCodes': [str(code) for code in tracks]}]}]},
        }
        return client

    def test_the_next_upload_is_one_above_the_highest_code_play_holds(self):
        client = self.published(bundles=[57001, 58001], tracks=[58001])
        self.assertEqual(play.candidate_version_codes([COMPONENT], client=client), {'android': 58002})

    def test_codes_held_only_by_apks_or_tracks_still_count(self):
        self.assertEqual(play.candidate_version_codes([COMPONENT], client=self.published(bundles=[3], apks=[9]))['android'], 10)
        self.assertEqual(play.candidate_version_codes([COMPONENT], client=self.published(bundles=[3], tracks=[12]))['android'], 13)

    def test_an_app_play_has_no_uploads_for_starts_at_one(self):
        self.assertEqual(play.candidate_version_codes([COMPONENT], client=self.published())['android'], 1)

    def test_form_factors_of_one_app_take_consecutive_codes_phone_first(self):
        tv = {**COMPONENT, 'id': 'tv', 'form_factor': 'tv'}
        codes = play.candidate_version_codes([tv, WEAR, COMPONENT], client=self.published(bundles=[58001]))
        self.assertEqual(codes, {'android': 58002, 'wear': 58003, 'tv': 58004})

    def test_play_is_asked_once_per_app_and_the_edit_is_discarded(self):
        client = self.published(bundles=[5])
        play.candidate_version_codes([COMPONENT, WEAR], client=client)
        self.assertEqual(sum(1 for method, path, _, _ in client.calls if method == 'POST' and path.endswith('/edits')), 1)
        self.assertEqual(client.calls[-1][0], 'DELETE')
        self.assertFalse(any(path.endswith(':commit') for _, path, _, _ in client.calls))

    def test_a_rerun_after_an_upload_takes_the_next_code(self):
        first = play.candidate_version_codes([COMPONENT], client=self.published(bundles=[58001]))['android']
        rerun = play.candidate_version_codes([COMPONENT], client=self.published(bundles=[58001, first]))['android']
        self.assertEqual((first, rerun), (58002, 58003))

    def test_a_held_app_proves_its_build_with_code_one_without_asking_play(self):
        held = {**COMPONENT, 'hold': True}
        with mock.patch('studio.play.Client', side_effect=AssertionError('a held app must not ask Play')):
            self.assertEqual(play.candidate_version_codes([held]), {'android': 1})

    def test_a_held_app_that_people_install_directly_takes_the_build_number(self):
        held = {**COMPONENT, 'hold': True, 'sideload_variant': 'plainRelease'}
        with mock.patch.object(play, 'Client', side_effect=AssertionError('a held component never asks Play')):
            self.assertEqual(play.candidate_version_codes([held], build_number=19), {'android': 19})
            self.assertEqual(play.candidate_version_codes([held], build_number=20), {'android': 20})
            self.assertEqual(play.candidate_version_codes([{**COMPONENT, 'hold': True}], build_number=20), {'android': 1})

    def test_a_directly_installed_app_never_goes_below_its_build_number_on_play(self):
        direct = {**COMPONENT, 'sideload_variant': 'plainRelease'}
        # The first Play upload must update the copies people already installed directly.
        self.assertEqual(play.candidate_version_codes([direct], build_number=21, client=self.published())['android'], 21)
        self.assertEqual(play.candidate_version_codes([direct], build_number=21, client=self.published(bundles=[58001]))['android'], 58002)
        self.assertEqual(play.candidate_version_codes([COMPONENT], build_number=21, client=self.published(bundles=[3]))['android'], 4)

    def test_a_refused_play_read_stops_the_candidate(self):
        client = mock.MagicMock()
        client.request.side_effect = [{'id': 'e1'}, play.PlayError('GET', '/bundles', 403, 'forbidden'), {}]
        with self.assertRaises(play.PlayError):
            play.candidate_version_codes([COMPONENT], client=client)
        self.assertEqual(client.request.call_args_list[-1].args[0], 'DELETE')

    def test_codes_past_plays_limit_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'exhausted'):
            play.candidate_version_codes([COMPONENT], client=self.published(bundles=[play.MAX_VERSION_CODE]))

    def test_wear_bundles_ship_on_the_wear_tracks(self):
        client = Client()
        client.version_code = 1301
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / 'app-release.aab'
            bundle.write_bytes(b'aab')
            play.upload(WEAR, bundle, 1301, client=client)
            result = play.release_internal(WEAR, 1301, client=client)
        self.assertEqual(result['track'], 'wear:internal')
        track = next(data for method, path, data, _ in client.calls if path.endswith('/tracks/wear:internal'))
        self.assertEqual(track['releases'][0]['versionCodes'], ['1301'])
        client = Client()
        play.promote(WEAR, 1301, client=client)
        self.assertTrue(any(path.endswith('/tracks/wear:production') for _, path, _, _ in client.calls))

    def test_a_project_inside_a_larger_build_uses_the_build_root_wrapper(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'), wrapper='../../gradlew', init_script=Path('/tmp/signing.init.gradle'))
        self.assertEqual(command[:2], ['../../gradlew', 'bundleRelease'])
        self.assertEqual(maven.stage_command(Path('/tmp/m2'), wrapper='../gradlew')[0], '../gradlew')


class MavenTests(unittest.TestCase):
    def test_candidate_stages_publications_into_a_local_repository(self):
        command = maven.stage_command(Path('/tmp/m2'))
        self.assertEqual(command[:2], ['./gradlew', 'publishToMavenLocal'])
        self.assertIn('-Dmaven.repo.local=/tmp/m2', command)

    def test_promotion_uploads_staged_files_without_building(self):
        uploads = []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / 'app/logdate/protocol/1.0.0/protocol-1.0.0.jar'
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b'jar')
            (root / 'app/logdate/protocol/maven-metadata-local.xml').write_text('local')
            result = maven.publish(root, 'TheHypertextStudio/logdate-mobile', put=lambda url, data: uploads.append((url, data)))
        self.assertEqual(result['state'], 'completed')
        self.assertEqual(uploads, [('https://maven.pkg.github.com/TheHypertextStudio/logdate-mobile/app/logdate/protocol/1.0.0/protocol-1.0.0.jar', b'jar')])


if __name__ == '__main__':
    unittest.main()
