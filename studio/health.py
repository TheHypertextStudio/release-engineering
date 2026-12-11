"""Probe every production deployment and keep one issue open per failing component."""
import json
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request

from .network import urlopen


def title(config, component):
    return f'Studio health: {config.product} {component} is failing in production'


def probe(url):
    request = Request(url, headers={'User-Agent': 'studio-health'})
    try:
        with urlopen(request, timeout=20) as response:
            return 200 <= response.status < 300, f'HTTP {response.status}'
    except HTTPError as error:
        return False, f'HTTP {error.code}'
    except (URLError, TimeoutError, OSError) as error:
        return False, f'unreachable: {error}'


class GitHubIssues:
    def __init__(self, repository):
        self.repository = repository

    def _gh(self, *arguments):
        return subprocess.run(['gh', *arguments, '--repo', self.repository], capture_output=True, text=True, check=True).stdout

    def open_issues(self):
        return json.loads(self._gh('issue', 'list', '--state', 'open', '--label', 'studio-health', '--limit', '200', '--json', 'number,title'))

    def create(self, name, body):
        subprocess.run(['gh', 'label', 'create', 'studio-health', '--repo', self.repository, '--color', 'B60205',
                        '--description', 'A production health probe is failing'], capture_output=True, check=False)
        self._gh('issue', 'create', '--title', name, '--body', body, '--label', 'studio-health')

    def close(self, number, comment):
        self._gh('issue', 'close', str(number), '--comment', comment)


def check(config, *, probe=probe, issues=None):
    issues = issues or GitHubIssues(config['repository'])
    known = {item['title']: item for item in issues.open_issues()}
    failing = []
    for component in config.components:
        url = component.get('health_url')
        if not url:
            continue
        healthy, detail = probe(url)
        name = title(config, component['id'])
        if healthy:
            if name in known:
                issues.close(known[name]['number'], f'The production probe of {url} passes again ({detail}).')
            continue
        failing.append(component['id'])
        if name not in known:
            issues.create(name, f'The scheduled Studio health lane could not confirm `{component["id"]}` in production.\n\n'
                                f'- Probe: {url}\n- Result: {detail}\n\nThe lane closes this issue when the probe passes again.')
    return {'failing': failing}
