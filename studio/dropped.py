"""Rerun jobs that GitHub gave up on before any hosted runner took them."""
import argparse
import json
from pathlib import Path
import subprocess

from .ci import api
from .config import load_config

# GitHub cancels such a job and leaves this annotation. A superseded or hand-cancelled job
# says something else, so matching the text never revives a run somebody stopped.
REASON = 'was not acquired by Runner'
RESTARTS = 2
ROBOT = 'github-actions[bot]'
EVENTS = {'push', 'pull_request'}


def was_dropped(repository, job):
    if job['conclusion'] != 'cancelled' or job['steps']:
        return False
    try:
        notes = api(f'repos/{repository}/check-runs/{job["id"]}/annotations')
    except subprocess.CalledProcessError:
        return False
    return any(REASON in note['message'] for note in notes or [])


def restarts(repository, run):
    """Count the automatic restarts since a person last started this run, as far as the limit."""
    count, attempt = 0, run
    while attempt['triggering_actor']['login'] == ROBOT and count < RESTARTS:
        count += 1
        number = run['run_attempt'] - count
        if number < 1:
            break
        attempt = api(f'repos/{repository}/actions/runs/{run["id"]}/attempts/{number}')
    return count


def rerun(repository):
    """Rerun the last started run of each branch when GitHub dropped one of its jobs."""
    results, seen = [], set()
    runs = api(f'repos/{repository}/actions/workflows/studio.yml/runs?per_page=100')['workflow_runs']
    # A person may rebuild an older commit, so the last run started is not always the newest.
    for run in sorted(runs, key=lambda run: run['run_started_at'], reverse=True):
        branch = (run['event'], run['head_branch'])
        if run['event'] not in EVENTS or branch in seen:
            continue
        # Only that run counts: rerunning another would displace the run waiting behind it.
        seen.add(branch)
        if run['conclusion'] not in {'failure', 'cancelled'} or restarts(repository, run) >= RESTARTS:
            continue
        # GitHub lists only open pull requests here, so a merged or closed one stays finished.
        if run['event'] == 'pull_request' and not run['pull_requests']:
            continue
        jobs = api(f'repos/{repository}/actions/runs/{run["id"]}/jobs?per_page=100')['jobs']
        names = [job['name'] for job in jobs if was_dropped(repository, job)]
        if names:
            api(f'repos/{repository}/actions/runs/{run["id"]}/rerun-failed-jobs', method='POST')
            results.append({'run': run['id'], 'jobs': names})
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', type=Path, default=Path.cwd())
    print(json.dumps(rerun(load_config(parser.parse_args().root / 'studio.yaml')['repository'])))


if __name__ == '__main__':
    main()
