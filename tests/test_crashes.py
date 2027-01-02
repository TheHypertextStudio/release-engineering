import datetime
import json
import unittest

from studio import crashes
from studio.crashes import app_store_reports, collect, component_id, parse_android, parse_apple, play_reports
from studio.store import StoreError

MARKER = 'MARKER my private journal entry'
NOW = datetime.datetime(2027, 1, 4, 18, 30, tzinfo=datetime.timezone.utc)

ANDROID = f'''Exception java.lang.RuntimeException: Unable to start activity: {MARKER}
  at android.app.ActivityThread.performLaunchActivity (ActivityThread.java:3782)
  at app.logdate.client.Main.onCreate (Main.kt:20)
Caused by java.lang.NumberFormatException: For input string: "{MARKER}"
  at java.lang.Integer.parseInt (Integer.java:652)
  at app.logdate.client.EntryDao.loadAll (EntryDao.kt:88)
  at app.logdate.client.EntryDao$loadAll$1.invokeSuspend (Unknown Source:14)
  {MARKER}
'''
ANR = f'''"Signal Catcher" daemon prio=10 tid=2 Runnable
  at app.logdate.Wrong.thread (Wrong.kt:1)
"main" prio=5 tid=1 Blocked
  | group="main" {MARKER}
  #00  pc 0x00000000000a1b2c  /data/app/{'x' * 8}/lib/arm64/libsqlite.so (sqlite3_step+12)
  at app.logdate.client.Sync.wait (Sync.kt:9)
  - waiting to lock <0x0c> ({MARKER})
"{MARKER}" prio=5 tid=9 Waiting
  at app.logdate.Other.thread (Other.kt:2)
'''
APPLE = f'''Incident Identifier: 1234
Path:            /Users/willie/{MARKER}/LogDate.app
Exception Type:  EXC_BREAKPOINT (SIGTRAP)
Termination Reason: {MARKER}
Application Specific Information:
Fatal error: {MARKER}

Thread 0 name:  {MARKER}
Thread 0:
0   libsystem_kernel.dylib        0x1 mach_msg + 8

Thread 3 Crashed:
0   libswiftCore.dylib            0x0000000190f0 _assertionFailure(_:_:file:line:flags:) + 248
1   LogDate                       0x000000010200 closure #1 in EntryView.body.getter + 120 (EntryView.swift:42)

Thread 4:
0   LogDate                       0x2 unrelated + 1
'''


class Config(dict):
    def __init__(self, *components, repository='TheHypertextStudio/logdate-mobile'):
        super().__init__(repository=repository)
        self.components = components


PLAY = {'id': 'android', 'kind': 'gradle', 'distribution': 'play', 'application_id': 'studio.hypertext.logdate'}
MAC = {'id': 'macos', 'kind': 'macos', 'distribution': 'app-store', 'app_store_id': '77'}


class Play:
    def __init__(self, text=ANDROID):
        self.text = text

    def request(self, method, path, data=None):
        if 'errorIssues:search' in path:
            return {'errorIssues': [
                {'name': 'apps/a/abc', 'type': 'CRASH', 'cause': MARKER, 'location': MARKER, 'errorReportCount': '14',
                 'distinctUsers': '9', 'lastAppVersion': {'versionCode': '240'}},
                {'name': 'apps/a/def', 'type': 'NON_FATAL', 'lastAppVersion': {'versionCode': '240'}}]}
        assert 'errorIssueId+%3D+abc' in path, path
        return {'errorReports': [{'reportText': self.text, 'osVersion': {'apiLevel': '36'},
                                  'deviceModel': {'marketingName': 'Pixel 9 Pro'}}]}


class AppStore:
    paths = ()

    def request(self, method, path, data=None):
        self.paths = (*self.paths, path)
        if path.endswith('/crashLog'):
            return {'data': {'attributes': {'logText': APPLE}}}

        def submission(name, platform, created='2027-01-03T10:00:00Z'):
            return {'id': name, 'attributes': {'createdDate': created, 'appPlatform': platform, 'osVersion': '26.1',
                                               'deviceModel': 'Mac16,1', 'comment': MARKER, 'email': MARKER},
                    'relationships': {'build': {'data': {'id': 'b1'}}}}
        return {'data': [submission('one', 'MAC_OS'), submission('two', 'MAC_OS'), submission('phone', 'IOS'),
                         submission('old', 'MAC_OS', '2026-12-01T10:00:00Z')],
                'included': [{'type': 'builds', 'id': 'b1', 'attributes': {'version': '310'}}]}


class CrashTests(unittest.TestCase):
    def test_an_android_report_keeps_the_original_cause_and_no_message(self):
        exception, frames = parse_android(ANDROID, 'crash')
        self.assertEqual(exception, 'java.lang.NumberFormatException')
        self.assertEqual(frames[1], {'symbol': 'app.logdate.client.EntryDao.loadAll', 'file': 'EntryDao.kt', 'line': 88})
        self.assertEqual(frames[2], {'symbol': 'app.logdate.client.EntryDao$loadAll$1.invokeSuspend'})
        self.assertNotIn('MARKER', json.dumps(frames))

    def test_an_anr_keeps_only_the_main_thread(self):
        exception, frames = parse_android(ANR, 'anr')
        self.assertEqual(exception, 'ApplicationNotResponding')
        self.assertEqual(frames, [{'symbol': 'sqlite3_step', 'module': 'libsqlite.so'},
                                  {'symbol': 'app.logdate.client.Sync.wait', 'file': 'Sync.kt', 'line': 9}])

    def test_an_apple_log_keeps_only_the_crashed_thread(self):
        exception, frames = parse_apple(APPLE)
        self.assertEqual(exception, 'EXC_BREAKPOINT.SIGTRAP')
        self.assertEqual(frames[1], {'symbol': 'closure_#1_in_EntryView.body.getter', 'module': 'LogDate',
                                     'file': 'EntryView.swift', 'line': 42})
        self.assertEqual(len(frames), 2)
        self.assertNotIn('MARKER', json.dumps(frames))

    def test_a_report_without_a_stack_is_left_out(self):
        self.assertIsNone(parse_android(MARKER, 'crash'))
        self.assertIsNone(parse_apple(f'Exception Type: {MARKER}'))

    def test_play_reports_have_the_shape_the_hub_accepts_and_no_user_content(self):
        reports = list(play_reports('logdate-mobile.android', PLAY, client=Play(), now=NOW))
        self.assertEqual(len(reports), 1)
        self.assertEqual({key: value for key, value in reports[0].items() if key != 'frames'},
                         {'schema': 1, 'component': 'logdate-mobile.android', 'source': 'play', 'kind': 'crash',
                          'exception': 'java.lang.NumberFormatException', 'build': '240', 'reports': 14, 'people': 9,
                          'os': 'API 36', 'device': 'Pixel_9_Pro'})
        self.assertNotIn('MARKER', json.dumps(reports))

    def test_testflight_reports_never_ask_for_comments_or_addresses(self):
        client = AppStore()
        reports = list(app_store_reports('logdate-apple.macos', MAC, client=client, now=NOW))
        self.assertEqual([(item['build'], item['reports'], item['os'], item['device']) for item in reports],
                         [('310', 2, 'macOS 26.1', 'Mac16,1')])
        self.assertNotIn('MARKER', json.dumps(reports))
        self.assertIn('fields%5BbetaFeedbackCrashSubmissions%5D=createdDate%2CdeviceModel%2CosVersion%2CappPlatform%2Cbuild', client.paths[0])

    def test_collect_sends_every_store_app_and_names_a_store_it_could_not_read(self):
        class Broken:
            def request(self, *arguments):
                raise StoreError(MARKER)
        sent = []
        result = collect(Config(PLAY, MAC, {'id': 'held', 'distribution': 'play', 'hold': True}, {'id': 'web', 'kind': 'pnpm'}),
                         send=lambda method, path='', data=None: sent.extend(data) or {}, play=Play(), store=Broken(), now=NOW)
        self.assertEqual(result, {'reports': 1, 'accepted': True, 'missing': ['macos (StoreError)']})
        self.assertEqual(sent[0]['component'], 'logdate-mobile.android')

    def test_a_hub_that_is_switched_off_fails_nothing(self):
        result = collect(Config(PLAY), send=lambda *arguments, **keywords: None, play=Play(), now=NOW)
        self.assertEqual(result, {'reports': 1, 'accepted': False, 'missing': []})

    def test_a_component_needs_no_declaration(self):
        self.assertEqual(component_id(Config(repository='TheHypertextStudio/Curfew'), {'id': 'app'}), 'curfew.app')
        self.assertFalse(crashes.collected({**MAC, 'app_store_id': None}))


if __name__ == '__main__':
    unittest.main()
