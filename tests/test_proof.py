import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from studio import proof
from studio.proof import is_test, judge, land, newest_candidate, prove, same_failure, smallest

SIGNATURE = '0123456789abcdef'
EXPECTED = {'signature': SIGNATURE, 'component': 'curfew-sync.coordinator', 'kind': 'crash', 'exception': 'TypeError',
            'symbols': ['readSchedule'], 'files': ['schedule.mjs']}
BROKEN = 'export const readSchedule = (device) => device.schedule.start;\n'
FIXED = 'export const readSchedule = (device) => device.schedule?.start ?? null;\n'
TEST = '''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readSchedule } from '../src/schedule.mjs';
test('a device without a schedule has no start', () => assert.equal(readSchedule({}), null));
'''


class Repository:
    """A product whose HEAD is the merge commit CI checks out for a pull request."""
    def __init__(self, case, fix, test=TEST):
        self.root = Path(tempfile.mkdtemp())
        case.addCleanup(shutil.rmtree, self.root)
        self.git('init', '-q', '-b', 'main')
        self.write('package.json', '{"type": "module"}')
        self.write('src/schedule.mjs', BROKEN)
        self.commit('main')
        self.git('checkout', '-q', '-b', 'fix')
        self.write('src/schedule.mjs', fix)
        if test:
            self.write('tests/schedule.test.mjs', test)
        self.commit('fix')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', 'fix', '-m', 'merge')

    def git(self, *arguments):
        subprocess.run(['git', '-C', self.root, '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false', *arguments],
                       check=True, capture_output=True)

    def write(self, name, text):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text)

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message)


def changed(name, status='added', deletions=0, **extra):
    return {'filename': name, 'status': status, 'deletions': deletions, **extra}


FILES = [changed('src/schedule.mjs', 'modified', 1), changed('tests/schedule.test.mjs')]
PROVEN = {'after': [{'name': 'a', 'outcome': 'passed', 'trace': ''}],
          'before': [{'name': 'a', 'outcome': 'failed', 'trace': "TypeError: Cannot read properties\n at readSchedule (/w/src/schedule.mjs:1:50)"}]}


class ProofTests(unittest.TestCase):
    def verdict(self, fix, test=TEST, expected=EXPECTED):
        result = smallest(prove(Repository(self, fix, test).root))
        self.assertLess(len(json.dumps(result)), 120_000)
        return judge(result, FILES, expected)

    def test_a_real_fix_is_proven_by_running_its_test_on_both_versions(self):
        self.assertIsNone(self.verdict(FIXED))

    def test_a_test_that_passes_without_the_fix_proves_nothing(self):
        weak = TEST.replace('assert.equal(readSchedule({}), null)', "assert.equal(readSchedule({ schedule: { start: 1 } }), 1)")
        self.assertEqual(self.verdict(FIXED, weak), 'test-passes-without-fix')

    def test_a_fix_that_does_not_work_stays_open(self):
        self.assertEqual(self.verdict(BROKEN + '// tried\n'), 'test-fails-with-fix')

    def test_a_test_that_fails_for_another_reason_is_not_the_crash(self):
        other = TEST.replace('assert.equal(readSchedule({}), null)', "assert.match(readSchedule.toString(), /null/)")
        self.assertEqual(self.verdict(FIXED, other), 'different-failure')

    def test_a_test_that_cannot_load_on_the_old_code_proves_nothing(self):
        helper = TEST.replace('import { readSchedule }', 'import { readSchedule, helper }')
        self.assertIn(self.verdict(FIXED + 'export const helper = 1;\n', helper), {'different-failure', 'test-passes-without-fix'})

    def test_a_pull_request_without_a_test_stays_open(self):
        result = prove(Repository(self, FIXED, None).root)
        self.assertEqual(judge(result, FILES[:1], EXPECTED), 'no-new-test')

    def test_another_bug_needs_a_failing_test_but_no_matching_crash(self):
        other = TEST.replace('assert.equal(readSchedule({}), null)', "assert.match(readSchedule.toString(), /null/)")
        self.assertIsNone(self.verdict(FIXED, other, expected=None))

    def test_gates_an_agent_could_loosen_need_a_person(self):
        for name in ('.github/workflows/studio.yml', 'studio.yaml', 'run', 'web/package.json', 'pnpm-lock.yaml', 'AGENTS.md',
                     'vitest.config.ts', 'migrations/0002_x.sql', 'app/build.gradle.kts', '.claude/settings.json',
                     'LogDate.xcodeproj/project.pbxproj'):
            with self.subTest(name):
                self.assertEqual(judge(PROVEN, [*FILES, changed(name, 'modified')], EXPECTED), 'protected-files')
        self.assertEqual(judge(PROVEN, [*FILES, changed('tests/old.test.ts', 'modified', 1)], EXPECTED), 'tests-removed')
        self.assertEqual(judge(PROVEN, [*FILES, changed('src/old.ts', 'renamed', previous_filename='tests/old.test.ts')], EXPECTED), 'tests-removed')
        self.assertIsNone(judge(PROVEN, [*FILES, changed('tests/old.test.ts', 'modified', 0)], EXPECTED))

    def test_a_freeze_or_full_memory_waits_for_a_person(self):
        for expected in ({**EXPECTED, 'kind': 'anr'}, {**EXPECTED, 'exception': 'OutOfMemoryError'}):
            self.assertEqual(judge(PROVEN, FILES, expected), 'cannot-prove-here')
        self.assertEqual(judge({'after': [], 'before': []}, FILES, EXPECTED), 'cannot-prove-here')

    def test_the_same_failure_needs_the_exception_and_the_place(self):
        self.assertTrue(same_failure('TypeError: x\n at readSchedule (/a/other.mjs:1)', EXPECTED))
        self.assertTrue(same_failure('TypeError: x\n at <anonymous> (/a/schedule.mjs:1)', EXPECTED))
        self.assertFalse(same_failure('TypeError: x\n at run (/a/my-schedule.mjs:1)', EXPECTED))
        self.assertFalse(same_failure('RangeError: x\n at readSchedule (/a/schedule.mjs:1)', EXPECTED))
        self.assertFalse(same_failure('MyTypeErrors at readSchedule', EXPECTED))

    def test_test_files_are_recognized_in_every_language(self):
        for name in ('src/a.test.ts', 'tests/helpers/x.ts', 'app/src/test/kotlin/A.kt', 'shared/src/commonTest/kotlin/A.kt', 'LogDateTests/A.swift'):
            self.assertTrue(is_test(name), name)
        for name in ('src/contest.ts', 'app/src/main/kotlin/Test.kt', 'latest/a.ts'):
            self.assertFalse(is_test(name), name)

    def test_gradle_runs_only_the_new_class_and_reads_its_report(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        (root / 'gradlew').touch()
        source = root / 'client/data/src/commonTest/kotlin/app/logdate/EntryDaoTest.kt'
        source.parent.mkdir(parents=True)
        source.write_text('package app.logdate\n\nclass EntryDaoTest')
        commands = []

        def execute(command, cwd):
            commands.append(command)
            report = root / 'client/data/build/test-results/jvmTest/TEST-app.logdate.EntryDaoTest.xml'
            report.parent.mkdir(parents=True)
            report.write_text('<testsuite><testcase classname="app.logdate.EntryDaoTest" name="loads">'
                              '<failure type="java.lang.IllegalStateException">at app.logdate.EntryDao.loadAll(EntryDao.kt:88)</failure></testcase></testsuite>')
        cases = proof.run_tests(root, [str(source.relative_to(root))], execute)
        self.assertEqual(commands[0][:4], ['./gradlew', ':client:data:jvmTest', '--tests', 'app.logdate.EntryDaoTest'])
        self.assertEqual([(case['name'], case['outcome']) for case in cases], [('app.logdate.EntryDaoTest loads', 'failed')])
        self.assertTrue(same_failure(cases[0]['trace'], {**EXPECTED, 'exception': 'IllegalStateException', 'files': ['EntryDao.kt']}))


class LandTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.told = [], []

    def github(self, route, *, method=None, payload=None):
        self.calls.append((method, route, payload))
        if '/compare/' in route:
            return {'files': FILES}
        if route.endswith('/matching-refs/tags/build/'):
            return [{'ref': f'refs/tags/build/{number}', 'object': {'type': 'tag', 'sha': str(number)}} for number in (9, 10)]
        if '/git/tags/' in route:
            return {'message': 'Build 10\n\nstudio-version: 1.4.0\n'}
        return None

    def ask(self, method, path='', data=None):
        if method == 'GET':
            return EXPECTED if path == f'/{SIGNATURE}' else None
        self.told.append(data)
        return {}

    def event(self, branch=f'claude/crash-{SIGNATURE}', repository='TheHypertextStudio/curfew-sync'):
        return {'repository': {'full_name': 'TheHypertextStudio/curfew-sync'},
                'pull_request': {'number': 7, 'base': {'sha': 'base'}, 'head': {'ref': branch, 'sha': 'head', 'repo': {'full_name': repository}}}}

    def land(self, *, given=PROVEN, checks='success', **event):
        return land(given, event=self.event(**event), checks=checks, ask=self.ask, github=self.github)

    def test_a_proven_fix_merges_the_tested_commit_builds_main_and_tells_the_hub(self):
        self.assertEqual(self.land()['outcome'], 'merged')
        writes = [call for call in self.calls if call[0]]
        self.assertEqual(writes, [
            ('PUT', 'repos/TheHypertextStudio/curfew-sync/pulls/7/merge', {'sha': 'head', 'merge_method': 'rebase'}),
            ('POST', 'repos/TheHypertextStudio/curfew-sync/dispatches', {'event_type': 'component-ready'})])
        self.assertEqual(self.told, [{'signature': SIGNATURE, 'pullRequest': 7, 'outcome': 'merged', 'build': '10', 'version': '1.4.0'}])

    def test_nothing_merges_without_proof_or_with_a_failed_check(self):
        for given, checks, reason in ((PROVEN, 'failure', 'checks-failed'), (PROVEN, '', 'checks-failed'),
                                      ({**PROVEN, 'before': PROVEN['after']}, 'success', 'test-passes-without-fix')):
            self.setUp()
            self.assertEqual(self.land(given=given, checks=checks)['reason'], reason)
            self.assertFalse([call for call in self.calls if call[0]])
            self.assertEqual(self.told, [{'signature': SIGNATURE, 'pullRequest': 7, 'outcome': 'open', 'reason': reason}])

    def test_a_refused_merge_is_reported_and_starts_no_build(self):
        def refuse(route, *, method=None, payload=None):
            if method == 'PUT':
                raise subprocess.CalledProcessError(1, 'gh')
            return self.github(route, method=method, payload=payload)
        result = land(PROVEN, event=self.event(), checks='success', ask=self.ask, github=refuse)
        self.assertEqual(result['reason'], 'merge-refused')
        self.assertFalse([call for call in self.calls if call[0]])

    def test_forks_other_branches_and_unknown_crashes_never_merge(self):
        with self.assertRaises(ValueError):
            self.land(repository='somebody/curfew-sync')
        for branch in ('claude/crash-dialog', 'claude/feature', 'claude/crash-ffffffffffffffff'):
            self.assertEqual(self.land(branch=branch)['outcome'], 'ignored')
        self.assertFalse([call for call in self.calls if call[0]])

    def test_a_proven_bug_fix_merges_without_the_hub(self):
        self.assertEqual(self.land(branch='claude/bugfix-week-start')['outcome'], 'merged')
        self.assertEqual(self.told, [])

    def test_a_product_without_builds_sends_no_version(self):
        self.assertEqual(newest_candidate('a/b', lambda route: []), {})


if __name__ == '__main__':
    unittest.main()
