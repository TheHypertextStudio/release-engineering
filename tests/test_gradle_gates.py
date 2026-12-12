"""Every Gradle product runs the same static analysis and verification gates."""
import unittest
from pathlib import Path

import yaml

from studio import toolchains

LINT = Path(__file__).resolve().parents[1] / 'studio/lint'


class DetektTests(unittest.TestCase):
    def test_detekt_is_pinned_by_digest_and_installed_for_gradle(self):
        pin = toolchains.load()['detekt']
        self.assertRegex(pin['version'], r'^\d+\.\d+\.\d+(-[\w.]+)?$')
        self.assertTrue(pin['url'].startswith('https://github.com/detekt/detekt/releases/download/'))
        self.assertIn(pin['version'], pin['url'])
        self.assertRegex(pin['sha256'], r'^[0-9a-f]{64}$')
        self.assertIn('detekt', toolchains.required_tools({'gradle'}))

    def test_shared_rules_check_only_size_and_unused_declarations(self):
        config = yaml.safe_load((LINT / 'detekt.yml').read_text())
        active = {f'{ruleset}.{rule}' for ruleset, rules in config.items()
                  if isinstance(rules, dict) and rules.get('active')
                  for rule, settings in rules.items() if isinstance(settings, dict) and settings.get('active')}
        self.assertEqual(active, {'complexity.LargeClass', 'complexity.LongMethod', 'style.UnusedImport',
                                  'style.UnusedParameter', 'style.UnusedPrivateClass', 'style.UnusedPrivateFunction',
                                  'style.UnusedPrivateProperty'})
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
        self.assertEqual(catalog['with']['retention-days'], 2)


if __name__ == '__main__':
    unittest.main()
