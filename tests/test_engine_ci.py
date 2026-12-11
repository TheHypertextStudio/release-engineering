"""The engine's own verification spends hosted macOS time only on native changes."""
from pathlib import Path
import re
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class EngineVerificationTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.load((ROOT / '.github/workflows/ci.yml').read_text(), Loader=yaml.BaseLoader)
        self.jobs = self.workflow['jobs']

    def test_python_verification_runs_on_linux(self):
        verify = self.jobs['verify']
        self.assertEqual(verify['runs-on'], 'ubuntu-latest')
        commands = ' '.join(step.get('run', '') for step in verify['steps'])
        self.assertIn('unittest discover', commands)
        self.assertIn('build-release.py', commands)

    def test_native_verification_runs_on_macos_only_for_native_changes(self):
        native = self.jobs['native']
        # The engine's own Swift checks run on the same pinned image and Xcode as products.
        self.assertEqual(native['runs-on'], '${{ needs.scope.outputs.xcode_runner }}')
        self.assertIn('xcode_runner', self.jobs['scope']['outputs'])
        self.assertIn('DEVELOPER_DIR', ' '.join(step.get('run', '') for step in native['steps']))
        self.assertIn("needs.scope.outputs.native == 'true'", native['if'])
        commands = ' '.join(step.get('run', '') for step in native['steps'])
        self.assertIn('swift test', commands)
        self.assertIn('test_native_sparkle', commands)
        pattern = re.search(r"NATIVE: '([^']+)'", (ROOT / '.github/workflows/ci.yml').read_text()).group(1)
        for path in ('Package.swift', 'Package.resolved', 'Sources/DirectDistribution/DirectUpdater.swift',
                     'tests/DistributionTests/DistributionTests.swift', 'studio/macos.py', 'studio/tools.py',
                     'tests/test_native_sparkle.py', 'studio/toolchains.json'):
            self.assertRegex(path, pattern)
        for path in ('studio/ci.py', 'docs/standard.md', '.github/workflows/product.yml'):
            self.assertNotRegex(path, pattern)

    def test_every_job_has_a_timeout(self):
        for name, job in self.jobs.items():
            self.assertIn('timeout-minutes', job, name)


if __name__ == '__main__':
    unittest.main()
