import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.google import AccessTokenError, access_token
from studio.play import Client

SECRETS = (
    'ya29.c.c0ASRK0GaMadeUpTokenValue1234567890',
    'eyJhbGciOiJSUzI1NiJ9madeup.eyJzdWIiOiJyZXBvOm1hZGUifQmadeup.c2lnbmF0dXJlLW1hZGUtdXA',
    'releases@made-up-project.iam.gserviceaccount.com',
    '123456789012',
    'workloadIdentityPools/made-up-pool',
)


class GcloudTests(unittest.TestCase):
    """Runs a stand-in gcloud, so the real process handling is what is tested."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.gcloud = Path(directory.name) / 'gcloud'
        path = patch.dict(os.environ, {'PATH': directory.name + os.pathsep + os.environ['PATH']})
        path.start()
        self.addCleanup(path.stop)

    def install(self, script):
        self.gcloud.write_text('#!/bin/sh\n' + script)
        self.gcloud.chmod(self.gcloud.stat().st_mode | stat.S_IXUSR)

    def failure(self, script):
        self.install(script)
        with self.assertRaises(AccessTokenError) as raised:
            Client()
        return str(raised.exception)

    def test_returns_the_token_for_the_requested_scope(self):
        self.install('echo "$3"\n')
        self.assertEqual(access_token('androidpublisher'),
                         '--scopes=https://www.googleapis.com/auth/androidpublisher')

    def test_a_network_failure_names_the_host_and_the_reason(self):
        message = self.failure(
            'echo "ERROR: (gcloud.auth.print-access-token) HTTPSConnectionPool(host=\'sts.googleapis.com\', port=443): '
            'Max retries exceeded: Network is unreachable" >&2\nexit 1\n')
        self.assertIn('sts.googleapis.com', message)
        self.assertIn('Network is unreachable', message)
        self.assertIn('exit status 1', message)

    def test_a_refusal_keeps_the_reason_and_hides_credentials_and_accounts(self):
        lines = '\n'.join(f'invalid_grant: refused for [{secret}] "token":"{secret}"' for secret in SECRETS)
        message = self.failure(f"cat >&2 <<'END'\n{lines}\nEND\nexit 1\n")
        self.assertIn('invalid_grant', message)
        for secret in SECRETS:
            for part in secret.split('.'):
                if len(part) > 8 and part != 'googleapis':
                    self.assertNotIn(part, message)

    def test_never_reports_standard_output(self):
        message = self.failure('echo short-token\necho "ERROR: refused" >&2\nexit 1\n')
        self.assertNotIn('short-token', message)
        self.assertIn('refused', message)

    def test_says_so_when_gcloud_gives_no_reason(self):
        self.assertIn('gave no reason', self.failure('exit 2\n'))


if __name__ == '__main__':
    unittest.main()
