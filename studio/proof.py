"""Prove that a pull request fixes a bug, and merge it when it does.

    python -m studio.proof prove --root .    writes the results as the step output `proof`
    python -m studio.proof land              reads them from STUDIO_PROOF

A branch named `<anything>/crash-<signature>` fixes a crash the hub knows, and `<anything>/bugfix-<name>`
fixes any other bug. `prove` runs the pull request's new tests twice: on the fix, and on the code
before it. It runs the pull request's own code, so its job holds no credential. `land` never runs that
code. It reads the two results, compares the failure with the reported crash, and merges. An agent's
claim is never an input.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from xml.etree import ElementTree

from . import crashes
from .ci import api
from .config import load_config
from .versioning import CANDIDATE_VERSION_RE

CRASH_BRANCH = re.compile(r'[\w.-]+/crash-([0-9a-f]{16})')
BUG_BRANCH = re.compile(r'[\w.-]+/bugfix-[\w.-]+')
WEB_TEST = re.compile(r'\.(?:test|spec)\.[cm]?[jt]sx?$')
TEST_FOLDER = re.compile(r'(?:^|/)(?:tests?|__tests__|test-fixtures|testFixtures|[a-zA-Z]+Tests?)/')
# A person decides these: what runs the checks, what an agent is told, what the product depends on, and stored data.
PROTECTED = re.compile(
    r'(?:^|/)(?:\.github|\.claude|\.agents|migrations|drizzle|gradle)/|'
    r'(?:^|/)(?:AGENTS|CLAUDE)\.md$|^(?:run|studio\.yaml|bootstrap)$|'
    r'(?:^|/)(?:package\.json|pnpm-lock\.yaml|pnpm-workspace\.yaml|[\w.-]+\.gradle(?:\.kts)?|gradle\.properties|'
    r'Package\.swift|Package\.resolved|project\.pbxproj|[\w.-]+\.xctestplan|Dockerfile|'
    r'(?:vitest|vite|tsconfig|wrangler|cloudflare|playwright)[\w.-]*\.(?:[cm]?[jt]s|json|toml))$')
# The results travel as one job output and one environment variable, which Linux limits to 128 KB.
TRACE_CHARACTERS = 3_500
KEPT_CASES = 20
TEST_TIMEOUT = 1500


def is_test(path):
    return bool(WEB_TEST.search(path) or TEST_FOLDER.search(path))


def _git(root, *arguments):
    return subprocess.run(['git', '-C', str(root), *arguments], capture_output=True, text=True, check=True).stdout


def changes(root):
    """(status, path) for every file the pull request changes. CI checks out its merge with main."""
    fields = _git(root, 'diff', '--name-status', '--no-renames', '-z', 'HEAD^1', 'HEAD').split('\0')
    return list(zip(fields[::2], fields[1::2]))


def parse_junit(paths):
    """Every test case in these reports as {name, outcome, trace}. A file that never ran has none."""
    cases = []
    for path in paths:
        try:
            tree = ElementTree.parse(path)
        except (OSError, ElementTree.ParseError):
            continue
        for case in tree.iter('testcase'):
            failure = case.find('failure') if case.find('failure') is not None else case.find('error')
            outcome = 'failed' if failure is not None else 'skipped' if case.find('skipped') is not None else 'passed'
            trace = '' if failure is None else '\n'.join(
                [failure.get('type') or '', failure.get('message') or '', failure.text or ''])[:TRACE_CHARACTERS]
            cases.append({'name': f'{case.get("classname", "")} {case.get("name", "")}'.strip()[:400], 'outcome': outcome, 'trace': trace})
    return cases


def _execute(command, cwd):
    print(f'studio: {shlex.join(map(str, command))}', file=sys.stderr, flush=True)
    try:
        return subprocess.run([str(part) for part in command], cwd=cwd, timeout=TEST_TIMEOUT, check=False).returncode
    except subprocess.TimeoutExpired:
        return None


def _above(path, root, name):
    """The nearest folder at or above `path`, up to the repository root, that holds `name`."""
    for folder in (path, *path.parents):
        if (folder / name).is_file():
            return folder
        if folder == root:
            return None
    return None


def _web(root, tests, execute):
    cases = []
    packages = {}
    for test in tests:
        if folder := _above((root / test).parent, root, 'package.json'):
            packages.setdefault(folder, []).append(str((root / test).relative_to(folder)))
    for folder, files in packages.items():
        manifest = json.loads((folder / 'package.json').read_text())
        tools = {**manifest.get('dependencies', {}), **manifest.get('devDependencies', {})}
        with tempfile.TemporaryDirectory(prefix='studio-proof-') as temporary:
            report = Path(temporary) / 'report.xml'
            if 'vitest' in tools:
                # A package can split its tests across configs, and each test file belongs to one of them.
                configs = sorted(folder.glob('vitest*.config.*')) or [None]
                for config in configs:
                    execute(['pnpm', 'exec', 'vitest', 'run', *files, *(['--config', config.name] if config else []),
                             '--passWithNoTests', '--reporter=junit', f'--outputFile={report}'], folder)
                    cases += parse_junit([report])
                    report.unlink(missing_ok=True)
            else:
                loader = ['--import', 'tsx'] if 'tsx' in tools else []
                execute(['node', *loader, '--test', '--test-reporter=junit', f'--test-reporter-destination={report}', *files], folder)
                cases += parse_junit([report])
    return cases


GRADLE_TASKS = {'test': ('testDebugUnitTest', 'test'), 'testDebug': ('testDebugUnitTest',), 'commonTest': ('jvmTest',),
                'jvmTest': ('jvmTest',), 'androidHostTest': ('testAndroidHostTest',), 'androidUnitTest': ('testDebugUnitTest',)}


def _gradle(root, tests, execute):
    cases = []
    for test in tests:
        match = re.fullmatch(r'(?:(.*)/)?src/(\w+)/(?:kotlin|java)/.*?([\w$]+)\.(?:kt|java)', test)
        wrapper = _above((root / test).parent, root, 'gradlew')
        if not match or match.group(2) not in GRADLE_TASKS or not wrapper:
            continue
        module = root / (match.group(1) or '.')
        package = re.search(r'(?m)^package\s+([\w.]+)', (root / test).read_text())
        name = f'{package.group(1)}.{match.group(3)}' if package else match.group(3)
        project = ''.join(f':{part}' for part in module.relative_to(wrapper).parts)
        results = module / 'build' / 'test-results'
        for task in GRADLE_TASKS[match.group(2)]:
            for stale in results.rglob(f'TEST-{name}*.xml'):
                stale.unlink()
            execute(['./gradlew', f'{project}:{task}', '--tests', name, '--continue', '--no-daemon', '--console=plain'], wrapper)
            if reports := sorted(results.rglob(f'TEST-{name}*.xml')):
                cases += parse_junit(reports)
                break
    return cases


def run_tests(root, tests, execute=_execute):
    web = [path for path in tests if WEB_TEST.search(path)]
    gradle = [path for path in tests if path.endswith(('.kt', '.java'))]
    return [*_web(root, web, execute), *_gradle(root, gradle, execute)]


def runnable(path):
    return bool(WEB_TEST.search(path)) or (path.endswith(('.kt', '.java')) and bool(TEST_FOLDER.search(path)))


def prove(root, execute=_execute):
    """Run the new tests with the fix and then without it. Only the product's own files move between runs."""
    root = Path(root).resolve()
    changed = changes(root)
    tests = [path for status, path in changed if status != 'D' and is_test(path)]
    ready = [path for path in tests if runnable(path)]
    if not ready:
        return {'after': [], 'before': []}
    after = run_tests(root, ready, execute)
    for status, path in changed:
        if is_test(path):
            continue
        if status == 'A':
            (root / path).unlink(missing_ok=True)
        else:
            _git(root, 'checkout', 'HEAD^1', '--', path)
    return {'after': after, 'before': run_tests(root, ready, execute)}


def smallest(proof):
    """The same verdict from as few cases as possible, so the results fit in a job output."""
    before = sorted(proof['before'], key=lambda case: case['outcome'] != 'failed')[:KEPT_CASES]
    names = {case['name'] for case in before}
    broken = [case for case in proof['after'] if case['outcome'] == 'failed'][:1]
    after = broken or [case for case in proof['after'] if case['name'] in names] or proof['after'][:1]
    return {'after': [{**case, 'trace': ''} for case in after[:KEPT_CASES * 2]], 'before': before}


def same_failure(trace, expected):
    """Whether a test failed the way the crash did: the same exception, through the same code."""
    if not re.search(rf'(?<![\w$]){re.escape(expected["exception"])}(?![\w$])', trace):
        return False
    files = any(re.search(rf'(?<![\w.-]){re.escape(name)}(?![\w.-])', trace) for name in expected['files'])
    functions = [re.split(r'[.$]', symbol)[-1] for symbol in expected['symbols']]
    return files or any(re.search(rf'(?<![\w$]){re.escape(name)}(?![\w$])', trace) for name in functions if len(name) > 2)


def judge(proof, files, expected=None):
    """None when the fix is proven, or the hub's code for why it is not.

    `files` comes from GitHub rather than from the job that ran the pull request's code.
    """
    if any(PROTECTED.search(item['filename']) for item in files):
        return 'protected-files'
    if any(is_test(name) and item['status'] != 'added' and (item['deletions'] or item['status'] in ('removed', 'renamed'))
           for item in files for name in (item['filename'], item.get('previous_filename', item['filename']))):
        return 'tests-removed'
    if not any(is_test(item['filename']) for item in files):
        return 'no-new-test'
    # A freeze and a full memory stop wherever the code happens to be, so no stack trace can confirm them.
    if expected and (expected['kind'] != 'crash' or expected['exception'] == 'OutOfMemoryError'):
        return 'cannot-prove-here'
    if not proof['after']:
        return 'cannot-prove-here'
    if any(case['outcome'] == 'failed' for case in proof['after']):
        return 'test-fails-with-fix'
    passes = {case['name'] for case in proof['after'] if case['outcome'] == 'passed'}
    failures = [case for case in proof['before'] if case['outcome'] == 'failed' and case['name'] in passes]
    if not failures:
        # A test that could not even start on the old code proves nothing about how that code fails.
        return 'different-failure' if not proof['before'] else 'test-passes-without-fix'
    if expected and not any(same_failure(case['trace'], expected) for case in failures):
        return 'different-failure'
    return None


def newest_candidate(repository, github=api):
    """The newest build that exists, which cannot hold a fix that merges now."""
    tags = github(f'repos/{repository}/git/matching-refs/tags/build/') or []
    builds = {int(tag['ref'].rsplit('/', 1)[-1]): tag['object'] for tag in tags if tag['ref'].rsplit('/', 1)[-1].isdigit()}
    if not builds:
        return {}
    number = max(builds)
    result = {'build': str(number)}
    if builds[number]['type'] == 'tag':
        match = CANDIDATE_VERSION_RE.search(github(f'repos/{repository}/git/tags/{builds[number]["sha"]}').get('message', ''))
        if match and re.fullmatch(r'\d{1,5}(\.\d{1,5}){0,3}', match.group(1)):
            result['version'] = match.group(1)
    return result


def land(proof, *, event, checks, ask=crashes.hub, github=api):
    """Merge a proven fix, or leave it open and say why. Returns what happened."""
    request = event['pull_request']
    repository = event['repository']['full_name']
    branch, head = request['head']['ref'], request['head']['sha']
    if (request['head']['repo'] or {}).get('full_name') != repository:
        raise ValueError('A fork cannot use the automatic merge')
    crash = CRASH_BRANCH.fullmatch(branch)
    if not crash and not BUG_BRANCH.fullmatch(branch):
        return {'outcome': 'ignored', 'detail': f'{branch} is not named like a fix'}
    signature = crash.group(1) if crash else None
    expected = ask('GET', f'/{signature}') if signature else None
    if signature and not expected:
        return {'outcome': 'ignored', 'detail': 'The crash hub does not know this crash'}
    comparison = github(f'repos/{repository}/compare/{request["base"]["sha"]}...{head}?per_page=100')
    files = comparison['files']
    # GitHub lists at most 300 files here, and no crash fix needs that many.
    reason = 'protected-files' if len(files) >= 300 else judge(proof, files, expected)
    if not reason and checks != 'success':
        reason = 'checks-failed'
    newest = newest_candidate(repository, github) if signature and not reason else {}
    if not reason:
        try:
            # Naming the tested commit makes GitHub refuse if anything was pushed since.
            github(f'repos/{repository}/pulls/{request["number"]}/merge', method='PUT', payload={'sha': head, 'merge_method': 'rebase'})
        except subprocess.CalledProcessError:
            reason = 'merge-refused'
    result = {'pullRequest': request['number'], 'outcome': 'open' if reason else 'merged', **({'reason': reason} if reason else {})}
    if not reason:
        # GitHub starts no push run for a merge made with a workflow's own token, so ask for that run.
        github(f'repos/{repository}/dispatches', method='POST', payload={'event_type': 'component-ready'})
    if signature:
        ask('POST', f'/{signature}', {'signature': signature, **result, **({} if reason else newest)})
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog='studio.proof')
    parser.add_argument('action', choices=('prove', 'land'))
    parser.add_argument('--root', type=Path, default=Path.cwd())
    arguments = parser.parse_args(argv)
    if arguments.action == 'prove':
        load_config(arguments.root.resolve() / 'studio.yaml')
        value = json.dumps(smallest(prove(arguments.root)), separators=(',', ':'))
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as target:
                target.write(f'proof={value}\n')
        print(value)
        return 0
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    proof = json.loads(os.environ['STUDIO_PROOF'])
    try:
        result = land(proof, event=event, checks=os.environ.get('STUDIO_CHECKS', ''))
    except HTTPError as error:
        print(f'studio: the crash hub answered HTTP {error.code}', file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
