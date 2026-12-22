"""`./run land`: put the current branch on main through its one pull request.

Agents opened and closed pull requests because nothing told them how a branch
reaches a rebase-only `main`. This command is the whole path: rebase onto the
moved `main`, check the commits, push only this branch, reuse the branch's open
pull request, and merge it by rebase. It never squashes, never creates a second
pull request for a branch, and never touches `main` or a release branch.

A pull request exists to give developers understanding, so land never opens one
with the commit messages as its description. The author writes that description.
"""
import argparse
import json
from pathlib import Path
import subprocess

from . import commits, hooks

PROTECTED = ('main', 'master')
CHECK_SUITE_EVENT = 'com.github.pull_request.check_suite.status.changed.v1'
CHECK_WAIT_TIMEOUT = '60m'
TEMPLATE = 'https://github.com/TheHypertextStudio/.github/blob/main/.github/pull_request_template.md'


def _git(root, *arguments, check=True):
    result = subprocess.run(['git', '-C', str(root), *arguments], capture_output=True, text=True)
    if check and result.returncode:
        raise ValueError(f'git {arguments[0]} failed: {(result.stderr or result.stdout).strip()}')
    return result.stdout.strip() if result.returncode == 0 else None


def _gh(root):
    def call(*arguments):
        result = subprocess.run(['gh', *arguments], cwd=root, capture_output=True, text=True)
        stdout = result.stdout.strip()
        # `gh pr checks --json` exits 8 while checks are pending and 1 when one fails.
        if result.returncode and not (
            arguments[:2] == ('pr', 'checks') and '--json' in arguments and stdout.startswith('[')
        ):
            raise ValueError(f'gh {arguments[0]} failed: {(result.stderr or stdout).strip()}')
        return stdout
    return call


def _branch(root):
    branch = _git(root, 'symbolic-ref', '--quiet', '--short', 'HEAD', check=False)
    if not branch:
        raise ValueError('Check out the branch to land; a detached HEAD has no pull request')
    if branch in PROTECTED or branch.startswith('release/'):
        raise ValueError(f'{branch} is not a change branch; main only receives pull requests')
    return branch


def _rebase(root, remote, base):
    _git(root, 'fetch', '--quiet', remote)
    if _git(root, 'rebase', f'{remote}/{base}', check=False) is None:
        _git(root, 'rebase', '--abort', check=False)
        raise ValueError(f'The rebase onto {remote}/{base} hit a conflict; resolve it, then run land again')
    if _git(root, 'rev-list', '--merges', f'{remote}/{base}..HEAD'):
        raise ValueError('The branch still holds a merge commit; main stays linear')


def _requires_checks(github, base):
    # Rulesets and classic protection both show up under the branch's effective rules.
    answer = github('api', f'repos/{{owner}}/{{repo}}/rules/branches/{base}',
                    '--jq', 'any(.[]; .type == "required_status_checks")')
    return answer == 'true'


def _open_pull_request(github, branch):
    return github('pr', 'list', '--head', branch, '--state', 'open', '--json', 'number', '--jq', '.[0].number // empty')


def _description(path):
    if path is None:
        return None
    body = Path(path)
    if not body.is_file() or not body.read_text(encoding='utf-8').strip():
        raise ValueError(f'{path} holds no pull request description')
    return str(body.resolve())


def _describe(github, branch, number, body):
    """Open the branch's pull request with `body`, or give the open one that description."""
    if number:
        if body:
            github('pr', 'edit', number, '--body-file', body)
        return number
    # The flag wins over --fill, which then supplies only the title.
    github('pr', 'create', '--head', branch, '--fill', '--body-file', body)
    return _open_pull_request(github, branch)


def _checks_state(github, number):
    raw = github('pr', 'checks', number, '--json', 'name,bucket')
    if not raw:
        return 'pending', []
    checks = json.loads(raw)
    if not checks:
        return 'pending', []
    failed = [entry.get('name', '?') for entry in checks if entry.get('bucket') in {'fail', 'cancel'}]
    if failed:
        return 'failed', failed
    if any(entry.get('bucket') == 'pending' for entry in checks):
        return 'pending', []
    return 'passed', []


def _wait_for_checks(github, number):
    url = github('pr', 'view', number, '--json', 'url', '--jq', '.url')
    while True:
        state, failed = _checks_state(github, number)
        if state == 'passed':
            return
        if state == 'failed':
            names = ', '.join(failed)
            raise ValueError(f'Checks failed on pull request {number}: {names}')
        # Wait for the next check-suite completion instead of polling with --watch.
        github('event', 'listen', '--resource', url, '--event', CHECK_SUITE_EVENT, '--timeout', CHECK_WAIT_TIMEOUT)


def land(root, github=None, check_commits=None, remote='origin', base='main', body_file=None):
    """Land the current branch; returns the pull request number.

    `body_file` holds the pull request description. It is required when the
    branch has no open pull request, and replaces the description of one that is.
    """
    github = github or _gh(root)
    body = _description(body_file)
    branch = _branch(root)
    if _git(root, 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError('The tree has uncommitted changes; commit them first so nothing is lost in the rebase')
    _rebase(root, remote, base)
    if check_commits:
        check_commits(root, f'{remote}/{base}', 'HEAD')
    number = _open_pull_request(github, branch)
    if not number and not body:
        raise ValueError(
            f'{branch} has no open pull request. Write its description to a file and run '
            './run land --body-file PATH. The description gives other developers understanding: the problem, '
            'how the change works, where to start reading, the decisions and their costs, and what is '
            f'unproven, in the depth the size of the change needs. Follow {TEMPLATE}')
    # Lease plus include-check refuses to overwrite commits another agent pushed to this branch.
    _git(root, 'push', '--force-with-lease', '--force-if-includes', remote, f'HEAD:refs/heads/{branch}')
    number = _describe(github, branch, number, body)
    if _requires_checks(github, base):
        github('pr', 'merge', number, '--rebase', '--auto')
    else:
        _wait_for_checks(github, number)
        github('pr', 'merge', number, '--rebase')
    return number


def main(config, arguments):
    parser = argparse.ArgumentParser(prog='./run land', description='Rebase the current branch onto main and merge its pull request')
    parser.add_argument('--body-file', metavar='PATH',
                        help='the pull request description; required when the branch has no open pull request')
    options = parser.parse_args(arguments)
    root = config.root
    hooks.install(root)
    policy = commits.policy(config)
    number = land(root, check_commits=lambda path, base, head: commits.check_range(path, base, head, policy),
                  body_file=options.body_file)
    print(f'Pull request {number} is landing by rebase.')
    return 0
