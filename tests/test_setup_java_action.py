import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class SetupJavaActionTests(unittest.TestCase):
    def setUp(self):
        self.action = yaml.load((ROOT / 'actions/setup-java/action.yml').read_text(), Loader=yaml.BaseLoader)
        self.pins = json.loads((ROOT / 'studio/toolchains.json').read_text())

    def test_no_workflow_calls_upstream_setup_java_or_adoptium_api(self):
        for name in ('product.yml', 'ci.yml', 'release.yml'):
            workflow = (ROOT / '.github/workflows' / name).read_text()
            with self.subTest(workflow=name):
                self.assertNotIn('uses: actions/setup-java@', workflow)
                self.assertNotIn('api.adoptium.net', workflow)
        product = (ROOT / '.github/workflows/product.yml').read_text()
        self.assertEqual(product.count('uses: ./engine/actions/setup-java'), 4)
        self.assertIn('uses: ./actions/setup-java', (ROOT / '.github/workflows/ci.yml').read_text())
        self.assertIn('uses: ./actions/setup-java', (ROOT / '.github/workflows/release.yml').read_text())

    def test_action_downloads_pinned_tarball_without_sudo_or_api(self):
        script = self.action['runs']['steps'][0]['run']
        self.assertNotIn('sudo', script)
        self.assertNotIn('api.adoptium.net', script)
        self.assertIn('sha256sum -c -', script)
        self.assertIn('shasum -a 256 -c -', script)
        self.assertIn('JAVA_HOME=', script)
        self.assertIn('GITHUB_PATH', script)
        self.assertIn('toolchains.json', self.action['runs']['steps'][0]['env']['TOOLCHAINS'])
        for platform in ('linux-x64', 'linux-arm64', 'darwin-x64', 'darwin-arm64'):
            with self.subTest(platform=platform):
                pin = self.pins['java']['platforms'][platform]
                self.assertTrue(pin['url'].startswith('https://github.com/adoptium/temurin21-binaries/releases/download/'))
                self.assertRegex(pin['sha256'], r'^[0-9a-f]{64}$')


if __name__ == '__main__':
    unittest.main()
