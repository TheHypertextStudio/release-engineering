import base64
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio.config import Config
from studio.credentials import prepare


class CredentialEnvironmentTests(unittest.TestCase):
    def test_repository_fallback_is_exported_for_later_steps_without_plaintext_logs(self):
        config = Config(Path('.'), {'components': [], 'release': {}})
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'env'
            log = io.StringIO()
            with patch.dict(os.environ, {'GITHUB_ENV': str(output), 'CLOUDFLARE_API_TOKEN': 'fallback%token\nsecond'}, clear=True), redirect_stdout(log):
                prepare(config, signing=False)
            self.assertIn('CLOUDFLARE_API_TOKEN<<STUDIO_', output.read_text())
            self.assertIn('fallback%token\nsecond', output.read_text())
            self.assertEqual(log.getvalue(), '::add-mask::fallback%25token%0Asecond\n')

    def test_play_upload_keystore_is_written_only_for_signing_jobs(self):
        config = Config(Path('.'), {'components': [{'id': 'app', 'kind': 'gradle', 'distribution': 'play'}], 'release': {}})
        secrets = {'ANDROID_UPLOAD_KEYSTORE_BASE64': base64.b64encode(b'keystore').decode(), 'ANDROID_UPLOAD_KEYSTORE_PASSWORD': 'store',
                   'ANDROID_UPLOAD_KEY_ALIAS': 'upload', 'ANDROID_UPLOAD_KEY_PASSWORD': 'key'}
        for signing in (False, True):
            with self.subTest(signing=signing), tempfile.TemporaryDirectory() as temporary:
                with patch.dict(os.environ, {**secrets, 'RUNNER_TEMP': temporary}, clear=True), redirect_stdout(io.StringIO()):
                    prepare(config, signing=signing)
                keystore = Path(temporary) / 'studio-signing/upload.jks'
                self.assertEqual(keystore.is_file(), signing)
                if signing:
                    self.assertEqual(keystore.read_bytes(), b'keystore')
                    self.assertEqual(keystore.stat().st_mode & 0o777, 0o600)

    def test_firebase_config_is_written_where_each_gradle_component_declares_it(self):
        services = {'project_info': {'project_id': 'logdate'}, 'client': [
            {'client_info': {'android_client_info': {'package_name': 'app.logdate'}}},
            {'client_info': {'android_client_info': {'package_name': 'app.logdate.wear'}}}]}
        encoded = base64.b64encode(json.dumps(services).encode()).decode()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = Config(root, {'release': {}, 'components': [
                {'id': 'android', 'kind': 'gradle', 'path': 'app', 'application_id': 'app.logdate', 'google_services': 'src/release/google-services.json'},
                {'id': 'wear', 'kind': 'gradle', 'path': 'wear', 'application_id': 'app.logdate.wear', 'google_services': 'google-services.json'},
                {'id': 'server', 'kind': 'gradle', 'path': 'server'}]})
            with patch.dict(os.environ, {'GOOGLE_SERVICES_JSON_BASE64': encoded, 'RUNNER_TEMP': temporary}, clear=True), redirect_stdout(io.StringIO()):
                prepare(config, signing=False)
            self.assertEqual(json.loads((root / 'app/src/release/google-services.json').read_text()), services)
            self.assertEqual(json.loads((root / 'wear/google-services.json').read_text()), services)
            self.assertFalse((root / 'server/google-services.json').exists())

    def test_firebase_config_must_exist_and_cover_the_application_id(self):
        component = {'id': 'android', 'kind': 'gradle', 'path': '.', 'application_id': 'app.logdate', 'google_services': 'google-services.json'}
        other = base64.b64encode(json.dumps({'client': [{'client_info': {'android_client_info': {'package_name': 'app.other'}}}]}).encode()).decode()
        for environment in ({}, {'GOOGLE_SERVICES_JSON_BASE64': other}, {'GOOGLE_SERVICES_JSON_BASE64': 'not base64!'}):
            with self.subTest(environment=sorted(environment)), tempfile.TemporaryDirectory() as temporary:
                config = Config(Path(temporary), {'release': {}, 'components': [component]})
                with patch.dict(os.environ, environment, clear=True), redirect_stdout(io.StringIO()), self.assertRaises(ValueError) as raised:
                    prepare(config, signing=False)
                self.assertNotIn('app.other', str(raised.exception))
                self.assertFalse((Path(temporary) / 'google-services.json').exists())

    def test_product_binding_overrides_repository_fallback_and_exports_once(self):
        config = Config(Path('.'), {'components': [], 'release': {'credential_bindings': {
            'CLOUDFLARE_API_TOKEN': 'projects/product/secrets/worker-token/versions/latest'}}})
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'env'
            with patch.dict(os.environ, {'GITHUB_ENV': str(output), 'CLOUDFLARE_API_TOKEN': 'stale-repository'}, clear=True), \
                 patch('studio.credentials.execute', return_value='managed-product'), redirect_stdout(io.StringIO()):
                prepare(config, signing=False)
                self.assertEqual(os.environ['CLOUDFLARE_API_TOKEN'], 'managed-product')
            self.assertNotIn('stale-repository', output.read_text())
            self.assertEqual(output.read_text().count('CLOUDFLARE_API_TOKEN<<'), 1)

    def test_repository_certificate_is_prepared_and_visible_to_diagnostics_step(self):
        config = Config(Path('.'), {'components': [], 'release': {}})
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'env'
            env = {'GITHUB_ENV': str(output), 'RUNNER_TEMP': temporary,
                   'APPLE_CERTIFICATE': base64.b64encode(b'fake test certificate').decode(),
                   'APPLE_CERTIFICATE_PASSWORD': 'fake test password'}
            with patch.dict(os.environ, env, clear=True), patch('studio.credentials.execute', return_value=''), \
                 patch('studio.credentials.subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as security, \
                 redirect_stdout(io.StringIO()):
                prepare(config, signing=True)
            self.assertTrue(any(call.args[0][1] == 'import' for call in security.call_args_list))
            self.assertIn('APPLE_CERTIFICATE<<', output.read_text())
            self.assertIn('APPLE_CERTIFICATE_PASSWORD<<', output.read_text())

    def test_declared_binding_denial_does_not_export_stale_repository_fallback(self):
        config = Config(Path('.'), {'components': [], 'release': {'credential_bindings': {
            'CLOUDFLARE_API_TOKEN': 'projects/product/secrets/worker-token/versions/latest'}}})
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / 'env'
            with patch.dict(os.environ, {'GITHUB_ENV': str(output), 'CLOUDFLARE_API_TOKEN': 'stale-repository'}, clear=True), \
                 patch('studio.credentials.execute', side_effect=subprocess.CalledProcessError(1, ['gcloud'])), \
                 redirect_stdout(io.StringIO()):
                with self.assertRaises(subprocess.CalledProcessError):
                    prepare(config, signing=False)
            self.assertFalse(output.exists())


class WorkerSecretTests(unittest.TestCase):
    COMPONENT = {'id': 'coordinator', 'kind': 'cloudflare-worker', 'path': '.', 'distribution': 'workers',
                 'deploy': {'secret_names': {'staging': ['GOOGLE_CLIENT_ID'],
                                             'production': ['GOOGLE_CLIENT_ID', 'STRIPE_SECRET_KEY']}}}

    def prepare(self, environment, secrets, temporary):
        from studio.credentials import worker_secrets_path
        config = Config(Path('.'), {'components': [self.COMPONENT], 'release': {}})
        log = io.StringIO()
        with patch.dict(os.environ, {'RUNNER_TEMP': temporary, 'STUDIO_ENVIRONMENT_SECRETS': json.dumps(secrets)}, clear=True), \
                redirect_stdout(log):
            prepare(config, signing=False, environment=environment)
            leaked = 'STUDIO_ENVIRONMENT_SECRETS' in os.environ
        return worker_secrets_path('coordinator', temporary), log.getvalue(), leaked

    def test_each_environment_stages_only_its_declared_worker_secrets(self):
        secrets = {'GOOGLE_CLIENT_ID': 'google-id', 'STRIPE_SECRET_KEY': 'sk_live', 'APPLE_PRIVATE_KEY': 'apple',
                   'github_token': 'ghs'}
        with tempfile.TemporaryDirectory() as temporary:
            path, log, leaked = self.prepare('production', secrets, temporary)
            self.assertEqual(json.loads(path.read_text()), {'GOOGLE_CLIENT_ID': 'google-id', 'STRIPE_SECRET_KEY': 'sk_live'})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            # Later steps and child processes never see the whole secrets context.
            self.assertFalse(leaked)
            self.assertNotIn('google-id\n', log.replace('::add-mask::google-id\n', ''))
            self.assertIn('::add-mask::sk_live', log)
        with tempfile.TemporaryDirectory() as temporary:
            path, _, _ = self.prepare('staging', secrets, temporary)
            self.assertEqual(json.loads(path.read_text()), {'GOOGLE_CLIENT_ID': 'google-id'})

    def test_a_missing_worker_secret_fails_by_name_without_its_neighbours(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, 'STRIPE_SECRET_KEY') as raised:
                self.prepare('production', {'GOOGLE_CLIENT_ID': 'google-id', 'STRIPE_SECRET_KEY': ''}, temporary)
            self.assertNotIn('google-id', str(raised.exception))

    def test_jobs_without_an_environment_stage_no_worker_secrets(self):
        from studio.credentials import worker_secrets_path
        config = Config(Path('.'), {'components': [self.COMPONENT], 'release': {}})
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {'RUNNER_TEMP': temporary}, clear=True), redirect_stdout(io.StringIO()):
                prepare(config, signing=False)
            self.assertFalse(worker_secrets_path('coordinator', temporary).exists())
