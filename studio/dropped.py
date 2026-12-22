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
ATTEMPTS = 3
EVENTS = {'push', 'pull_request'}


def was_dropped(repository, job):
    if job['conclusion'] != 'cancelled' or job['steps']:
        return False
    try:
        notes = api(f'repos/{repository}/check-runs/{job["id"]}/annotations')
    except subprocess.CalledProcessError:
        return False
    return any(REASON in note['message'] for note in notes or [])


def rerun(repository):
    """Rerun the newest run of each branch when GitHub dropped one of its jobs."""
    results, seen = [], set()
    for run in api(f'repos/{repository}/actions/workflows/studio.yml/runs?per_page=100')['workflow_runs']:
        branch = (run['event'], run['head_branch'])
        if run['event'] not in EVENTS or branch in seen:
            continue
        # Only the newest run counts: rerunning an older one would displace the run waiting behind it.
        seen.add(branch)
        if run['conclusion'] not in {'failure', 'cancelled'} or run['run_attempt'] >= ATTEMPTS:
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
