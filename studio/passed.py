"""Skip a lane on main when a pull request already passed it with exactly the same files."""
import datetime
import os
import subprocess

from .ci import api

WORKFLOW = 'studio.yml'
# A pass older than this says little about today's packages, tools and standard.
MAX_AGE = datetime.timedelta(hours=24)


def _first_push():
    """Whether this is a push's first attempt. Rerunning the run by hand always runs every lane."""
    return os.environ.get('GITHUB_EVENT_NAME') == 'push' and os.environ.get('GITHUB_RUN_ATTEMPT') == '1'


def _same_files(repository, run, tree, now):
    created = datetime.datetime.fromisoformat(run['created_at'].replace('Z', '+00:00'))
    return ((run.get('head_commit') or {}).get('tree_id') == tree
            and (run.get('head_repository') or {}).get('full_name') == repository
            and now - created <= MAX_AGE)


def pull_request_run(repository, *, now=None):
    """The pull request run that passed with this commit's exact files, or None.

    Git names a commit's files by one tree id, so equal ids mean equal files, whatever the commits are
    called. A pull request landed by rebase on an unchanged main keeps its tree.

    GitHub tests a pull request merged into main, not the branch alone. The two are the same files only
    when the branch already held everything on main, so the branch must contain main as it was before
    this push.
    """
    now = now or datetime.datetime.now(datetime.timezone.utc)
    tree = api(f'repos/{repository}/git/commits/{os.environ["GITHUB_SHA"]}')['tree']['sha']
    runs = api(f'repos/{repository}/actions/workflows/{WORKFLOW}/runs?event=pull_request&status=success&per_page=50')
    run = next((run for run in runs['workflow_runs'] if _same_files(repository, run, tree, now)), None)
    if not run:
        return None
    before = os.environ['STUDIO_PUSH_BEFORE']
    missing = api(f'repos/{repository}/compare/{before}...{run["head_sha"]}?per_page=1')['behind_by']
    return run if missing == 0 else None


def _tools_saved(repository, kinds):
    """The lane kinds whose tools main has saved.

    A pull request can read main's caches but not another pull request's, so main must still run a lane
    of each kind until its tools are saved there.
    """
    pins = os.environ.get('STUDIO_TOOLS_PIN')
    if not pins:
        return set()
    caches = api(f'repos/{repository}/actions/caches?key=studio-tools-&ref=refs/heads/main&per_page=100')
    keys = [cache['key'] for cache in caches['actions_caches']]
    return {kind for kind in kinds if any(key.endswith(f'-{kind}-{pins}') for key in keys)}


def remaining(repository, lanes):
    """The lanes this run still needs, and the address of the run that already passed the others.

    A lane with Node always runs, because only main fills the shared Turbo cache every other run reads.
    Any doubt runs every lane: a repeated check costs minutes, and a missing one could release a fault.
    """
    candidates = [lane for lane in lanes if not lane['node']]
    if not candidates or not _first_push():
        return lanes, ''
    try:
        run = pull_request_run(repository)
        saved = _tools_saved(repository, {lane['kind'] for lane in candidates}) if run else set()
    except (subprocess.CalledProcessError, KeyError, TypeError, ValueError):
        return lanes, ''
    left = [lane for lane in lanes if lane['node'] or lane['kind'] not in saved]
    return (left, run['html_url']) if len(left) < len(lanes) else (lanes, '')
