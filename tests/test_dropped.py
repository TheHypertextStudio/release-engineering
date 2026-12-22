import subprocess
import unittest
from unittest.mock import patch

from studio import dropped

DROPPED = 'The job was not acquired by Runner of type hosted even after multiple attempts'
SUPERSEDED = 'Canceling since a higher priority waiting request for studio-Studio/app-pr-7 exists'


def run(identifier, **changes):
    return {'id': identifier, 'event': 'push', 'head_branch': 'main', 'conclusion': 'failure',
            'run_attempt': 1, 'pull_requests': [], **changes}


class DroppedJobTests(unittest.TestCase):
    def rerun(self, runs, message=DROPPED, steps=()):
        self.posted = []

        def api(route, *, method=None, payload=None):
            if method == 'POST':
                self.posted.append(route)
                return None
            if route.endswith('/annotations'):
                if message is None:
                    raise subprocess.CalledProcessError(1, 'gh')
                return [{'message': message}]
            if '/jobs?' in route:
                return {'jobs': [{'id': 5, 'name': 'lane', 'conclusion': 'cancelled', 'steps': list(steps)},
                                 {'id': 6, 'name': 'other', 'conclusion': 'success', 'steps': [{}]}]}
            return {'workflow_runs': runs}

        with patch('studio.dropped.api', side_effect=api):
            return dropped.rerun('Studio/app')

    def test_a_dropped_job_restarts_its_run(self):
        self.assertEqual(self.rerun([run(1)]), [{'run': 1, 'jobs': ['lane']}])
        self.assertEqual(self.posted, ['repos/Studio/app/actions/runs/1/rerun-failed-jobs'])

    def test_stopped_superseded_and_unreadable_jobs_stay_stopped(self):
        for message in (SUPERSEDED, 'The operation was canceled.', None):
            with self.subTest(message=message):
                self.assertEqual(self.rerun([run(1)], message), [])
        self.assertEqual(self.rerun([run(1)], steps=[{'name': 'Set up job'}]), [])

    def test_retries_end_after_the_third_attempt(self):
        self.assertTrue(self.rerun([run(1, run_attempt=2)]))
        self.assertEqual(self.rerun([run(1, run_attempt=3)]), [])

    def test_only_the_newest_run_of_a_branch_restarts(self):
        for newest in (run(2, conclusion=None), run(2, conclusion='success')):
            with self.subTest(newest=newest['conclusion']):
                self.assertEqual(self.rerun([newest, run(1)]), [])

    def test_a_pull_request_restarts_only_while_it_is_open(self):
        change = {'event': 'pull_request', 'head_branch': 'fix'}
        self.assertEqual(self.rerun([run(1, **change)]), [])
        self.assertTrue(self.rerun([run(1, pull_requests=[{'number': 7}], **change)]))

    def test_scheduled_and_manual_runs_never_restart(self):
        for event in ('schedule', 'workflow_dispatch', 'repository_dispatch'):
            self.assertEqual(self.rerun([run(1, event=event)]), [])
        self.assertEqual(self.posted, [])
