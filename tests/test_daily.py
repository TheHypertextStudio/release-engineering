import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio import daily
from studio.config import load_config
from studio.plan import outputs
from test_health import Issues
from test_plan import PRODUCT

DAILY = PRODUCT.replace('      api_levels: [34, 36]\n', '      api_levels: [36]\n      daily_api_levels: [34, 35, 36]\n')
URL = 'https://github.com/TheHypertextStudio/logdate-mobile/actions/runs/7'


class DailyTests(unittest.TestCase):
    def load(self, text=DAILY):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(text)
        return load_config(path)

    def plan(self, text, *, event='schedule', number=5, others=(5,), broken=False):
        """What the plan job writes when run `number` starts and `others` are that day's scheduled runs."""
        self.routes = []

        def api(route, **_):
            self.routes.append(route)
            if broken:
                raise subprocess.CalledProcessError(1, 'gh')
            if route.endswith('/runs/7'):
                return {'run_number': number, 'created_at': '2026-12-22T00:42:54Z'}
            return {'workflow_runs': [{'run_number': other} for other in others]}
        environment = {'GITHUB_EVENT_NAME': event, 'GITHUB_RUN_ID': '7', 'GITHUB_OUTPUT': '', 'STUDIO_PRIVATE': 'false'}
        with patch.dict(os.environ, environment), patch.object(daily, 'api', api):
            return outputs(self.load(text))

    def levels(self, *arguments, **keywords):
        jobs = self.plan(*arguments, **keywords).get('daily_emulators')
        return jobs and [job['api_level'] for job in json.loads(jobs)]

    def test_the_first_scheduled_run_of_a_day_tests_every_version(self):
        self.assertEqual(self.levels(DAILY), [34, 35, 36])
        self.assertIn('created=2026-12-22', self.routes[-1])
        # A rerun of the first run sees the later ones and still counts as the first.
        self.assertEqual(self.levels(DAILY, number=5, others=(9, 8, 5)), [34, 35, 36])

    def test_later_runs_that_day_test_nothing_more(self):
        self.assertIsNone(self.levels(DAILY, number=8, others=(8, 5)))

    def test_a_day_is_not_skipped_when_github_cannot_be_read(self):
        self.assertEqual(self.levels(DAILY, broken=True), [34, 35, 36])

    def test_changes_test_only_the_usual_versions(self):
        for event in ('pull_request', 'push', 'workflow_dispatch', 'repository_dispatch'):
            with self.subTest(event=event):
                planned = self.plan(DAILY, event=event)
                self.assertEqual([job['api_level'] for job in json.loads(planned['emulators'])], [36])
                self.assertNotIn('daily_emulators', planned)
                self.assertEqual(self.routes, [])

    def test_a_product_without_daily_versions_gets_the_same_plan_on_every_event(self):
        usual = self.plan(PRODUCT, event='push')
        for event in ('pull_request', 'schedule', 'workflow_dispatch', 'repository_dispatch'):
            with self.subTest(event=event):
                self.assertEqual(self.plan(PRODUCT, event=event), usual)
                # It never asks GitHub about earlier runs either.
                self.assertEqual(self.routes, [])
        self.assertNotIn('daily_emulators', usual)

    def test_daily_versions_run_every_variant(self):
        text = DAILY.replace('      api_levels: [36]\n', '      api_levels: [36]\n      variants: [plainDebug, gmsDebug]\n      profile: pixel_6\n')
        jobs = json.loads(self.plan(text)['daily_emulators'])
        self.assertEqual(len(jobs), 6)
        self.assertEqual(jobs[1], {'component': 'android', 'api_level': 34, 'variant': 'gmsDebug', 'device': '', 'profile': 'pixel_6'})

    def test_a_failing_day_keeps_exactly_one_issue_open(self):
        config, issues = self.load(), Issues()
        for result in ('failure', 'cancelled'):
            with self.subTest(result=result):
                fresh = Issues()
                self.assertEqual(daily.report(config, result, URL, issues=fresh), {'passed': False})
                self.assertEqual([name for name, _ in fresh.created], [daily.title(config)])
                self.assertIn(URL, fresh.created[0][1])
        issues = Issues([{'number': 3, 'title': daily.title(config)}])
        daily.report(config, 'failure', URL, issues=issues)
        self.assertEqual((issues.created, issues.closed), ([], []))

    def test_a_passing_day_closes_the_issue(self):
        config = self.load()
        issues = Issues([{'number': 3, 'title': daily.title(config)}, {'number': 4, 'title': 'Another issue'}])
        self.assertEqual(daily.report(config, 'success', URL, issues=issues), {'passed': True})
        self.assertEqual([number for number, _ in issues.closed], [3])
        quiet = Issues()
        daily.report(config, 'success', URL, issues=quiet)
        self.assertEqual((quiet.created, quiet.closed), ([], []))


if __name__ == '__main__':
    unittest.main()
