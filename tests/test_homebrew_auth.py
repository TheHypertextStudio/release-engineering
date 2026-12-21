import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio import homebrew_auth


def _generate_rsa_pair(directory):
    private = Path(directory) / 'private.pem'
    public = Path(directory) / 'public.pem'
    subprocess.run(
        ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', str(private)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ['openssl', 'pkey', '-in', str(private), '-pubout', '-out', str(public)],
        check=True,
        capture_output=True,
    )
    return private.read_text(), public


class HomebrewAuthTests(unittest.TestCase):
    def test_build_app_jwt_produces_verifiable_rs256_token(self):
        with tempfile.TemporaryDirectory() as directory:
            private_pem, public_path = _generate_rsa_pair(directory)
            token = homebrew_auth.build_app_jwt('123456', private_pem, now=1_700_000_000)
            header_b64, payload_b64, sig_b64 = token.split('.')

            def pad(segment):
                return segment + '=' * (-len(segment) % 4)

            header = json.loads(base64.urlsafe_b64decode(pad(header_b64)))
            payload = json.loads(base64.urlsafe_b64decode(pad(payload_b64)))
            self.assertEqual(header, {'alg': 'RS256', 'typ': 'JWT'})
            self.assertEqual(payload, {'iat': 1_699_999_940, 'exp': 1_700_000_540, 'iss': '123456'})

            sig_path = Path(directory) / 'sig.bin'
            sig_path.write_bytes(base64.urlsafe_b64decode(pad(sig_b64)))
            verify = subprocess.run(
                ['openssl', 'dgst', '-sha256', '-verify', str(public_path), '-signature', str(sig_path)],
                input=f'{header_b64}.{payload_b64}'.encode('ascii'),
                capture_output=True,
                check=False,
            )
            self.assertEqual(verify.returncode, 0, verify.stderr.decode())

    def test_build_app_jwt_rejects_bad_inputs(self):
        with self.assertRaisesRegex(ValueError, 'HOMEBREW_TAP_APP_ID'):
            homebrew_auth.build_app_jwt('abc', '-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----')
        with self.assertRaisesRegex(ValueError, 'HOMEBREW_TAP_APP_PRIVATE_KEY'):
            homebrew_auth.build_app_jwt('42', 'not a pem')

    def test_mint_tap_token_discovers_installation_and_scopes_to_tap(self):
        calls = []

        def fake_request(method, url, *, token=None, payload=None):
            calls.append((method, url, bool(token), payload))
            if method == 'GET':
                return {'id': 9876}
            return {'token': 'ghs_ephemeral_123'}

        with tempfile.TemporaryDirectory() as directory:
            private_pem, _ = _generate_rsa_pair(directory)
            token = homebrew_auth.mint_tap_token(
                '12345',
                private_pem,
                repository='TheHypertextStudio/homebrew-tap',
                request=fake_request,
                now=1_700_000_000,
            )
        self.assertEqual(token, 'ghs_ephemeral_123')
        self.assertEqual(calls[0], ('GET', 'https://api.github.com/repos/TheHypertextStudio/homebrew-tap/installation', True, None))
        self.assertEqual(
            calls[1],
            (
                'POST',
                'https://api.github.com/app/installations/9876/access_tokens',
                True,
                {'repositories': ['homebrew-tap'], 'permissions': {'contents': 'write'}},
            ),
        )

    def test_resolve_tap_token_precedence_and_errors(self):
        minted = []

        def fake_mint(app_id, key, *, repository):
            minted.append((app_id, key, repository))
            return 'ghs_from_app'

        with patch.dict(
            os.environ,
            {
                'HOMEBREW_TAP_APP_ID': '99',
                'HOMEBREW_TAP_APP_PRIVATE_KEY': 'pem-data',
                'HOMEBREW_TAP_TOKEN': 'legacy-pat',
            },
            clear=True,
        ):
            self.assertEqual(homebrew_auth.resolve_tap_token(mint=fake_mint), 'ghs_from_app')
        self.assertEqual(minted, [('99', 'pem-data', 'TheHypertextStudio/homebrew-tap')])

        with patch.dict(os.environ, {'HOMEBREW_TAP_TOKEN': 'legacy-pat'}, clear=True):
            self.assertEqual(homebrew_auth.resolve_tap_token(mint=fake_mint), 'legacy-pat')

        with patch.dict(os.environ, {'HOMEBREW_TAP_APP_ID': '99'}, clear=True), self.assertRaisesRegex(ValueError, 'HOMEBREW_TAP_APP_PRIVATE_KEY'):
            homebrew_auth.resolve_tap_token(mint=fake_mint)

        with patch.dict(os.environ, {'HOMEBREW_TAP_APP_PRIVATE_KEY': 'pem-data'}, clear=True), self.assertRaisesRegex(ValueError, 'HOMEBREW_TAP_APP_ID'):
            homebrew_auth.resolve_tap_token(mint=fake_mint)

        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, 'HOMEBREW_TAP_APP_ID'):
            homebrew_auth.resolve_tap_token(mint=fake_mint)

    def test_app_manifest_requests_only_contents_write(self):
        manifest = homebrew_auth.app_manifest('http://127.0.0.1:4321/callback')
        self.assertEqual(manifest['name'], 'hypertext-homebrew-tap')
        self.assertFalse(manifest['public'])
        self.assertEqual(manifest['default_permissions'], {'contents': 'write'})
        self.assertEqual(manifest['default_events'], [])
        self.assertEqual(manifest['redirect_url'], 'http://127.0.0.1:4321/callback')


if __name__ == '__main__':
    unittest.main()
