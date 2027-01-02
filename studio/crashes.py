"""Send each app's store crashes to the Studio crash hub, as the one strict report every app uses.

    python -m studio.crashes collect --root .

A report holds the exception's class name, the stack, and the version, system and device model it
happened on. Exception messages, logs and tester comments are never copied out of the store's answer,
so nothing has to be scrubbed from them. The hub rejects any field or value outside this shape.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request

from .config import load_config
from .health import Reporting, judged_by_vitals
from .network import urlopen
from .store import AppStoreClient, StoreError

HUB = 'https://product-admin-hooks.hypertext.studio/internal/crashes'
DAYS = 7
# The hub accepts this many reports in one request.
BATCH = 50
MAX_FRAMES = 60

JAVA_FRAME = re.compile(r'^\s*at ([\w$.<>/\-]+) ?\(([^)]*)\)')
# A class name ends the match, so a message after it can never be captured.
JAVA_EXCEPTION = re.compile(r'^\s*(?:Caused by:? |Exception )?((?:[A-Za-z_$][\w$]*\.)+[A-Za-z_$][\w$]*)(?=:|\s|$)')
NATIVE_FRAME = re.compile(r'^\s*(?:native: )?#\d+ +pc (?:0x)?[0-9a-f]+\s+(\S+)(?: \(([^)+\s]+)(?:\+\d+)?\))?')
MAIN_THREAD = re.compile(r'^\s*"main"')
ANY_THREAD = re.compile(r'^\s*"[^"]*"')
APPLE_FRAME = re.compile(r'^\d+\s+(\S+)\s+0x[0-9a-f]+\s+(.+?)(?: \+ \d+)?(?: \(([^():/]+):(\d+)\))?\s*$')
SOURCE = re.compile(r'^([\w.$-]+)(?::(\d+))?$')


def component_id(config, component):
    """The crash hub's name for a component, which no product has to declare."""
    return f'{config["repository"].split("/")[1].lower()}.{component["id"]}'


def collected(component):
    """Whether a store holds this component's crashes."""
    return judged_by_vitals(component) or (component.get('distribution') == 'app-store' and bool(component.get('app_store_id')))


def _symbol(text):
    return re.sub(r'[^\w$.<>\-:~\[\]()*&@/#,=+]', '_', text)[:300]


def _word(text, limit=40):
    return re.sub(r'_+', '_', re.sub(r'[^\w.,()+-]', '_', text))[:limit].strip('_')


def _java_frame(line):
    match = JAVA_FRAME.match(line)
    if match:
        frame = {'symbol': _symbol(match.group(1))}
        source = SOURCE.match(match.group(2))
        if source and '.' in source.group(1):
            frame['file'] = source.group(1)
            if source.group(2):
                frame['line'] = int(source.group(2))
        return frame
    match = NATIVE_FRAME.match(line)
    if match:
        return {'symbol': _symbol(match.group(2) or 'unknown'), 'module': _word(match.group(1).rsplit('/', 1)[-1], 120)}
    return None


def parse_android(text, kind):
    """The exception class and frames of one Play report, or None when it holds no stack."""
    if kind == 'anr':
        frames, main = [], False
        for line in text.splitlines():
            if ANY_THREAD.match(line):
                main = bool(MAIN_THREAD.match(line))
            elif main and (frame := _java_frame(line)):
                frames.append(frame)
        return ('ApplicationNotResponding', frames[:MAX_FRAMES]) if frames else None
    causes = []
    for line in text.splitlines():
        frame = _java_frame(line)
        if frame:
            if not causes:
                causes.append(('NativeCrash', []))
            causes[-1][1].append(frame)
        elif match := JAVA_EXCEPTION.match(line):
            causes.append((match.group(1), []))
    # Android wraps what went wrong in its own exceptions, and the last cause is the original one.
    found = [cause for cause in causes if cause[1]]
    return (found[-1][0], found[-1][1][:MAX_FRAMES]) if found else None


def parse_apple(text):
    """The exception type and crashed thread of one Apple crash log, or None when it holds no stack."""
    exception, frames, crashed = None, [], False
    for line in text.splitlines():
        if line.startswith('Exception Type:') and not exception:
            words = re.findall(r'[A-Za-z_][\w]*', line.split(':', 1)[1])
            exception = '.'.join(words[:2])
        elif line.startswith('Thread '):
            crashed = ' Crashed' in line
        elif crashed and (match := APPLE_FRAME.match(line)):
            frame = {'symbol': _symbol(match.group(2)), 'module': _word(match.group(1), 120)}
            if match.group(3) and SOURCE.match(match.group(3)):
                frame.update(file=match.group(3), line=int(match.group(4)))
            frames.append(frame)
    return (exception, frames[:MAX_FRAMES]) if exception and frames else None


def _interval(now):
    end = now.replace(minute=0, second=0, microsecond=0)
    parameters = {}
    for name, value in (('startTime', end - datetime.timedelta(days=DAYS)), ('endTime', end)):
        parameters |= {f'interval.{name}.{part}': str(getattr(value, attribute))
                       for part, attribute in (('year', 'year'), ('month', 'month'), ('day', 'day'), ('hours', 'hour'))}
        parameters[f'interval.{name}.timeZone.id'] = 'UTC'
    return parameters


PLAY_KINDS = {'CRASH': 'crash', 'APPLICATION_NOT_RESPONDING': 'anr', 'ANR': 'anr'}


def play_reports(name, component, *, client, now):
    """One report for every crash and ANR cluster Google Play saw this week."""
    base = f'/v1beta1/apps/{component["application_id"]}'
    query = {**_interval(now), 'pageSize': str(BATCH), 'orderBy': 'errorReportCount desc'}
    for issue in client.request('GET', f'{base}/errorIssues:search?{urlencode(query)}').get('errorIssues', []):
        kind = PLAY_KINDS.get(issue.get('type'))
        identifier = issue['name'].rsplit('/', 1)[-1]
        if not kind or not re.fullmatch(r'[\w-]+', identifier):
            continue
        sample = {**_interval(now), 'pageSize': '1', 'filter': f'errorIssueId = {identifier}'}
        reports = client.request('GET', f'{base}/errorReports:search?{urlencode(sample)}').get('errorReports', [])
        parsed = parse_android(reports[0].get('reportText', ''), kind) if reports else None
        if not parsed:
            continue
        report = {'schema': 1, 'component': name, 'source': 'play', 'kind': kind, 'exception': parsed[0], 'frames': parsed[1],
                  'build': str(issue['lastAppVersion']['versionCode']),
                  'reports': max(1, int(issue.get('errorReportCount', 1))), 'people': int(issue.get('distinctUsers', 0))}
        level = str(reports[0].get('osVersion', {}).get('apiLevel', ''))
        if level.isdigit():
            report['os'] = f'API {level}'
        if device := _word(str(reports[0].get('deviceModel', {}).get('marketingName', ''))):
            report['device'] = device
        yield report


def app_store_reports(name, component, *, client, now):
    """One report for every crash TestFlight testers' devices sent this week.

    Apple's API holds TestFlight crash logs only. Crashes of App Store versions stay in Xcode, so those
    versions report through the app's own Send button.
    """
    query = urlencode({'limit': str(BATCH), 'sort': '-createdDate', 'include': 'build', 'fields[builds]': 'version',
                       # Tester comments and email addresses are left out of the request itself.
                       'fields[betaFeedbackCrashSubmissions]': 'createdDate,deviceModel,osVersion,appPlatform,build'})
    page = client.request('GET', f'/v1/apps/{component["app_store_id"]}/betaFeedbackCrashSubmissions?{query}')
    builds = {item['id']: str(item.get('attributes', {}).get('version', '')) for item in page.get('included', []) if item.get('type') == 'builds'}
    since = now - datetime.timedelta(days=DAYS)
    found = {}
    for submission in page.get('data', []):
        facts = submission.get('attributes', {})
        if datetime.datetime.fromisoformat(facts['createdDate'].replace('Z', '+00:00')) < since:
            continue
        # An iPhone app and a Mac app share one App Store record, so each component takes its own.
        if (facts.get('appPlatform') == 'MAC_OS') != (component['kind'] == 'macos'):
            continue
        build = builds.get(((submission.get('relationships', {}).get('build', {}).get('data')) or {}).get('id'), '')
        try:
            log = client.request('GET', f'/v1/betaFeedbackCrashSubmissions/{submission["id"]}/crashLog')
        except StoreError:
            continue
        parsed = parse_apple(log.get('data', {}).get('attributes', {}).get('logText') or '')
        if not parsed or not build.isdigit():
            continue
        key = json.dumps([build, parsed[0], [[frame.get('module'), frame['symbol']] for frame in parsed[1]]])
        if key in found:
            found[key]['reports'] += 1
            continue
        report = {'schema': 1, 'component': name, 'source': 'app-store', 'kind': 'crash', 'exception': parsed[0],
                  'frames': parsed[1], 'build': build, 'reports': 1}
        if re.fullmatch(r'\d{1,3}(\.\d{1,3}){0,2}', str(facts.get('osVersion', ''))):
            report['os'] = f'{"macOS" if component["kind"] == "macos" else "iOS"} {facts["osVersion"]}'
        if device := _word(str(facts.get('deviceModel') or '')):
            report['device'] = device
        found[key] = report
    yield from found.values()


def identity(audience=HUB):
    """This job's own GitHub identity, which the hub checks against the shared pipeline."""
    url = os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'] + '&' + urlencode({'audience': audience})
    request = Request(url, headers={'Authorization': f'Bearer {os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}'})
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read())['value']


def hub(method, path='', data=None, *, token=None):
    """Ask the crash hub. None means it is not accepting crashes, or does not know this one."""
    request = Request(HUB + path, method=method, data=json.dumps(data).encode() if data is not None else None,
                      headers={'Authorization': f'Bearer {token or identity()}', 'Content-Type': 'application/json'})
    for wait in (5, 20, None):
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read())
        except HTTPError as error:
            error.close()
            if error.code == 404:
                return None
            if error.code < 500 or wait is None:
                raise
        except (URLError, TimeoutError):
            if wait is None:
                raise
        # The hub counts a repeated report or result once, so sending it again is safe.
        time.sleep(wait)


def collect(config, *, send=hub, play=None, store=None, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    reports, missing = [], []
    for component in config.components:
        if not collected(component):
            continue
        name = component_id(config, component)
        try:
            if component['distribution'] == 'play':
                reports += play_reports(name, component, client=play or Reporting(), now=now)
            else:
                reports += app_store_reports(name, component, client=store or AppStoreClient(), now=now)
        except (OSError, ValueError, KeyError, StoreError) as error:
            # The store's answer may hold user content, so only the kind of failure is reported.
            missing.append(f'{component["id"]} ({type(error).__name__})')
    accepted = all(send('POST', data=reports[start:start + BATCH]) is not None for start in range(0, len(reports), BATCH))
    return {'reports': len(reports), 'accepted': accepted, 'missing': missing}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='studio.crashes')
    parser.add_argument('action', choices=('collect',))
    parser.add_argument('--root', type=Path, default=Path.cwd())
    arguments = parser.parse_args(argv)
    result = collect(load_config(arguments.root.resolve() / 'studio.yaml'))
    print(json.dumps(result))
    if not result['accepted']:
        print('studio: the crash hub is not accepting crashes yet', file=sys.stderr)
    if result['missing']:
        print(f'studio: could not read crashes for {", ".join(result["missing"])}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
