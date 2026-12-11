import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import toolchains

ROOT = Path(__file__).resolve().parents[1]


class ToolchainPinTests(unittest.TestCase):
    def test_one_file_pins_every_standard_tool_exactly(self):
        pins = toolchains.load()
        self.assertEqual(pins['xcode'], '26.6')
        self.assertEqual(pins['swiftformat']['version'], '0.64.1')
        self.assertEqual(pins['node'], '24.20.0')
        self.assertEqual(pins['pnpm'], '12.11.2')
        self.assertEqual(pins['python'], '3.14.5')
        self.assertEqual(pins['java']['distribution'], 'temurin')
        self.assertTrue(pins['java']['version'].startswith('21.'))
        for name in ('swiftlint', 'turbo', 'wrangler', 'ktlint', 'gradle', 'kotlin', 'android_gradle_plugin', 'eslint', 'prettier'):
            value = pins[name]['version'] if isinstance(pins[name], dict) else pins[name]
            self.assertRegex(value, r'^\d+\.\d+\.\d+$', name)
        for name in ('swiftformat', 'swiftlint', 'ktlint'):
            self.assertRegex(pins[name]['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(pins[name]['url'].startswith('https://github.com/'))

    def test_downloaded_tool_must_match_its_pinned_digest(self):
        with patch('studio.toolchains._download', return_value=b'tampered'):
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                toolchains.fetch_verified('https://example.invalid/tool', '0' * 64)

    def test_github_outputs_flatten_versions_for_workflow_setup_actions(self):
        outputs = toolchains.github_outputs()
        self.assertEqual(outputs['node'], '24.20.0')
        self.assertEqual(outputs['python'], '3.14.5')
        self.assertEqual(outputs['java_distribution'], 'temurin')
        self.assertEqual(outputs['xcode'], '26.6')

    def test_doctor_rejects_any_version_other_than_the_pin(self):
        def fake(command):
            return {'node': 'v22.1.0', 'pnpm': '12.11.2'}.get(command[0], '')
        report = toolchains.version_report({'node', 'pnpm'}, probe=fake)
        self.assertFalse(report['version:node'])
        self.assertTrue(report['version:pnpm'])

    def test_no_other_file_in_this_repository_pins_a_standard_version(self):
        pins = toolchains.load()
        literals = {pins['node'], pins['pnpm'], pins['python'], pins['swiftformat']['version']}
        offenders = []
        for path in [*ROOT.glob('.github/workflows/*.yml'), *ROOT.glob('templates/*'), *ROOT.glob('studio/*.py')]:
            text = path.read_text()
            offenders += [f'{path.name}:{value}' for value in literals if re.search(r'(?<![\d.])' + re.escape(value) + r'(?![\d.])', text)]
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
