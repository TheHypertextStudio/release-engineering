import subprocess
import unittest
from unittest.mock import patch

from studio import dropped

DROPPED = 'The job was not acquired by Runner of type hosted even after multiple attempts'
SUPERSEDED = 'Canceling since a higher priority waiting request for studio-Studio/app-pr-7 exists'


def run(identifier, *, started_by='P', **changes):
    """A run whose attempts were started by a person (P) or automatically (A), in that order."""
    return {'id': identifier, 'event': 'push', 'head_branch': 'main', 'conclusion': 'failure',
            'run_attempt': len(started_by), 'started_by': started_by, 'pull_requests': [],
            'run_started_at': f'2026-01-01T00:00:{identifier:02}Z', **actor(started_by[-1]), **changes}


def actor(letter):
    return {'triggering_actor': {'login': dropped.ROBOT if letter == 'A' else 'person'}}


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
            if '/attempts/' in route:
                identifier, _, number = route.split('/runs/')[1].split('/')
                return actor(next(item for item in runs if item['id'] == int(identifier))['started_by'][int(number) - 1])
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

    def test_a_run_restarts_itself_at_most_twice_after_a_person_starts_it(self):
        for history in ('P', 'PA', 'PP', 'PPP', 'PPPA', 'PAAP', 'PAAPA'):
            with self.subTest(history=history):
                self.assertTrue(self.rerun([run(1, started_by=history)]))
        for history in ('PAA', 'PPPAA', 'PAAPAA'):
            with self.subTest(history=history):
                self.assertEqual(self.rerun([run(1, started_by=history)]), [])

    def test_a_rebuild_of_an_older_commit_restarts(self):
        rebuilt = run(1, started_by='PPP', run_started_at='2026-01-02T00:00:00Z')
        newer = run(2, conclusion='success')
        self.assertEqual(self.rerun([newer, rebuilt]), [{'run': 1, 'jobs': ['lane']}])
        # A push that arrives after the rebuild started is the one that counts.
        self.assertEqual(self.rerun([run(3, conclusion=None, run_started_at='2026-01-03T00:00:00Z'), rebuilt]), [])

    def test_only_the_last_started_run_of_a_branch_restarts(self):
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
