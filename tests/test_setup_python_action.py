import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class SetupPythonActionTests(unittest.TestCase):
    def setUp(self):
        self.action = yaml.load((ROOT / 'actions/setup-python/action.yml').read_text(), Loader=yaml.BaseLoader)
        self.pins = json.loads((ROOT / 'studio/toolchains.json').read_text())

    def test_product_jobs_set_up_python_only_through_the_studio_action(self):
        workflow = (ROOT / '.github/workflows/product.yml').read_text()
        self.assertNotIn('uses: actions/setup-python@', workflow)
        self.assertGreater(workflow.count('uses: ./engine/actions/setup-python'), 0)

    def test_self_hosted_macos_uses_the_pinned_standalone_build_without_sudo(self):
        steps = self.action['runs']['steps']
        mac = next(step for step in steps if step['if'] == "runner.environment == 'self-hosted' && runner.os == 'macOS'")
        self.assertNotIn('sudo', mac['run'])
        self.assertIn('shasum -a 256 -c', mac['run'])
        standalone = self.pins['python_standalone']
        self.assertEqual(standalone['version'], self.pins['python'])
        asset = standalone['platforms']['darwin-arm64']['asset']
        self.assertTrue(asset.startswith(f"cpython-{self.pins['python']}+{standalone['release']}-aarch64-apple-darwin"))
        self.assertRegex(standalone['platforms']['darwin-arm64']['sha256'], r'^[0-9a-f]{64}$')

    def test_every_other_runner_keeps_the_pinned_setup_python(self):
        other = next(step for step in self.action['runs']['steps'] if step['if'].startswith("runner.environment != 'self-hosted'"))
        self.assertEqual(other['uses'], 'actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065')


if __name__ == '__main__':
    unittest.main()
