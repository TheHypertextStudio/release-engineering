"""Every Gradle product runs the same static analysis and verification gates."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import yaml

from studio import plan, screenshots, toolchains
from studio.config import ConfigError, load_config
from studio.lifecycle import check_commands, native_command

LINT = Path(__file__).resolve().parents[1] / 'studio/lint'


class DetektTests(unittest.TestCase):
    def test_detekt_is_pinned_by_digest_and_installed_for_gradle(self):
        pin = toolchains.load()['detekt']
        self.assertRegex(pin['version'], r'^\d+\.\d+\.\d+(-[\w.]+)?$')
        self.assertTrue(pin['url'].startswith('https://github.com/detekt/detekt/releases/download/'))
        self.assertIn(pin['version'], pin['url'])
        self.assertRegex(pin['sha256'], r'^[0-9a-f]{64}$')
        self.assertIn('detekt', toolchains.required_tools({'gradle'}))

    def test_shared_rules_check_size_unused_declarations_and_class_ordering(self):
        config = yaml.safe_load((LINT / 'detekt.yml').read_text())
        active = {f'{ruleset}.{rule}' for ruleset, rules in config.items()
                  if isinstance(rules, dict) and rules.get('active')
                  for rule, settings in rules.items() if isinstance(settings, dict) and settings.get('active')}
        self.assertEqual(active, {'complexity.LargeClass', 'complexity.LongMethod', 'style.ClassOrdering',
                                  'style.UnusedImport', 'style.UnusedParameter', 'style.UnusedPrivateClass',
                                  'style.UnusedPrivateFunction', 'style.UnusedPrivateProperty'})
        self.assertEqual(config['style']['ClassOrdering']['severity'], 'warning')
        self.assertEqual(config['complexity']['LongMethod']['allowedLines'], 60)
        self.assertEqual(config['complexity']['LargeClass']['allowedLines'], 600)
        self.assertTrue(config['config']['validation'])

    def test_compose_previews_are_not_reported_as_unused(self):
        config = yaml.safe_load((LINT / 'detekt.yml').read_text())
        ignored = set(config['style']['UnusedPrivateFunction'].get('ignoreAnnotated', []))
        self.assertTrue({'Preview', 'PreviewLightDark', 'PreviewScreenSizes', 'PreviewFontScale',
                         'PreviewDynamicColors'} <= ignored)

    def test_variables_are_left_to_the_compiler(self):
        # Without the build classpath, detekt cannot resolve a call through a local whose type comes
        # from a library, such as `val done by rememberUpdatedState(onDone)` followed by `done()`.
        config = yaml.safe_load((LINT / 'detekt.yml').read_text())
        self.assertFalse(config['style']['UnusedVariable']['active'])


class VerificationGateTests(unittest.TestCase):
    def test_check_runs_every_coverage_and_api_verification_the_build_defines(self):
        script = (LINT / 'verification.init.gradle').read_text()
        for task in ('apiCheck', 'koverVerify', 'jacocoTestCoverageVerification', 'checkLegacyAbi'):
            self.assertIn(f"'{task}'", script)
        self.assertIn('gradle.lifecycle.beforeProject', script)

    def test_check_validates_debug_screenshots_and_the_lane_keeps_the_catalog(self):
        script = (LINT / 'verification.init.gradle').read_text()
        self.assertIn('validate[A-Za-z0-9]*DebugScreenshotTest', script)
        workflow = yaml.safe_load((LINT.parents[1] / '.github/workflows/product.yml').read_text())
        catalog = next(step for step in workflow['jobs']['lane']['steps'] if step.get('name') == 'Keep the screenshot catalog')
        self.assertEqual(catalog['if'], "always() && matrix.kind == 'gradle'")
        self.assertIn('product/**/build/reports/screenshotTest/**', catalog['with']['path'])
        self.assertEqual(catalog['with']['retention-days'], 1)


class ScreenshotShardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.component = {'id': 'android', 'kind': 'gradle', 'path': '.', 'screenshot_shards': 3}
        for module, name, images in (('app', 'app/HomeKt', 9), ('app', 'app/SearchKt', 4), ('app', 'app/EditorKt', 3),
                                     ('wear', 'wear/TileKt', 2)):
            folder = self.root / module / 'src/screenshotTestDebug/reference' / name
            folder.mkdir(parents=True)
            for image in range(images):
                (folder / f'{image}.png').touch()
        # A build copies references, and those copies are not more work.
        copy = self.root / 'app/build/src/screenshotTestDebug/reference/app/CopyKt'
        copy.mkdir(parents=True)
        (copy / '0.png').touch()

    def properties(self, shard):
        return screenshots.properties(self.component, self.root, shard)

    def test_classes_come_from_the_committed_references(self):
        self.assertEqual(screenshots.classes(self.root),
                         {'app.HomeKt': 9, 'app.SearchKt': 4, 'app.EditorKt': 3, 'wear.TileKt': 2})

    def test_lanes_get_close_to_equal_work_and_the_last_takes_everything_unnamed(self):
        self.assertEqual(self.properties('1/3'), ['-PstudioScreenshotInclude=app.HomeKt'])
        self.assertEqual(self.properties('2/3'), ['-PstudioScreenshotInclude=app.SearchKt'])
        # A preview without a reference is in no list, so only an exclusion still runs it.
        self.assertEqual(self.properties('3/3'), ['-PstudioScreenshotExclude=app.HomeKt,app.SearchKt'])

    def test_a_shard_outside_the_declared_count_is_refused(self):
        for shard in ('0/3', '4/3', '1/2', 'all'):
            with self.subTest(shard=shard), self.assertRaises(ConfigError):
                self.properties(shard)

    def test_more_shards_than_preview_classes_are_refused(self):
        self.component['screenshot_shards'] = 5
        with self.assertRaisesRegex(ConfigError, '4 preview classes'):
            self.properties('1/5')

    def test_check_leaves_split_screenshots_to_their_own_command(self):
        with patch('studio.lifecycle.tool_path', lambda name: name):
            split = check_commands(self.component, self.root)[-1]
            whole = check_commands({'id': 'android', 'kind': 'gradle'}, self.root)[-1]
        self.assertIn('-PstudioScreenshotsApart', split)
        self.assertNotIn('-PstudioScreenshotsApart', whole)
        command = native_command(self.component, 'screenshots', root=self.root, target={'shard': '1/3'})
        self.assertEqual(command[:2], ['./gradlew', 'studioScreenshots'])
        self.assertIn('-PstudioScreenshotInclude=app.HomeKt', command)
        with self.assertRaises(ConfigError):
            native_command({'id': 'android', 'kind': 'gradle'}, 'screenshots', root=self.root)

    def test_the_plan_adds_one_lane_for_each_shard(self):
        lanes = plan._lanes(self.component, self.root, plan.runners(False))
        self.assertEqual([lane['shard'] for lane in lanes], ['', '1/3', '2/3', '3/3'])

    def test_shard_lanes_run_only_the_screenshots(self):
        steps = yaml.safe_load((LINT.parents[1] / '.github/workflows/product.yml').read_text())['jobs']['lane']['steps']
        conditions = {step['run'].split()[1]: step.get('if') for step in steps if step.get('run', '').startswith('./run ')}
        self.assertEqual(conditions['screenshots'], 'matrix.shard')
        for command in ('check', 'build', 'acceptance'):
            self.assertEqual(conditions[command], '${{ !matrix.shard }}')
        # Two lanes of one component must not upload the same artifact name.
        for step in steps:
            if step.get('name') in ('Keep the screenshot catalog', 'Keep failure diagnostics'):
                self.assertIn('strategy.job-index', step['with']['name'])

    def test_only_a_gradle_component_declares_a_sensible_number(self):
        for kind, shards, valid in (('gradle', 3, True), ('gradle', 1, False), ('gradle', True, False), ('pnpm', 3, False)):
            (self.root / 'studio.yaml').write_text(
                'schema: 1\nproduct: app\nrepository: Studio/app\nowner_repository: Studio/app\ncomponents:\n'
                f'  - {{id: android, kind: {kind}, path: ., screenshot_shards: {shards}}}\nrelease: {{required_checks: [android]}}\n')
            with self.subTest(kind=kind, shards=shards):
                if valid:
                    self.assertEqual(load_config(self.root / 'studio.yaml').components[0]['screenshot_shards'], 3)
                else:
                    with self.assertRaisesRegex(ConfigError, 'screenshot_shards'):
                        load_config(self.root / 'studio.yaml')


if __name__ == '__main__':
    unittest.main()
