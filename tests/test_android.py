"""Gradle lanes get the Android SDK, package credentials and build inputs they need."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import toolchains

ROOT = Path(__file__).resolve().parents[1]


class AndroidSdkTests(unittest.TestCase):
    def test_gradle_components_need_the_android_sdk(self):
        self.assertIn('android-sdk', toolchains.required_tools({'gradle'}))
        self.assertNotIn('android-sdk', toolchains.required_tools({'pnpm'}))

    def test_the_accepted_sdk_licenses_are_pinned_once(self):
        licenses = toolchains.load()['android_sdk_licenses']
        self.assertEqual(set(licenses), {'android-sdk-license', 'android-sdk-preview-license'})
        for digest in licenses.values():
            self.assertRegex(digest, r'^[0-9a-f]{40}$')

    def test_the_runner_sdk_keeps_its_licenses_and_gains_the_pinned_ones(self):
        with tempfile.TemporaryDirectory() as folder:
            sdk = Path(folder) / 'sdk'
            (sdk / 'licenses').mkdir(parents=True)
            (sdk / 'licenses/android-sdk-license').write_text('\nd56f5187479451eabf01fb78af6dfcb131a6481e')
            with patch.dict(os.environ, {'ANDROID_HOME': str(sdk)}):
                self.assertEqual(toolchains.ensure_android_sdk(), sdk)
                toolchains.ensure_android_sdk()
            accepted = (sdk / 'licenses/android-sdk-license').read_text().split()
            pinned = toolchains.load()['android_sdk_licenses']
            self.assertEqual(accepted, ['d56f5187479451eabf01fb78af6dfcb131a6481e', pinned['android-sdk-license']])
            self.assertEqual((sdk / 'licenses/android-sdk-preview-license').read_text().split(),
                             [pinned['android-sdk-preview-license']])

    def test_a_machine_without_an_sdk_gets_one_in_the_standard_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            environ = {key: value for key, value in os.environ.items() if key not in {'ANDROID_HOME', 'ANDROID_SDK_ROOT'}}
            with patch.dict(os.environ, {**environ, 'XDG_CACHE_HOME': folder, 'HOME': folder}, clear=True):
                root = toolchains.ensure_android_sdk()
                self.assertTrue(root.is_relative_to(Path(folder)))
                self.assertTrue((root / 'licenses/android-sdk-license').is_file())
                # Gradle and the Android Gradle Plugin find the SDK through ANDROID_HOME.
                self.assertEqual(os.environ['ANDROID_HOME'], str(root))
                del os.environ['ANDROID_HOME']
                self.assertEqual(toolchains.environment()['ANDROID_HOME'], str(root))


class PackageCredentialTests(unittest.TestCase):
    def test_every_job_that_runs_gradle_can_read_github_packages(self):
        import yaml
        jobs = yaml.load((ROOT / '.github/workflows/product.yml').read_text(), Loader=yaml.BaseLoader)['jobs']
        for name in ('lane', 'emulator', 'candidate'):
            with self.subTest(job=name):
                # Gradle builds read GitHub Packages with GITHUB_ACTOR, which Actions sets, and GITHUB_TOKEN.
                self.assertEqual(jobs[name]['env']['GITHUB_TOKEN'], '${{ github.token }}')
                self.assertEqual(jobs[name]['permissions']['packages'], 'read')


if __name__ == '__main__':
    unittest.main()
