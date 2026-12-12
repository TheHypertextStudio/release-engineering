"""`./run land`: put the current branch on main through its one pull request.

Agents opened and closed pull requests because nothing told them how a branch
reaches a rebase-only `main`. This command is the whole path: rebase onto the
moved `main`, check the commits, push only this branch, reuse the branch's open
pull request, and merge it by rebase. It never squashes, never creates a second
pull request for a branch, and never touches `main` or a release branch.
"""
import subprocess

from . import commits, hooks

PROTECTED = ('main', 'master')


def _git(root, *arguments, check=True):
    result = subprocess.run(['git', '-C', str(root), *arguments], capture_output=True, text=True)
    if check and result.returncode:
        raise ValueError(f'git {arguments[0]} failed: {(result.stderr or result.stdout).strip()}')
    return result.stdout.strip() if result.returncode == 0 else None


def _gh(root):
    def call(*arguments):
        result = subprocess.run(['gh', *arguments], cwd=root, capture_output=True, text=True)
        if result.returncode:
            raise ValueError(f'gh {arguments[0]} failed: {(result.stderr or result.stdout).strip()}')
        return result.stdout.strip()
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


def _pull_request(github, branch):
    number = github('pr', 'list', '--head', branch, '--state', 'open', '--json', 'number', '--jq', '.[0].number // empty')
    if number:
        return number
    github('pr', 'create', '--head', branch, '--fill')
    return github('pr', 'list', '--head', branch, '--state', 'open', '--json', 'number', '--jq', '.[0].number')


def land(root, github=None, check_commits=None, remote='origin', base='main'):
    """Land the current branch; returns the pull request number."""
    github = github or _gh(root)
    branch = _branch(root)
    if _git(root, 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError('The tree has uncommitted changes; commit them first so nothing is lost in the rebase')
    _rebase(root, remote, base)
    if check_commits:
        check_commits(root, f'{remote}/{base}', 'HEAD')
    # Lease plus include-check refuses to overwrite commits another agent pushed to this branch.
    _git(root, 'push', '--force-with-lease', '--force-if-includes', remote, f'HEAD:refs/heads/{branch}')
    number = _pull_request(github, branch)
    if _requires_checks(github, base):
        github('pr', 'merge', number, '--rebase', '--auto')
    else:
        github('pr', 'checks', number, '--watch', '--fail-fast')
        github('pr', 'merge', number, '--rebase')
    return number


def main(config, arguments):
    if arguments:
        raise ValueError('land takes no arguments; run it on the branch to land')
    root = config.root
    hooks.install(root)
    policy = commits.policy(config)
    number = land(root, check_commits=lambda path, base, head: commits.check_range(path, base, head, policy))
    print(f'Pull request {number} is landing by rebase.')
    return 0
