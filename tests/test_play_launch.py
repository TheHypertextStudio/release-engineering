import unittest
from unittest import mock

from studio import play_launch

APPLICATION = 'studio.hypertext.apps.docket'
CRASH = '''12-25 18:28:02.157  9000  9000 E AndroidRuntime: FATAL EXCEPTION: main
12-25 18:28:02.157  9000  9000 E AndroidRuntime: Process: {process}, PID: 9000
12-25 18:28:02.157  9000  9000 E AndroidRuntime: java.util.IllegalFormatConversionException: d != java.lang.String
'''


def split(name, variant=2, module='base'):
    return {'moduleName': module, 'splitId': name, 'variantId': variant, 'downloadId': f'{module}-{name}-{variant}'}


class SplitTests(unittest.TestCase):
    def names(self, splits, **key):
        return [item['downloadId'] for item in play_launch.pick_splits({'generatedSplitApks': splits, **key})]

    def test_an_emulator_gets_the_base_its_language_its_processor_and_one_density(self):
        splits = [split(name) for name in ('', 'config.en', 'config.de', 'config.x86_64', 'config.arm64_v8a', 'config.xxhdpi', 'config.hdpi')]
        self.assertEqual(self.names([split('', 1), *splits, split('', module='extra')]),
                         ['base--2', 'base-config.en-2', 'base-config.x86_64-2', 'base-config.xxhdpi-2'])

    def test_an_app_without_native_code_needs_no_processor_apk(self):
        self.assertEqual(self.names([split('')]), ['base--2'])

    def test_an_app_that_only_runs_on_arm_says_so(self):
        with self.assertRaisesRegex(play_launch.LaunchError, 'x86_64'):
            self.names([split(''), split('config.arm64_v8a')])

    def test_the_placeholder_of_an_archived_app_is_never_installed(self):
        key = {'generatedSplitApks': [split(''), split('config.en'), split('', 9)]}
        with mock.patch.object(play_launch.play_text, 'is_archived', side_effect=lambda raw: raw == 'base--9'):
            kept = play_launch.without_archived(key, lambda item: item['downloadId'])
        self.assertEqual([item['downloadId'] for item in play_launch.pick_splits(kept)], ['base--2', 'base-config.en-2'])

    def test_protection_that_blocks_other_installers_is_left_out(self):
        self.assertEqual(self.names([split('', 5)], unprotectedGeneratedSplitApks=[split('', 1)]), ['base--1'])


class OpenTests(unittest.TestCase):
    def open(self, *, log='', pid='9000\n'):
        def adb(*arguments, **_):
            if arguments[0] == 'logcat' and '-d' in arguments:
                return log
            return pid if 'pidof' in arguments else ''
        with mock.patch.object(play_launch, 'adb', side_effect=adb) as calls:
            play_launch.open_app(APPLICATION, sleep=lambda _: None)
        return [arguments.args for arguments in calls.call_args_list]

    def test_an_app_that_stays_open_passes_after_two_starts(self):
        self.assertEqual(sum('monkey' in call for call in self.open()), 2)

    def test_a_crash_fails_with_its_stack_trace(self):
        with self.assertRaisesRegex(play_launch.LaunchError, 'IllegalFormatConversionException'):
            self.open(log=CRASH.format(process=APPLICATION))

    def test_another_app_crashing_does_not_count(self):
        self.open(log=CRASH.format(process='com.android.systemui') + CRASH.format(process=f'{APPLICATION}.debug'))

    def test_an_app_that_is_gone_without_a_crash_fails(self):
        with self.assertRaisesRegex(play_launch.LaunchError, 'closed by itself'):
            self.open(pid='')


if __name__ == '__main__':
    unittest.main()
