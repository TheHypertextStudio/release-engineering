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

    def test_wear_beta_promotion_targets_prefixed_track(self):
        from studio import play
        client = mock.MagicMock()
        client.request.side_effect = [{'id': 'e1'}, {}, {}]
        wear = {**PHONE, 'id': 'wear', 'form_factor': 'wear'}
        result = play.promote(wear, 107, target_track='beta', client=client)
        self.assertEqual(result['track'], 'wear:beta')
        put_path = client.request.call_args_list[1].args[1]
        self.assertTrue(put_path.endswith('/tracks/wear:beta'))

    def test_alpha_promotion_in_ci_skips_production_tag_creation(self):
        import hashlib
        import json
        from studio.candidate import write_candidate
        from studio.config import Config
        from studio import toolchains
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'studio.yaml').write_text('schema: 1\nproduct: app\nrepository: Studio/app\nowner_repository: Studio/app\ncomponents:\n  - id: android\n    kind: gradle\n    path: .\n    distribution: play\n    application_id: app.curfew\nrelease: {}\n')
            aab = root / 'app-release.aab'
            aab.write_bytes(b'aab')
            cand_dir = root / 'candidate'
            cand_dir.mkdir()
            (cand_dir / 'app-release.aab').write_bytes(b'aab')
            candidate = write_candidate(cand_dir / 'candidate.json', dict(
                schema=1, id='12-1', product='app', repository='Studio/app', source_sha='a' * 40,
                tooling_revision='b' * 40, workflow_run_id=12, workflow_run_attempt=1, version='1.0.0',
                build_number=12, toolchains=toolchains.load(), checks={'android': 'passed'},
                prerequisites={'tooling-revision': 'passed'}, compatibility={},
                artifacts=[dict(component='android', channel='play', path='app-release.aab',
                                sha256=hashlib.sha256(b'aab').hexdigest(), size=3, version_code=12, signed=True)],
            ))
            review = {'schema': 1, 'manifest_sha256': candidate.digest, 'reviewer': 'willie', 'checks': []}
            config = Config(root, {'schema': 1, 'product': 'app', 'repository': 'Studio/app',
                                   'owner_repository': 'Studio/app', 'components': [PHONE], 'release': {}})
            journal_path = root / 'journal.json'
            with mock.patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_ACTOR': 'willie', 'STUDIO_ENGINE_ROOT': str(root)}), \
                    mock.patch('studio.ci._engine_revision'), \
                    mock.patch('studio.ci.verify_hosted'), \
                    mock.patch('studio.ci._open_journal', side_effect=lambda c, cand, r, jp: ci.PromotionJournal(jp, cand.digest)), \
                    mock.patch('studio.ci._authorization_check'), \
                    mock.patch('studio.ci._publish_record') as publish_record, \
                    mock.patch('studio.play.promote', return_value={'state': 'completed', 'track': 'alpha', 'version_code': 12}) as play_promote:
                result = ci.promote(config, candidate, review, journal_path, play_track='alpha')
            self.assertEqual(result['track'], 'alpha')
            self.assertEqual(result['state'], 'completed')
            publish_record.assert_not_called()
            self.assertEqual(play_promote.call_args.kwargs['target_track'], 'alpha')


if __name__ == '__main__':
    unittest.main()
