"""Probe every production deployment and keep one issue open per failing component."""
import datetime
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


REPORTING = 'https://playdeveloperreporting.googleapis.com'
# Play's bad behavior thresholds: above these, Play lowers the app's visibility on every device.
VITALS = (('crashRateMetricSet', 'userPerceivedCrashRate', 'crash rate', 0.0109),
          ('anrRateMetricSet', 'userPerceivedAnrRate', 'ANR rate', 0.0047))


class Reporting:
    """The Play Developer Reporting API, read with the same workload identity that uploads to Play."""
    def __init__(self, token=None):
        self.token = token or subprocess.run(
            ['gcloud', 'auth', 'print-access-token', '--scopes=https://www.googleapis.com/auth/playdeveloperreporting'],
            capture_output=True, text=True, check=True).stdout.strip()

    def request(self, method, path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        request = Request(REPORTING + path, data=body, method=method,
                          headers={'Authorization': f'Bearer {self.token}', 'Content-Type': 'application/json'})
        with urlopen(request, timeout=60) as response:
            return json.loads(response.read() or b'{}')


def _day(value):
    return datetime.date(value['year'], value['month'], value['day'])


def _metric(client, application_id, metric_set, metric):
    base = f'/v1beta1/apps/{application_id}/{metric_set}'
    freshness = client.request('GET', base)['freshnessInfo']['freshnesses']
    # Play publishes daily vitals a day or two late, so the query ends where Play says its data ends.
    end = next(item['latestEndTime'] for item in freshness if item['aggregationPeriod'] == 'DAILY')
    start = _day(end) - datetime.timedelta(days=7)
    query = {'timelineSpec': {'aggregationPeriod': 'DAILY', 'endTime': end,
                              'startTime': {**end, 'year': start.year, 'month': start.month, 'day': start.day}},
             'metrics': [metric]}
    rows = client.request('POST', base + ':query', query).get('rows', [])
    if not rows:
        return None
    latest = max(rows, key=lambda row: _day(row['startTime']))
    return float(next(item['decimalValue']['value'] for item in latest['metrics'] if item['metric'] == metric))


def play_vitals(component, *, client=None):
    """Judge a Play app by the latest day of Play's user-perceived crash and ANR rates."""
    try:
        client = client or Reporting()
        rates = [(label, _metric(client, component['application_id'], metric_set, metric), limit)
                 for metric_set, metric, label, limit in VITALS]
    except (OSError, ValueError, KeyError, StopIteration, subprocess.CalledProcessError) as error:
        return False, f'Play vitals unavailable: {error}'
    bad = [f'user-perceived {label} {value:.2%} is above {limit:.2%}'
           for label, value, limit in rates if value is not None and value > limit]
    if bad:
        return False, 'Play vitals: ' + '; '.join(bad)
    # Play answered but holds no daily rows: an app with no live release, or too few users for Play to
    # report a rate. There is nothing to judge yet, which is not the same as an outage.
    if any(value is None for _, value, _ in rates):
        return True, 'Play vitals: no crash or ANR data yet (no live release, or too few users for Play to report)'
    return True, 'Play vitals: ' + ', '.join(f'user-perceived {label} {value:.2%}' for label, value, _ in rates)


def judged_by_vitals(component):
    return component.get('distribution') == 'play' and not component.get('hold')


class GitHubIssues:
    def __init__(self, repository, label='studio-health', about='A production health probe is failing'):
        self.repository = repository
        self.label = label
        self.about = about

    def _gh(self, *arguments):
        return subprocess.run(['gh', *arguments, '--repo', self.repository], capture_output=True, text=True, check=True).stdout

    def open_issues(self):
        return json.loads(self._gh('issue', 'list', '--state', 'open', '--label', self.label, '--limit', '200', '--json', 'number,title'))

    def create(self, name, body):
        subprocess.run(['gh', 'label', 'create', self.label, '--repo', self.repository, '--color', 'B60205',
                        '--description', self.about], capture_output=True, check=False)
        self._gh('issue', 'create', '--title', name, '--body', body, '--label', self.label)

    def close(self, number, comment):
        self._gh('issue', 'close', str(number), '--comment', comment)


def check(config, *, probe=probe, issues=None, vitals=play_vitals):
    issues = issues or GitHubIssues(config['repository'])
    known = {item['title']: item for item in issues.open_issues()}
    failing = []
    for component in config.components:
        url = component.get('health_url')
        if url and component.get('health_access') == 'cloudflare-access':
            token = tuple(os.environ.get(name, '') for name in ACCESS_TOKEN)
            if all(token):
                healthy, detail = probe(url, access=token)
            else:
                healthy, detail = False, f'the {" and ".join(ACCESS_TOKEN)} secrets are not set in the production environment'
        elif url:
            healthy, detail = probe(url)
        elif judged_by_vitals(component):
            url = f'Play vitals of {component["application_id"]}'
            healthy, detail = vitals(component)
        else:
            continue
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
