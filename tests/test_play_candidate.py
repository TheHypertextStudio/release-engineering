import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import zipfile

from studio import baseline_profiles, ci, play, play_text
from studio.candidate import CandidateError

PHONE = {'id': 'android', 'kind': 'gradle', 'path': '.', 'distribution': 'play', 'application_id': 'app.curfew'}
SIGNING = {'ANDROID_UPLOAD_KEYSTORE_PASSWORD': 'p', 'ANDROID_UPLOAD_KEY_ALIAS': 'a', 'ANDROID_UPLOAD_KEY_PASSWORD': 'k'}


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


class PlayCandidateTests(unittest.TestCase):
    def build(self, component, *, keystore, emit_signed=True, apk_signed=True, manifest_code=7, manifest_name='1.0.0',
              ordered=True):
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
                commands.append((command, dict(env)))
                variant = command[1].removeprefix('bundle')
                variant = variant[:1].lower() + variant[1:]
                bundle = Path(cwd) / 'app' / 'build' / 'outputs' / 'bundle' / variant / f'app-{variant}.aab'
                bundle.parent.mkdir(parents=True)
                with zipfile.ZipFile(bundle, 'w') as archive:
                    archive.writestr('base/manifest/AndroidManifest.xml', _fake_manifest(manifest_code, manifest_name))
                    archive.writestr(baseline_profiles.COMPILED, b'pro')
                    archive.writestr(baseline_profiles.R8_REPORT, json.dumps({'dexFiles': [{'startup': ordered}]}))
                    if emit_signed:
                        archive.writestr('META-INF/MANIFEST.MF', b'Manifest-Version: 1.0\n')
                        archive.writestr('META-INF/UPLOAD.SF', b'Signature-Version: 1.0\n')
                        archive.writestr('META-INF/UPLOAD.RSA', b'pkcs7')
                for task in command[2:]:
                    if not task.startswith('assemble'):
                        continue
                    flavor, build_type = re.fullmatch(r'assemble([A-Z][a-z0-9]*)([A-Z][a-z0-9]*)', task).groups()
                    suffix = '' if emit_signed else '-unsigned'
                    apk = (Path(cwd) / 'app' / 'build' / 'outputs' / 'apk' / flavor.lower() / build_type.lower()
                           / f'app-{flavor.lower()}-{build_type.lower()}{suffix}.apk')
                    apk.parent.mkdir(parents=True)
                    with zipfile.ZipFile(apk, 'w') as archive:
                        archive.writestr('AndroidManifest.xml', b'binary')
                    if emit_signed and apk_signed:
                        with apk.open('ab') as handle:
                            handle.write(play.APK_SIGNING_BLOCK_MAGIC)

            environment = {'RUNNER_TEMP': str(temp), **(SIGNING if keystore else {})}
            with mock.patch.dict(os.environ, environment, clear=True), \
                    mock.patch.object(ci.subprocess, 'run', side_effect=gradle), \
                    mock.patch.object(ci.toolchains, 'environment', side_effect=lambda: dict(os.environ)), \
                    mock.patch('studio.play.shutil.which', return_value=None):
                entries = ci._gradle_candidate(SimpleNamespace(root=root), component, output, output, '1.0.0', 7)
            return commands, entries

    def test_a_flavored_app_ships_only_the_variant_it_names(self):
        commands, entries = self.build({**PHONE, 'release_variant': 'gmsRelease'}, keystore=True)
        command, env = commands[0]
        self.assertEqual(command[1], 'bundleGmsRelease')
        self.assertIn('--init-script', command)
        self.assertEqual(env['STUDIO_PLAY_VARIANT'], 'gmsRelease')
        self.assertEqual(env['STUDIO_PLAY_VERSION_CODE'], '7')
        self.assertEqual(env['STUDIO_PLAY_VERSION_NAME'], '1.0.0')
        self.assertEqual(entries[0]['path'], 'app-release.aab')
        self.assertTrue(entries[0]['signed'])

    def test_the_baseline_profile_has_to_reach_the_bundle(self):
        self.build(PHONE, keystore=True, ordered=True)
        with self.assertRaisesRegex(CandidateError, 'did not order the release bundle for startup'):
            self.build(PHONE, keystore=True, ordered=False)

    def test_a_sideload_variant_ships_a_signed_apk_from_the_same_build(self):
        commands, entries = self.build({**PHONE, 'release_variant': 'gmsRelease', 'sideload_variant': 'plainRelease'},
                                       keystore=True)
        self.assertEqual(len(commands), 1)
        self.assertEqual(commands[0][0][1:3], ['bundleGmsRelease', 'assemblePlainRelease'])
        apk = next(entry for entry in entries if entry['channel'] == 'sideload')
        self.assertEqual(apk['path'], 'android-1.0.0.apk')
        self.assertEqual(apk['version_code'], 7)
        self.assertTrue(apk['signed'])
        self.assertEqual([entry['channel'] for entry in entries], ['play', 'sideload'])

    def test_a_held_app_without_an_upload_key_records_an_unsigned_sideload_apk(self):
        _, entries = self.build({**PHONE, 'hold': True, 'sideload_variant': 'plainRelease'}, keystore=False, emit_signed=False)
        apk = next(entry for entry in entries if entry['channel'] == 'sideload')
        self.assertFalse(apk['signed'])

    def test_an_apk_without_a_signing_block_fails_when_the_keystore_is_present(self):
        with self.assertRaisesRegex(CandidateError, 'APK is unsigned'):
            self.build({**PHONE, 'sideload_variant': 'plainRelease'}, keystore=True, apk_signed=False)

    def test_a_held_app_without_an_upload_key_still_builds_unsigned(self):
        commands, entries = self.build({**PHONE, 'hold': True}, keystore=False, emit_signed=False)
        self.assertFalse(any('signing.store' in item for item in commands[0][0]))
        self.assertFalse(entries[0]['signed'])

    def test_a_delivered_app_without_an_upload_key_fails(self):
        with self.assertRaisesRegex(CandidateError, 'upload keystore'):
            self.build(PHONE, keystore=False)

    def test_an_unsigned_bundle_fails_verification_when_keystore_is_present(self):
        with self.assertRaisesRegex(CandidateError, 'unsigned'):
            self.build(PHONE, keystore=True, emit_signed=False)

    def test_a_bundle_with_stale_manifest_version_fails_verification(self):
        with self.assertRaisesRegex(CandidateError, 'versionCode'):
            self.build(PHONE, keystore=True, manifest_code=1)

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
                    mock.patch('studio.play_text.compare', side_effect=[play_text.Differences(['string/a [en]: old'], [], []),
                                                                      play_text.Differences([], [], [])]) as compared, \
                    mock.patch('studio.play.promote', return_value={'state': 'completed', 'track': 'alpha', 'version_code': 12}) as play_promote:
                with self.assertRaisesRegex(ci.CandidateError, 'changed the text'):
                    ci.promote(config, candidate, review, journal_path, play_track='alpha')
                play_promote.assert_not_called()
                result = ci.promote(config, candidate, review, journal_path, play_track='alpha')
            self.assertEqual(result['track'], 'alpha')
            self.assertEqual(result['state'], 'completed')
            publish_record.assert_not_called()
            self.assertEqual(compared.call_count, 2)
            self.assertEqual(play_promote.call_args.kwargs['target_track'], 'alpha')


if __name__ == '__main__':
    unittest.main()
