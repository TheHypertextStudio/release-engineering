"""UI flow recordings: iPhone and Mac UI plans keep one small video per flow inside the artifact budget."""
import json
from pathlib import Path
import tempfile
import unittest
import yaml

from studio import acceptance
from studio.config import load_config
from studio.lifecycle import run
from test_acceptance import BASE

ROOT = Path(__file__).resolve().parents[1]
PHONE = '''  - id: phone
    kind: ios
    path: .
    project: App.xcodeproj
    scheme: App
    ui_test_plan: AppUITests
    build_settings:
      staging:
        API_ORIGIN: https://staging.example.com
'''


class Encoder:
    """Stands in for avconvert, which only exists on a Mac."""

    def __init__(self, sizes):
        self.sizes, self.calls = sizes, []

    def __call__(self, command, cwd=None):
        self.calls.append(command)
        if command[0] == 'avconvert':
            source = Path(command[command.index('--source') + 1])
            Path(command[command.index('--output') + 1]).write_bytes(b'v' * self.sizes[source.name])
        return 0


def exported(directory, recordings):
    """The layout `xcresulttool export attachments` writes: files plus a manifest per test."""
    directory.mkdir(parents=True)
    manifest = []
    for test, name in recordings:
        (directory / name).write_bytes(b'raw recording')
        (directory / f'{name}.png').write_bytes(b'p' * 100)
        manifest.append({'testIdentifier': test, 'attachments': [
            {'exportedFileName': f'{name}.png'}, {'exportedFileName': name}]})
    (directory / 'manifest.json').write_text(json.dumps(manifest))


class FlowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def test_iphone_ui_plans_run_on_the_pinned_simulator_with_staging_settings(self):
        (self.root / 'studio.yaml').write_text(BASE.format(components=PHONE))
        calls = []
        run(load_config(self.root / 'studio.yaml'), 'acceptance', component='phone', runner=lambda argv, cwd: calls.append(argv) or 0)
        test = calls[0]
        self.assertEqual(test[test.index('-testPlan') + 1], 'AppUITests')
        self.assertTrue(test[test.index('-destination') + 1].startswith('platform=iOS Simulator,name='))
        self.assertIn('API_ORIGIN=https://staging.example.com', test)
        self.assertEqual(calls[1][:4], ['xcrun', 'xcresulttool', 'export', 'attachments'])

    def test_each_recorded_flow_becomes_one_small_video(self):
        shots = self.root / 'build/screenshots'
        exported(shots, [('AppUITests/testOnboarding()', 'a.mp4'), ('AppUITests/testCompose()', 'b.mov')])
        encoder = Encoder({'a.mp4': 300, 'b.mov': 300})
        videos = acceptance.encode_flows(shots, encoder)
        self.assertEqual(videos, ['flows/01-AppUITests-testOnboarding.mp4', 'flows/02-AppUITests-testCompose.mp4'])
        self.assertTrue(all(command[command.index('--preset') + 1] == acceptance.FLOW_PRESET
                            for command in encoder.calls))
        self.assertFalse((shots / 'a.mp4').exists() or (shots / 'b.mov').exists())

    def test_flow_videos_share_the_artifact_budget_with_screenshots(self):
        shots = self.root / 'build/screenshots'
        exported(shots, [('AppUITests/testOnboarding()', 'a.mp4'), ('AppUITests/testCompose()', 'b.mp4')])
        acceptance.encode_flows(shots, Encoder({'a.mp4': 600, 'b.mp4': 600}))
        kept = acceptance.trim_screenshots(shots, budget=800)
        # Flows come first, in test order, because a video shows what a screenshot cannot.
        self.assertEqual(kept, ['flows/01-AppUITests-testOnboarding.mp4', 'a.mp4.png', 'b.mp4.png'])
        self.assertLessEqual(sum((shots / name).stat().st_size for name in kept), 800)
        self.assertFalse((shots / 'flows/02-AppUITests-testCompose.mp4').exists())

    def test_the_lane_keeps_flow_videos_with_the_screenshots(self):
        lane = yaml.load((ROOT / '.github/workflows/product.yml').read_text(), Loader=yaml.BaseLoader)['jobs']['lane']
        upload = next(step for step in lane['steps'] if step.get('name') == 'Keep UI test screenshots and flow videos')
        self.assertEqual(upload['with']['path'], 'product/build/screenshots')
        self.assertLessEqual(int(upload['with']['retention-days']), 2)


if __name__ == '__main__':
    unittest.main()
