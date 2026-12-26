import datetime
import os
import subprocess
import unittest
from unittest.mock import patch

from studio import passed

REPOSITORY = 'TheHypertextStudio/docket-android'
NOW = datetime.datetime.now(datetime.timezone.utc)
URL = f'https://github.com/{REPOSITORY}/actions/runs/7'


def lane(component, kind, node=False):
    return {'component': component, 'kind': kind, 'node': node}


APP = lane('app', 'gradle')


def run(tree='files', hours=1, repository=REPOSITORY):
    return {'html_url': URL, 'created_at': (NOW - datetime.timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'head_sha': 'head', 'head_commit': {'tree_id': tree}, 'head_repository': {'full_name': repository}}


class PassedTests(unittest.TestCase):
    def remaining(self, lanes, *, runs=(), kinds=('gradle',), event='push', attempt='1', broken=False, behind=0):
        """The lanes left on a push whose files have the tree id `files`."""
        self.routes = []

        def api(route, **_):
            self.routes.append(route)
            if broken:
                raise subprocess.CalledProcessError(1, 'gh')
            if '/git/commits/' in route:
                return {'tree': {'sha': 'files'}}
            if '/compare/' in route:
                self.assertIn('/compare/before...head', route)
                return {'behind_by': behind}
            if '/caches' in route:
                return {'actions_caches': [{'key': f'studio-tools-Linux-ARM64-{kind}-pin'} for kind in kinds]}
            return {'workflow_runs': list(runs)}

        environment = {'GITHUB_EVENT_NAME': event, 'GITHUB_RUN_ATTEMPT': attempt, 'GITHUB_SHA': 'commit',
                       'STUDIO_TOOLS_PIN': 'pin', 'STUDIO_PUSH_BEFORE': 'before'}
        with patch.dict(os.environ, environment), patch.object(passed, 'api', api):
            return passed.remaining(REPOSITORY, lanes)

    def test_a_push_skips_a_lane_its_pull_request_passed_with_the_same_files(self):
        self.assertEqual(self.remaining([APP], runs=[run('other'), run()]), ([], URL))
        self.assertIn('event=pull_request&status=success', self.routes[1])

    def test_a_push_runs_every_lane_unless_the_same_files_passed_here_within_a_day(self):
        for name, found in {'no run': [], 'other files': [run('other')], 'old': [run(hours=25)],
                            'a fork': [run(repository='somebody/docket-android')],
                            'no commit': [{**run(), 'head_commit': None}]}.items():
            with self.subTest(name):
                self.assertEqual(self.remaining([APP], runs=found), ([APP], ''))

    def test_a_pass_against_an_older_main_does_not_count(self):
        # The pull request run then tested a merge whose files may differ from the branch's own.
        self.assertEqual(self.remaining([APP], runs=[run()], behind=1), ([APP], ''))

    def test_only_a_push_that_nobody_reran_looks_for_an_earlier_pass(self):
        for event, attempt in (('pull_request', '1'), ('merge_group', '1'), ('push', '2')):
            with self.subTest(event=event, attempt=attempt):
                self.assertEqual(self.remaining([APP], runs=[run()], event=event, attempt=attempt), ([APP], ''))
                self.assertEqual(self.routes, [])

    def test_a_node_lane_always_runs_because_it_fills_the_shared_cache(self):
        web = lane('web', 'pnpm', node=True)
        self.assertEqual(self.remaining([APP, web], runs=[run()]), ([web], URL))
        self.assertEqual(self.remaining([web], runs=[run()]), ([web], ''))
        self.assertEqual(self.routes, [])

    def test_a_lane_runs_until_main_has_saved_its_tools(self):
        kit = lane('kit', 'swiftpm')
        self.assertEqual(self.remaining([APP, kit], runs=[run()]), ([kit], URL))
        self.assertEqual(self.remaining([APP], runs=[run()], kinds=()), ([APP], ''))

    def test_a_failed_lookup_runs_every_lane(self):
        self.assertEqual(self.remaining([APP], broken=True), ([APP], ''))


if __name__ == '__main__':
    unittest.main()
