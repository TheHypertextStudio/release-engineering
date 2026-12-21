import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import direct
from studio.ci import promotion_order
from studio.config import Config

CASK = '''cask "curfew" do
  version "0.0.25"
  sha256 "f274e6a8b87d7dd45cdb840896aea9b4872aadc52c2d989eda93bd02f2cb59d1"

  url "https://github.com/TheHypertextStudio/curfew/releases/download/v#{version}/Curfew-v#{version}.dmg"
  name "Curfew"
end
'''


def product(root, *, host='website'):
    sparkle = {'feed_url': 'https://thecurfew.app/appcast.xml', 'public_key': 'key'}
    if host:
        sparkle['host'] = host
    return Config(root, {
        'product': 'curfew', 'repository': 'TheHypertextStudio/curfew',
        'components': [{'id': 'app', 'kind': 'macos', 'distribution': 'direct', 'macos': {'app_name': 'Curfew'}},
                       {'id': 'license', 'kind': 'cloudflare-worker', 'distribution': 'workers'},
                       {'id': 'website', 'kind': 'static-site', 'distribution': 'workers'}],
        'release': {'macos': {'sparkle': sparkle}}})


class Candidate:
    def __init__(self, root, version='0.0.27', build=48890001):
        self.path = root / 'candidate.json'
        files = {'app/direct/Curfew-0.0.27-48890001.dmg': b'dmg', 'app/direct/Curfew-0.0.27-48890001.zip': b'zip',
                 'app/direct/appcast.xml': b'<rss/>', 'release-notes.md': b'## Fixes\n\n- Fixed the gate.\n'}
        artifacts = []
        for relative, data in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_bytes(data)
            artifacts.append({'component': 'app' if relative.startswith('app/') else '_policy',
                              'channel': 'direct' if relative.startswith('app/') else 'release-notes',
                              'path': relative, 'sha256': hashlib.sha256(data).hexdigest()})
        self.data = {'id': '9-1', 'version': version, 'build_number': build, 'source_sha': 'a' * 40,
                     'repository': 'TheHypertextStudio/curfew', 'artifacts': artifacts}


class DirectPublicationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.config = product(self.root)
        self.candidate = Candidate(self.root)

    def test_downloads_default_to_the_versioned_github_release(self):
        self.assertEqual(direct.download_url(self.config, '0.0.27'),
                         'https://github.com/TheHypertextStudio/curfew/releases/download/v0.0.27/')

    def test_release_notes_follow_one_path_convention(self):
        (self.root / 'release-notes').mkdir()
        self.assertIsNone(direct.release_notes(self.root, '0.0.27'))
        (self.root / 'release-notes/0.0.27.md').write_text('## Fixes\n')
        self.assertEqual(direct.release_notes(self.root, '0.0.27'), self.root / 'release-notes/0.0.27.md')

    def test_github_release_carries_notes_and_the_cask_named_dmg(self):
        calls = []
        with patch('studio.direct.api', side_effect=[None]), patch('studio.direct.verify_url') as verify:
            result = direct.github_release(self.config, self.candidate, runner=lambda command, **kw: calls.append(command))
        create = calls[0]
        self.assertEqual(create[:4], ['gh', 'release', 'create', 'v0.0.27'])
        self.assertIn('--latest', create)
        self.assertEqual(Path(create[create.index('--notes-file') + 1]).read_text(), '## Fixes\n\n- Fixed the gate.\n')
        self.assertEqual({Path(path).name for path in create if path.endswith(('.dmg', '.zip'))},
                         {'Curfew-v0.0.27.dmg', 'Curfew-0.0.27-48890001.zip'})
        self.assertEqual(result['dmg'], 'https://github.com/TheHypertextStudio/curfew/releases/download/v0.0.27/Curfew-v0.0.27.dmg')
        verify.assert_any_call(result['dmg'], hashlib.sha256(b'dmg').hexdigest())

    def test_an_existing_release_must_hold_the_same_bytes(self):
        existing = {'assets': [{'name': 'Curfew-v0.0.27.dmg', 'digest': 'sha256:' + 'f' * 64}]}
        with patch('studio.direct.api', return_value=existing), self.assertRaisesRegex(ValueError, 'different bytes'):
            direct.github_release(self.config, self.candidate, runner=lambda *a, **k: None)

    def test_promotion_requires_release_notes(self):
        self.candidate.data['artifacts'] = [entry for entry in self.candidate.data['artifacts'] if entry['channel'] != 'release-notes']
        with self.assertRaisesRegex(ValueError, 'release-notes/0.0.27.md'):
            direct.github_release(self.config, self.candidate, runner=lambda *a, **k: self.fail('must not publish'))

    def test_cask_moves_to_the_released_dmg_only(self):
        digest = 'b' * 64
        updated = direct.cask_update(CASK, '0.0.27', digest, 'https://github.com/TheHypertextStudio/curfew/releases/download/v0.0.27/Curfew-v0.0.27.dmg')
        self.assertIn('version "0.0.27"', updated)
        self.assertIn(f'sha256 "{digest}"', updated)
        with self.assertRaisesRegex(ValueError, 'url'):
            direct.cask_update(CASK, '0.0.27', digest, 'https://example.com/Curfew.dmg')

    def test_tap_update_uses_only_the_tap_credential(self):
        content = base64.b64encode(CASK.encode()).decode()
        calls = []

        def gh(command, *, payload=None, token=None):
            calls.append((command, payload, token))
            return {'content': content, 'sha': 'blob'} if payload is None else {}

        with patch.dict('os.environ', {'HOMEBREW_TAP_TOKEN': 'tap-token'}):
            result = direct.update_tap(self.config, '0.0.27', 'c' * 64, 'https://github.com/TheHypertextStudio/curfew/releases/download/v0.0.27/Curfew-v0.0.27.dmg', gh=gh)
        self.assertEqual(calls[0][0], 'repos/TheHypertextStudio/homebrew-tap/contents/Casks/curfew.rb')
        written = base64.b64decode(calls[1][1]['content']).decode()
        self.assertIn('version "0.0.27"', written)
        self.assertEqual(calls[1][1]['sha'], 'blob')
        self.assertTrue(all(token == 'tap-token' for _, _, token in calls))
        self.assertEqual(result['state'], 'completed')
        with patch.dict('os.environ', {}, clear=True), self.assertRaisesRegex(ValueError, 'HOMEBREW_TAP_APP_ID'):
            direct.update_tap(self.config, '0.0.27', 'c' * 64, 'url', gh=gh)

    def test_the_update_host_receives_the_feed_at_its_url_path(self):
        files = direct.host_files(self.config, self.candidate, 'website')
        self.assertEqual(list(files), ['appcast.xml'])
        self.assertEqual(files['appcast.xml'].read_bytes(), b'<rss/>')
        self.assertEqual(direct.host_files(self.config, self.candidate, 'license'), {})

    def test_the_update_host_deploys_after_the_release_exists(self):
        ordered = promotion_order(self.config.components, host='license')
        self.assertEqual([component['id'] for component in ordered], ['app', 'website', 'license'])


if __name__ == '__main__':
    unittest.main()
