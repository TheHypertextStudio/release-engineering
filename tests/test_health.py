import http.server
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import health

from studio.config import load_config
from studio.health import check, title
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


class HealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(PRODUCT)
        self.config = load_config(path)

    def test_new_failure_files_exactly_one_issue(self):
        issues = Issues()
        result = check(self.config, probe=lambda url: (False, 'HTTP 503'), issues=issues)
        self.assertEqual(result['failing'], ['server'])
        self.assertEqual(len(issues.created), 1)
        self.assertEqual(issues.created[0][0], title(self.config, 'server'))
        self.assertIn('https://cloud.logdate.app/health', issues.created[0][1])
        self.assertIn('HTTP 503', issues.created[0][1])

    def test_known_failure_does_not_file_a_duplicate(self):
        issues = Issues([{'number': 7, 'title': title(self.config, 'server')}])
        check(self.config, probe=lambda url: (False, 'timeout'), issues=issues)
        self.assertEqual(issues.created, [])

    def test_recovery_closes_the_open_issue(self):
        issues = Issues([{'number': 7, 'title': title(self.config, 'server')}])
        result = check(self.config, probe=lambda url: (True, 'HTTP 200'), issues=issues)
        self.assertEqual(result['failing'], [])
        self.assertEqual([number for number, _ in issues.closed], [7])

    def test_components_without_production_urls_are_not_probed(self):
        probed = []
        check(self.config, probe=lambda url: probed.append(url) or (True, 'HTTP 200'), issues=Issues())
        self.assertEqual(probed, ['https://cloud.logdate.app/health'])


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
            check(load_config(path), probe=probe, issues=Issues())
        self.assertEqual(calls, [('https://cloud.logdate.app/health', ('client.access', 'fixture'))])
        calls.clear()
        check(self.config, probe=probe, issues=Issues())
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
            result = check(load_config(path), probe=lambda *arguments, **keywords: self.fail('probed without a token'), issues=issues)
        self.assertEqual(result['failing'], ['server'])
        self.assertIn('CLOUDFLARE_ACCESS_CLIENT_ID', issues.created[0][1])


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
