import tempfile
import unittest
from pathlib import Path

from studio import maven, play

COMPONENT = {'id': 'android', 'kind': 'gradle', 'path': '.', 'distribution': 'play', 'application_id': 'app.logdate'}


class Client:
    def __init__(self):
        self.calls = []

    def request(self, method, path, data=None, upload=None):
        self.calls.append((method, path, data, upload))
        if path.endswith('/edits') and method == 'POST':
            return {'id': 'edit-1'}
        if '/bundles' in path:
            return {'versionCode': getattr(self, 'version_code', 1201)}
        return {}


class PlayTests(unittest.TestCase):
    def test_candidate_bundle_is_signed_and_versioned_by_the_engine(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'))
        self.assertEqual(command[:2], ['./gradlew', 'bundleRelease'])
        self.assertIn('-Pandroid.injected.version.code=1201', command)
        self.assertIn('-Pandroid.injected.version.name=1.4.0', command)
        self.assertIn('-Pandroid.injected.signing.store.file=/tmp/upload.jks', command)
        self.assertFalse(any('PASSWORD' in item and '=' in item and not item.endswith('_PASSWORD') for item in command))

    def test_a_flavored_app_bundles_the_variant_it_ships(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'), variant='gmsRelease')
        self.assertEqual(command[:2], ['./gradlew', 'bundleGmsRelease'])
        self.assertEqual(play.bundle_directory({'release_variant': 'gmsRelease'}), 'gmsRelease')
        self.assertEqual(play.bundle_directory({}), 'release')

    def test_an_unsigned_bundle_needs_no_upload_key(self):
        command = play.bundle_command('1.4.0', 1201, None)
        self.assertFalse(any('signing' in item for item in command))
        self.assertEqual(play.bundle_env({'PATH': '/bin'}, signed=False), {'PATH': '/bin'})
        with self.assertRaisesRegex(ValueError, 'Play signing requires'):
            play.bundle_env({'PATH': '/bin'})

    def test_beta_uploads_the_candidate_bundle_to_the_internal_track(self):
        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / 'app-release.aab'
            bundle.write_bytes(b'aab')
            result = play.upload(COMPONENT, bundle, 1201, client=client)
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


WEAR = {**COMPONENT, 'id': 'wear', 'form_factor': 'wear'}


class FormFactorTests(unittest.TestCase):
    def test_each_form_factor_has_its_own_version_code_and_track(self):
        self.assertEqual(play.version_code(41_001_003, COMPONENT), 41_001_003)
        self.assertEqual(play.version_code(41_001_003, WEAR), 41_001_103)
        self.assertEqual(play.version_code(41_001_003, {**COMPONENT, 'form_factor': 'tv'}), 41_001_203)
        self.assertEqual(play.track('internal', COMPONENT), 'internal')
        self.assertEqual(play.track('production', WEAR), 'wear:production')

    def test_form_factor_codes_never_collide_with_another_candidate(self):
        codes = {}
        for run in range(1, 30):
            for attempt in range(1, 100):
                for component in (COMPONENT, WEAR, {**COMPONENT, 'form_factor': 'tv'}, {**COMPONENT, 'form_factor': 'automotive'}):
                    code = play.version_code(run * 1000 + attempt, component)
                    self.assertNotIn(code, codes)
                    codes[code] = (run, attempt)

    def test_wear_bundles_ship_on_the_wear_tracks(self):
        client = Client()
        client.version_code = 1301
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / 'app-release.aab'
            bundle.write_bytes(b'aab')
            result = play.upload(WEAR, bundle, 1301, client=client)
        self.assertEqual(result['track'], 'wear:internal')
        track = next(data for method, path, data, _ in client.calls if path.endswith('/tracks/wear:internal'))
        self.assertEqual(track['releases'][0]['versionCodes'], ['1301'])
        client = Client()
        play.promote(WEAR, 1301, client=client)
        self.assertTrue(any(path.endswith('/tracks/wear:production') for _, path, _, _ in client.calls))

    def test_a_project_inside_a_larger_build_uses_the_build_root_wrapper(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'), wrapper='../../gradlew')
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
