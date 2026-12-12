import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from studio import ci
from studio.candidate import CandidateError

PHONE = {'id': 'android', 'kind': 'gradle', 'path': '.', 'distribution': 'play', 'application_id': 'app.curfew'}
SIGNING = {'ANDROID_UPLOAD_KEYSTORE_PASSWORD': 'p', 'ANDROID_UPLOAD_KEY_ALIAS': 'a', 'ANDROID_UPLOAD_KEY_PASSWORD': 'k'}


class PlayCandidateTests(unittest.TestCase):
    def build(self, component, *, keystore):
        """Run the Play candidate step with Gradle replaced by a stub that writes the bundle AGP would."""
        with tempfile.TemporaryDirectory() as directory:
            root, temp = Path(directory) / 'product', Path(directory) / 'runner'
            output = Path(directory) / 'candidate'
            for path in (root, temp, output):
                path.mkdir()
            if keystore:
                (temp / 'studio-signing').mkdir()
                (temp / 'studio-signing' / 'upload.jks').write_bytes(b'jks')
            commands = []

            def gradle(command, cwd, check, env):
                commands.append(command)
                variant = command[1].removeprefix('bundle')
                variant = variant[:1].lower() + variant[1:]
                bundle = Path(cwd) / 'app' / 'build' / 'outputs' / 'bundle' / variant / f'app-{variant}.aab'
                bundle.parent.mkdir(parents=True)
                bundle.write_bytes(b'aab')

            environment = {'RUNNER_TEMP': str(temp), **(SIGNING if keystore else {})}
            with mock.patch.dict(os.environ, environment, clear=True), \
                    mock.patch.object(ci.subprocess, 'run', side_effect=gradle), \
                    mock.patch.object(ci.toolchains, 'environment', side_effect=lambda: dict(os.environ)):
                entries = ci._gradle_candidate(SimpleNamespace(root=root), component, output, output, '1.0.0', 7)
            return commands, entries

    def test_a_flavored_app_ships_only_the_variant_it_names(self):
        commands, entries = self.build({**PHONE, 'release_variant': 'gmsRelease'}, keystore=True)
        self.assertEqual(commands[0][1], 'bundleGmsRelease')
        self.assertEqual(entries[0]['path'], 'app-release.aab')
        self.assertTrue(entries[0]['signed'])

    def test_a_held_app_without_an_upload_key_still_builds_unsigned(self):
        commands, entries = self.build({**PHONE, 'hold': True}, keystore=False)
        self.assertFalse(any('signing' in item for item in commands[0]))
        self.assertFalse(entries[0]['signed'])

    def test_a_delivered_app_without_an_upload_key_fails(self):
        with self.assertRaisesRegex(CandidateError, 'upload keystore'):
            self.build(PHONE, keystore=False)


if __name__ == '__main__':
    unittest.main()
