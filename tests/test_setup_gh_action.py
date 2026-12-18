import json
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class SetupGhActionTests(unittest.TestCase):
    def setUp(self):
        self.action = yaml.load((ROOT / 'actions/setup-gh/action.yml').read_text(), Loader=yaml.BaseLoader)
        self.pins = json.loads((ROOT / 'studio/toolchains.json').read_text())
        self.workflow = (ROOT / '.github/workflows/product.yml').read_text()

    def test_every_engine_job_gets_gh_right_after_python(self):
        # The engine shells out to gh in plan, candidate, promote, health and reconcile; pool guests
        # have no gh, so every job that installs the engine also installs gh.
        python_steps = len(re.findall(r'- uses: \./engine/actions/setup-python\n', self.workflow))
        gh_steps = len(re.findall(r'- uses: \./engine/actions/setup-gh\n', self.workflow))
        self.assertGreater(python_steps, 0)
        self.assertEqual(gh_steps, python_steps)

    def test_download_is_pinned_and_verified_without_sudo(self):
        script = self.action['runs']['steps'][0]['run']
        self.assertNotIn('sudo', script)
        self.assertIn('shasum -a 256 -c', script)
        self.assertIn('command -v gh', script)
        gh = self.pins['gh']
        self.assertRegex(gh['version'], r'^\d+\.\d+\.\d+$')
        for platform in ('linux-arm64', 'linux-amd64', 'darwin-arm64', 'darwin-amd64'):
            pin = gh['platforms'][platform]
            self.assertTrue(pin['asset'].startswith(f"gh_{gh['version']}_"), platform)
            self.assertRegex(pin['sha256'], r'^[0-9a-f]{64}$')


if __name__ == '__main__':
    unittest.main()
