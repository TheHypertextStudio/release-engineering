"""Probe every production deployment and keep one issue open per failing component."""
import json
import os
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .network import context, urlopen

ACCESS_TOKEN = ('CLOUDFLARE_ACCESS_CLIENT_ID', 'CLOUDFLARE_ACCESS_CLIENT_SECRET')


class _NoRedirect(HTTPRedirectHandler):
    # Access answers a bad token with a redirect to its login page, which
    # returns 200. Following it would report a locked-out service as healthy.
    def redirect_request(self, *arguments, **keywords):
        return None


def title(config, component):
    return f'Studio health: {config.product} {component} is failing in production'


def probe(url, access=None):
    headers = {'User-Agent': 'studio-health'}
    opener = urlopen
    if access:
        headers.update({'CF-Access-Client-Id': access[0], 'CF-Access-Client-Secret': access[1]})
        opener = build_opener(HTTPSHandler(context=context()), _NoRedirect).open
    try:
        with opener(Request(url, headers=headers), timeout=20) as response:
            return 200 <= response.status < 300, f'HTTP {response.status}'
    except HTTPError as error:
        error.close()
        if access and 300 <= error.code < 400:
            return False, f'HTTP {error.code}: Cloudflare Access did not accept the service token'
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
        if component.get('health_access') == 'cloudflare-access':
            token = tuple(os.environ.get(name, '') for name in ACCESS_TOKEN)
            if all(token):
                healthy, detail = probe(url, access=token)
            else:
                healthy, detail = False, f'the {" and ".join(ACCESS_TOKEN)} secrets are not set in the production environment'
        else:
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
