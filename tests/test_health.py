import tempfile
import unittest
from pathlib import Path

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


if __name__ == '__main__':
    unittest.main()
