"""Tests for sharded Android managed-device acceptance, retry, daily scenarios, and screenshot recording."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from studio import android_acceptance, daily
from studio.config import ConfigError, load_config
from studio.lifecycle import native_command, run
from studio.plan import outputs, plan
from test_plan import PRODUCT

SHARDED = PRODUCT.replace(
    '      api_levels: [34, 36]\n',
    '      managed_devices: [flagshipPhoneApi37]\n      shards: 3\n',
)
SCENARIOS = PRODUCT.replace(
    '      api_levels: [34, 36]\n',
    '      api_levels: [34]\n'
    '      managed_devices: [phoneApi34]\n'
    '      daily_scenarios:\n'
    '        - id: d2d\n'
    '          device: phoneApi34\n'
    '          timeout_minutes: 75\n'
    '        - id: enrollment\n'
    '          api_level: 34\n'
    '          services: [postgres]\n'
    '          test_class: app.logdate.EnrollmentTest\n',
)


def _write_config(root, text):
    path = root / 'studio.yaml'
    path.write_text(text)
    return load_config(path)


class AndroidAcceptanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def test_shards_validate_and_expand_managed_device_matrix(self):
        config = _write_config(self.root, SHARDED)
        self.assertEqual(plan(config)['emulators'], [
            {'component': 'android', 'api_level': '', 'variant': 'debug', 'device': 'flagshipPhoneApi37', 'profile': '', 'shard': '1/3'},
            {'component': 'android', 'api_level': '', 'variant': 'debug', 'device': 'flagshipPhoneApi37', 'profile': '', 'shard': '2/3'},
            {'component': 'android', 'api_level': '', 'variant': 'debug', 'device': 'flagshipPhoneApi37', 'profile': '', 'shard': '3/3'},
        ])
        with self.assertRaisesRegex(ConfigError, 'requires managed_devices'):
            _write_config(self.root, PRODUCT.replace('      api_levels: [34, 36]\n', '      api_levels: [34]\n      shards: 2\n'))
        with self.assertRaisesRegex(ConfigError, 'shards must be 2 to 10'):
            _write_config(self.root, SHARDED.replace('shards: 3', 'shards: 1'))

    def test_connected_command_passes_shard_and_test_class_properties(self):
        config = _write_config(self.root, SHARDED)
        command = native_command(
            config.components[0], 'connected', './gradlew', root=self.root,
            target={'device': 'flagshipPhoneApi37', 'variant': 'debug', 'shard': '2/3', 'test_class': 'app.ExampleTest'},
        )
        self.assertIn('-Pandroid.testInstrumentationRunnerArguments.numShards=3', command)
        self.assertIn('-Pandroid.testInstrumentationRunnerArguments.shardIndex=1', command)
        self.assertIn('-Pandroid.testInstrumentationRunnerArguments.class=app.ExampleTest', command)
        with self.assertRaisesRegex(ConfigError, '1/N to N/N'):
            android_acceptance.shard_properties('4/3')
        with self.assertRaisesRegex(ConfigError, 'Invalid Android test class filter'):
            android_acceptance.class_properties('Bad;rm -rf /')

    def test_zero_xml_crash_retries_once_and_never_retries_real_failure(self):
        config = _write_config(self.root, SHARDED)
        calls = []

        def crash_then_pass(command, cwd):
            calls.append(command)
            if len(calls) == 2:
                out = Path(cwd) / 'build/outputs/androidTest-results/managedDevice/debug'
                out.mkdir(parents=True, exist_ok=True)
                (out / 'TEST-1.xml').write_text('<testsuite><testcase classname="A" name="t1"/></testsuite>')
                return 0
            return 1

        run(config, 'connected', component='android', runner=crash_then_pass,
            target={'device': 'flagshipPhoneApi37', 'variant': 'debug', 'shard': '1/3'})
        self.assertEqual(len(calls), 2)

        # Real failure with XML written must NOT retry.
        real_calls = []

        def fail_with_xml(command, cwd):
            real_calls.append(command)
            out = Path(cwd) / 'build/outputs/androidTest-results/managedDevice/debug'
            out.mkdir(parents=True, exist_ok=True)
            (out / 'TEST-2.xml').write_text(
                '<testsuite><testcase classname="A" name="t2"><failure>boom</failure></testcase></testsuite>'
            )
            return 1

        with self.assertRaisesRegex(RuntimeError, 'connected failed'):
            run(config, 'connected', component='android', runner=fail_with_xml,
                target={'device': 'flagshipPhoneApi37', 'variant': 'debug', 'shard': '1/3'})
        self.assertEqual(len(real_calls), 1)

    def test_combined_coverage_and_single_journey_record_guard(self):
        results = self.root / 'results'
        results.mkdir()
        (results / 'TEST-shard1.xml').write_text('<testsuite><testcase classname="A" name="one"/></testsuite>')
        (results / 'TEST-shard2.xml').write_text('<testsuite><testcase classname="B" name="two"/></testsuite>')
        ok = android_acceptance.check_combined_coverage(results, expected_classes=['A', 'B'])
        self.assertTrue(ok['passed'])
        self.assertEqual(ok['ran'], 2)
        self.assertEqual(ok['missing_classes'], [])

        missing = android_acceptance.check_combined_coverage(results, expected_classes=['A', 'B', 'C'])
        self.assertFalse(missing['passed'])
        self.assertEqual(missing['missing_classes'], ['C'])

        record = self.root / 'record.json'
        self.assertFalse(android_acceptance.should_write_full_record('onboarding'))
        self.assertTrue(android_acceptance.should_write_full_record(''))
        code = android_acceptance.main(['--results', str(results), '--classes', 'A', '--journey', 'onboarding', '--record-output', str(record)])
        self.assertEqual(code, 0)
        self.assertFalse(record.exists())
        code = android_acceptance.main(['--results', str(results), '--classes', 'A,B', '--record-output', str(record)])
        self.assertEqual(code, 0)
        self.assertTrue(record.exists())
        self.assertTrue(json.loads(record.read_text())['passed'])

    def test_daily_scenarios_plan_only_on_first_schedule_of_day(self):
        config = _write_config(self.root, SCENARIOS)
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'schedule', 'GITHUB_OUTPUT': '', 'STUDIO_PRIVATE': 'false'}), \
                patch.object(daily, 'due', return_value=True):
            planned = outputs(config)
        scenarios = json.loads(planned['daily_scenarios'])
        self.assertEqual([item['id'] for item in scenarios], ['d2d', 'enrollment'])
        self.assertEqual(scenarios[0]['device'], 'phoneApi34')
        self.assertEqual(scenarios[0]['timeout_minutes'], 75)
        self.assertEqual(scenarios[1]['services'], ['postgres'])
        self.assertEqual(scenarios[1]['test_class'], 'app.logdate.EnrollmentTest')

        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_OUTPUT': '', 'STUDIO_PRIVATE': 'false'}), \
                patch.object(daily, 'due', return_value=False):
            self.assertNotIn('daily_scenarios', outputs(config))

        with self.assertRaisesRegex(ConfigError, 'services'):
            _write_config(self.root, SCENARIOS.replace('services: [postgres]', 'services: [mysql]'))

    def test_screenshot_record_command_and_dispatch_lanes(self):
        text = PRODUCT.replace('      api_levels: [34, 36]\n', '      api_levels: [34]\n    screenshot_shards: 2\n')
        config = _write_config(self.root, text)
        app = self.root / 'app/src/screenshotTestDebug/reference/com/example'
        (app / 'First').mkdir(parents=True)
        (app / 'Second').mkdir(parents=True)
        (app / 'First/a.png').write_bytes(b'1')
        (app / 'Second/b.png').write_bytes(b'2')
        command = native_command(config.components[0], 'screenshots', './gradlew', root=self.root,
                                 target={'shard': '1/2', 'record': True})
        self.assertIn('studioRecordScreenshots', command)
        self.assertIn('-PstudioScreenshotInclude=com.example.First', command)

        # Unsharded components can also record references on the comparison host.
        plain = _write_config(self.root, PRODUCT)
        plain_cmd = native_command(plain.components[0], 'screenshots', './gradlew', root=self.root, target={'record': True})
        self.assertIn('studioRecordScreenshots', plain_cmd)

        with patch.dict(os.environ, {'STUDIO_ACTION': 'screenshots-record', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
                                     'GITHUB_OUTPUT': '', 'STUDIO_PRIVATE': 'false'}):
            lanes = json.loads(outputs(config)['screenshot_record_lanes'])
        self.assertEqual([lane['shard'] for lane in lanes], ['1/2', '2/2'])
        self.assertTrue(all(lane['runner'] == 'ubuntu-latest' for lane in lanes))


if __name__ == '__main__':
    unittest.main()
