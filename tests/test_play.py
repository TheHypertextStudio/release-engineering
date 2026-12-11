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
            return {'versionCode': 1201}
        return {}


class PlayTests(unittest.TestCase):
    def test_candidate_bundle_is_signed_and_versioned_by_the_engine(self):
        command = play.bundle_command('1.4.0', 1201, Path('/tmp/upload.jks'))
        self.assertEqual(command[:2], ['./gradlew', 'bundleRelease'])
        self.assertIn('-Pandroid.injected.version.code=1201', command)
        self.assertIn('-Pandroid.injected.version.name=1.4.0', command)
        self.assertIn('-Pandroid.injected.signing.store.file=/tmp/upload.jks', command)
        self.assertFalse(any('PASSWORD' in item and '=' in item and not item.endswith('_PASSWORD') for item in command))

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
