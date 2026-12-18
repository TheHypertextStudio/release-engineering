import http.server
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import health

from studio.config import load_config
from studio.health import check, play_vitals, title
from test_plan import PRODUCT


class Issues:
    def __init__(self, existing=()):
        self.open = {item['title']: item for item in existing}
        self.created = []
        self.closed = []

    def open_issues(self):
        return list(self.open.values())

    def create(self, name, body):
        self.created.append((name, body))

    def close(self, number, comment):
        self.closed.append((number, comment))


def HEALTHY(component):
    return True, 'Play vitals within thresholds'


class Reporting:
    """The Play Developer Reporting API, answering with one daily row per metric set."""
    def __init__(self, crash='0.0031', anr='0.0012'):
        self.values = {'crashRateMetricSet': ('userPerceivedCrashRate', crash), 'anrRateMetricSet': ('userPerceivedAnrRate', anr)}
        self.calls = []

    def request(self, method, path, data=None):
        self.calls.append((method, path, data))
        metric_set = path.split('/')[-1].split(':')[0]
        end = {'year': 2026, 'month': 12, 'day': 10, 'timeZone': {'id': 'America/Los_Angeles'}}
        if method == 'GET':
            return {'freshnessInfo': {'freshnesses': [{'aggregationPeriod': 'DAILY', 'latestEndTime': end}]}}
        metric, value = self.values[metric_set]
        older = {**end, 'day': 8}
        return {'rows': [{'startTime': older, 'metrics': [{'metric': metric, 'decimalValue': {'value': '0.5'}}]},
                         {'startTime': {**end, 'day': 9}, 'metrics': [{'metric': metric, 'decimalValue': {'value': value}}]}]}


class HealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(PRODUCT)
        self.config = load_config(path)

    def test_new_failure_files_exactly_one_issue(self):
        issues = Issues()
        result = check(self.config, probe=lambda url: (False, 'HTTP 503'), issues=issues, vitals=HEALTHY)
        self.assertEqual(result['failing'], ['server'])
        self.assertEqual(len(issues.created), 1)
        self.assertEqual(issues.created[0][0], title(self.config, 'server'))
        self.assertIn('https://cloud.logdate.app/health', issues.created[0][1])
        self.assertIn('HTTP 503', issues.created[0][1])

    def test_known_failure_does_not_file_a_duplicate(self):
        issues = Issues([{'number': 7, 'title': title(self.config, 'server')}])
        check(self.config, probe=lambda url: (False, 'timeout'), issues=issues, vitals=HEALTHY)
        self.assertEqual(issues.created, [])

    def test_recovery_closes_the_open_issue(self):
        issues = Issues([{'number': 7, 'title': title(self.config, 'server')}])
        result = check(self.config, probe=lambda url: (True, 'HTTP 200'), issues=issues, vitals=HEALTHY)
        self.assertEqual(result['failing'], [])
        self.assertEqual([number for number, _ in issues.closed], [7])

    def test_components_without_production_urls_are_not_probed(self):
        probed = []
        check(self.config, probe=lambda url: probed.append(url) or (True, 'HTTP 200'), issues=Issues(), vitals=HEALTHY)
        self.assertEqual(probed, ['https://cloud.logdate.app/health'])

    def test_play_components_are_judged_by_play_vitals(self):
        issues = Issues()
        failing = lambda component: (False, 'Play vitals: user-perceived crash rate 2.10% is above 1.09%')
        result = check(self.config, probe=lambda url: (True, 'HTTP 200'), issues=issues, vitals=failing)
        self.assertEqual(result['failing'], ['android'])
        self.assertIn('crash rate', issues.created[0][1])

    def test_held_play_components_are_not_judged(self):
        held = load_config(self._write(PRODUCT.replace('    application_id: app.logdate\n', '    application_id: app.logdate\n    hold: true\n')))
        judged = []
        check(held, probe=lambda url: (True, 'HTTP 200'), issues=Issues(), vitals=lambda c: judged.append(c['id']) or (True, ''))
        self.assertEqual(judged, [])

    def test_access_protected_components_send_the_service_token_and_others_do_not(self):
        text = PRODUCT.replace('    health_url: https://cloud.logdate.app/health\n',
                               '    health_url: https://cloud.logdate.app/health\n    health_access: cloudflare-access\n')
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(text)
        calls = []
        def probe(url, access=None):
            calls.append((url, access))
            return True, 'HTTP 200'
        with patch.dict(os.environ, {'CLOUDFLARE_ACCESS_CLIENT_ID': 'client.access', 'CLOUDFLARE_ACCESS_CLIENT_SECRET': 'fixture'}):
            check(load_config(path), probe=probe, issues=Issues(), vitals=HEALTHY)
        self.assertEqual(calls, [('https://cloud.logdate.app/health', ('client.access', 'fixture'))])
        calls.clear()
        check(self.config, probe=probe, issues=Issues(), vitals=HEALTHY)
        self.assertEqual(calls, [('https://cloud.logdate.app/health', None)])

    def test_access_protected_component_without_a_token_fails_without_a_request(self):
        text = PRODUCT.replace('    health_url: https://cloud.logdate.app/health\n',
                               '    health_url: https://cloud.logdate.app/health\n    health_access: cloudflare-access\n')
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(text)
        issues = Issues()
        environment = {key: value for key, value in os.environ.items() if not key.startswith('CLOUDFLARE_ACCESS_')}
        with patch.dict(os.environ, environment, clear=True):
            result = check(load_config(path), probe=lambda *arguments, **keywords: self.fail('probed without a token'), issues=issues,
                           vitals=HEALTHY)
        self.assertEqual(result['failing'], ['server'])
        self.assertIn('CLOUDFLARE_ACCESS_CLIENT_ID', issues.created[0][1])

    def _write(self, text):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(text)
        return path


class PlayVitalsTests(unittest.TestCase):
    COMPONENT = {'id': 'android', 'kind': 'gradle', 'distribution': 'play', 'application_id': 'app.logdate'}

    def test_latest_day_below_play_thresholds_is_healthy(self):
        client = Reporting()
        healthy, detail = play_vitals(self.COMPONENT, client=client)
        self.assertTrue(healthy, detail)
        self.assertIn('0.31%', detail)
        query = next(data for method, path, data in client.calls if path.endswith('crashRateMetricSet:query'))
        self.assertEqual(query['metrics'], ['userPerceivedCrashRate'])
        # Play publishes daily vitals late, so the query ends where Play says its data ends.
        self.assertEqual(query['timelineSpec']['endTime']['day'], 10)
        self.assertEqual(query['timelineSpec']['aggregationPeriod'], 'DAILY')
        self.assertTrue(all(path.startswith('/v1beta1/apps/app.logdate/') for _, path, _ in client.calls))

    def test_crash_or_anr_rate_above_play_bad_behavior_threshold_fails(self):
        healthy, detail = play_vitals(self.COMPONENT, client=Reporting(crash='0.0210'))
        self.assertFalse(healthy)
        self.assertIn('crash rate 2.10%', detail)
        healthy, detail = play_vitals(self.COMPONENT, client=Reporting(anr='0.0050'))
        self.assertFalse(healthy)
        self.assertIn('ANR rate 0.50%', detail)

    def test_an_app_play_holds_no_vitals_for_yet_is_not_failing(self):
        class Empty(Reporting):
            def request(self, method, path, data=None):
                answer = super().request(method, path, data)
                return answer if method == 'GET' else {}
        healthy, detail = play_vitals(self.COMPONENT, client=Empty())
        self.assertTrue(healthy, detail)
        self.assertIn('no crash or ANR data yet', detail)

    def test_one_missing_rate_does_not_hide_the_other_above_threshold(self):
        class CrashOnly(Reporting):
            def request(self, method, path, data=None):
                answer = super().request(method, path, data)
                return {} if method == 'POST' and 'anrRateMetricSet' in path else answer
        healthy, detail = play_vitals(self.COMPONENT, client=CrashOnly(crash='0.0210'))
        self.assertFalse(healthy)
        self.assertIn('crash rate 2.10%', detail)

    def test_unreachable_vitals_fail_instead_of_passing_silently(self):
        class Broken:
            def request(self, *arguments, **keywords):
                raise OSError('no credentials')
        healthy, detail = play_vitals(self.COMPONENT, client=Broken())
        self.assertFalse(healthy)
        self.assertIn('no credentials', detail)


class AccessProbeTests(unittest.TestCase):
    """An Access login redirect must count as a failure, never as a healthy page."""

    def serve(self, status, location=None):
        seen = []
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers)
                self.send_response(status)
                if location:
                    self.send_header('Location', location)
                self.end_headers()
                self.wfile.write(b'ok')
            def log_message(self, *arguments):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/health', seen

    def test_token_headers_reach_the_origin(self):
        url, seen = self.serve(200)
        self.assertEqual(health.probe(url, access=('client.access', 'fixture')), (True, 'HTTP 200'))
        self.assertEqual((seen[0]['CF-Access-Client-Id'], seen[0]['CF-Access-Client-Secret']), ('client.access', 'fixture'))

    def test_access_redirect_is_a_failure_and_is_not_followed(self):
        url, seen = self.serve(302, 'https://team.cloudflareaccess.com/cdn-cgi/access/login')
        healthy, detail = health.probe(url, access=('client.access', 'fixture'))
        self.assertFalse(healthy)
        self.assertIn('302', detail)
        self.assertEqual(len(seen), 1)


if __name__ == '__main__':
    unittest.main()
