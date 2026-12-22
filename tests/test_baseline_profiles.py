import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock
import zipfile

from studio import baseline_profiles as profiles
from studio.config import ConfigError
from studio.lifecycle import native_command

PHONE = {'id': 'phone', 'kind': 'gradle', 'path': '.', 'distribution': 'play', 'application_id': 'app.example'}
OWN_RULE = 'HSPLapp/example/MainActivity;->onCreate(Landroid/os/Bundle;)V\n'
BUILD_FILE = 'android {\n    namespace = "app.example"\n}\nbaselineProfile {\n    mergeIntoMain = true\n}\n'
LIBRARY_RULE = 'HSPLandroidx/compose/ui/Modifier;->then()V\n'


class ProfileCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.write('app/build.gradle.kts', BUILD_FILE)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def check(self, component=PHONE):
        profiles.check_committed(self.root, component)

    def commit(self, baseline=OWN_RULE, startup=OWN_RULE, module='app'):
        self.write(f'{module}/src/main/generated/baselineProfiles/baseline-prof.txt', baseline)
        self.write(f'{module}/src/main/generated/baselineProfiles/startup-prof.txt', startup)


class CommittedProfileTests(ProfileCase):
    def test_only_apps_that_ship_through_play_need_a_profile(self):
        self.assertTrue(profiles.required(PHONE))
        self.assertTrue(profiles.required({**PHONE, 'hold': True}))
        self.assertFalse(profiles.required({'id': 'kit', 'kind': 'gradle', 'distribution': 'maven'}))
        self.assertFalse(profiles.required({'id': 'site', 'kind': 'static-site', 'distribution': 'workers'}))

    def test_an_app_with_both_profiles_passes(self):
        self.commit()
        self.check()

    def test_an_app_that_has_not_recorded_fails(self):
        with self.assertRaisesRegex(ConfigError, 'phone has no Baseline Profile; record it with ./run baseline-profile'):
            self.check()

    def test_one_profile_without_the_other_fails(self):
        for present, missing in (profiles.PROFILES, reversed(profiles.PROFILES)):
            with self.subTest(present):
                self.write(f'app/{profiles.DIRECTORY}/{present}', OWN_RULE)
                with self.assertRaisesRegex(ConfigError, f'no {missing}; record it with ./run baseline-profile'):
                    self.check()
                (self.root / 'app' / profiles.DIRECTORY / present).unlink()

    def test_a_profile_of_libraries_alone_fails(self):
        self.commit(startup=LIBRARY_RULE)
        with self.assertRaisesRegex(ConfigError, "startup-prof.txt without any of the app's own code"):
            self.check()

    def test_a_profile_that_releases_would_not_read_fails(self):
        self.commit()
        self.write('app/build.gradle.kts', BUILD_FILE.replace('mergeIntoMain = true', '// mergeIntoMain = true'))
        with self.assertRaisesRegex(ConfigError, 'leaves its Baseline Profile out of releases'):
            self.check()

    def test_each_app_module_in_a_component_is_checked(self):
        self.commit()
        self.write('app/wear/build.gradle.kts', BUILD_FILE)
        self.commit(startup=LIBRARY_RULE, module='app/wear')
        with self.assertRaisesRegex(ConfigError, "without any of the app's own code"):
            self.check()

    def test_a_profile_of_another_component_does_not_count(self):
        self.write('wear/build.gradle.kts', 'android { }\n')
        self.commit()
        self.assertEqual(profiles.committed(self.root, {**PHONE, 'id': 'watch', 'path': 'wear'}), [])


class StaleProfileTests(ProfileCase):
    def setUp(self):
        super().setUp()
        self.write('app/src/main/java/app/example/Main.kt', 'package app.example\n\nenum class Tab { Home }\n\n@Composable\nfun Home() {}\n')

    def staleness(self):
        tracked = [path.relative_to(self.root).as_posix() for path in self.root.rglob('*') if path.is_file()]
        return profiles.staleness(self.root, PHONE, tracked)

    def rules(self, *names):
        return ''.join(f'HSPLapp/example/{name};->run()V\n' for name in names)

    def test_a_profile_that_matches_the_sources_says_nothing(self):
        # A nested class, a Kotlin file's functions, and code that Hilt, Room and Compose generate.
        self.commit(baseline=self.rules('Tab', 'Tab$Companion', 'MainKt', 'Hilt_Main', 'ItemDao_Impl', 'R$string',
                                        'ComposableSingletons$MainKt'))
        self.assertIsNone(self.staleness())

    def test_a_profile_that_names_removed_screens_asks_for_a_new_recording(self):
        self.commit(baseline=self.rules('Tab', 'MainKt', 'OldScreenKt'))
        self.assertIn('phone: 1 of the 3 classes in its Baseline Profile are gone', self.staleness())
        self.assertIn('./run baseline-profile', self.staleness())

    def test_a_few_removed_classes_are_not_worth_a_recording(self):
        kept = [f'Screen{number}' for number in range(20)]
        self.write('app/src/main/java/app/example/Screens.kt', 'package app.example\n' + ''.join(f'class {name}\n' for name in kept))
        self.commit(baseline=self.rules(*kept, 'Gone'))
        self.assertIsNone(self.staleness())


class BundleTests(unittest.TestCase):
    def verify(self, entries):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'app.aab'
            with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as bundle:
                for name, data in entries.items():
                    bundle.writestr(name, data)
            profiles.verify_bundle(path)

    def report(self, *startup):
        return json.dumps({'dexFiles': [{'checksum': 'a', 'startup': value} for value in startup]})

    def test_a_bundle_with_a_compiled_profile_and_startup_code_passes(self):
        self.verify({profiles.COMPILED: b'pro', profiles.R8_REPORT: self.report(True, False)})

    def test_a_bundle_without_a_compiled_profile_fails(self):
        with self.assertRaisesRegex(ValueError, 'no compiled Baseline Profile'):
            self.verify({profiles.R8_REPORT: self.report(True)})

    def test_a_profile_android_would_ignore_fails(self):
        with self.assertRaisesRegex(ValueError, 'Android ignores'):
            self.verify({profiles.COMPILED: bytes(profiles.MAXIMUM_BYTES), profiles.R8_REPORT: self.report(True)})

    def test_a_bundle_r8_did_not_order_for_startup_fails(self):
        for entries in ({}, {profiles.R8_REPORT: self.report(False)}):
            with self.subTest(entries), self.assertRaisesRegex(ValueError, 'must minify with R8'):
                self.verify({profiles.COMPILED: b'pro', **entries})


class RecordingTests(unittest.TestCase):
    def test_every_app_records_with_the_same_device_and_settings(self):
        command = native_command(PHONE, 'baseline-profile')
        self.assertEqual(command[:3], ['./gradlew', 'generateBaselineProfile', '--init-script'])
        script = Path(command[3]).read_text()
        self.assertIn("create('flagshipPhoneApi36')", script)
        self.assertIn('useConnectedDevices = false', script)
        self.assertIn('-Pandroid.experimental.testOptions.managedDevices.maxConcurrentDevices=1', command)
        self.assertIn('-Pandroid.experimental.testOptions.managedDevices.deviceLockTimeoutMinutes=120', command)

    def test_a_component_that_ships_elsewhere_has_nothing_to_record(self):
        with self.assertRaisesRegex(ConfigError, 'does not ship through Play'):
            native_command({'id': 'kit', 'kind': 'gradle', 'distribution': 'maven'}, 'baseline-profile')

    def with_free_space(self, *gigabytes):
        """Report each amount in turn for the app's disk and the home disk, then keep the last one."""
        amounts = iter(gigabytes)
        current = {'free': None, 'calls': 0}

        def usage(_):
            if current['calls'] % 2 == 0:
                current['free'] = next(amounts, current['free'])
            current['calls'] += 1
            return mock.Mock(free=current['free'] * profiles.GIGABYTE)
        return mock.patch.object(profiles.shutil, 'disk_usage', side_effect=usage)

    def test_a_recording_never_starts_on_a_nearly_full_disk(self):
        with self.with_free_space(19), mock.patch.object(profiles.subprocess, 'Popen') as start:
            with self.assertRaisesRegex(ConfigError, 'needs 20 GB of free disk space'):
                profiles.record(['true'], '.')
            start.assert_not_called()

    def test_a_recording_returns_what_the_command_returned(self):
        with self.with_free_space(50):
            self.assertEqual(profiles.record([sys.executable, '-c', 'raise SystemExit(3)'], '.'), 3)

    def test_a_recording_uses_the_real_path_of_a_linked_sdk(self):
        with tempfile.TemporaryDirectory() as directory:
            sdk = Path(directory).resolve() / 'sdk'
            sdk.mkdir()
            link = sdk.with_name('link')
            link.symlink_to(sdk)
            probe = f'import os; raise SystemExit(os.environ["ANDROID_HOME"] != {str(sdk)!r})'
            with self.with_free_space(50), mock.patch.dict(profiles.toolchains.os.environ, {'ANDROID_HOME': str(link)}):
                self.assertEqual(profiles.record([sys.executable, '-c', probe], '.'), 0)

    def test_a_recording_stops_when_the_disk_runs_low(self):
        started = time.monotonic()
        with self.with_free_space(50, 7), mock.patch.object(profiles, 'SPACE_CHECK_SECONDS', 0.05):
            with self.assertRaisesRegex(ConfigError, 'less than 8 GB'):
                profiles.record([sys.executable, '-c', 'import time; time.sleep(60)'], '.')
        self.assertLess(time.monotonic() - started, 30)


if __name__ == '__main__':
    unittest.main()
