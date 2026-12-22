"""Test an app on every Android version once a day, and keep one issue open while that fails."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from .ci import api
from .config import load_config
from .health import GitHubIssues


def due(repository):
    """Whether this run is the first scheduled one of its day, in UTC.

    The schedule asks for a run every six hours, but GitHub starts them hours late and skips some,
    so no fixed hour comes around every day. A rerun keeps the date and number of the run it repeats.
    """
    if os.environ.get('GITHUB_EVENT_NAME') != 'schedule':
        return False
    try:
        run = api(f'repos/{repository}/actions/runs/{os.environ["GITHUB_RUN_ID"]}')
        day = run['created_at'][:10]
        runs = api(f'repos/{repository}/actions/workflows/studio.yml/runs?event=schedule&per_page=100&created={day}')['workflow_runs']
    except subprocess.CalledProcessError:
        # Testing twice in a day costs little. A day nobody tested would go unnoticed.
        return True
    return all(other['run_number'] >= run['run_number'] for other in runs)


def title(config):
    return f'Daily Android tests: {config.product} is failing'


def report(config, result, url, *, issues=None):
    issues = issues or GitHubIssues(config['repository'], label='studio-daily-tests',
                                    about='The daily run on every Android version is failing')
    name = title(config)
    known = next((item for item in issues.open_issues() if item['title'] == name), None)
    passed = result == 'success'
    if passed and known:
        issues.close(known['number'], f'The daily tests pass again on every Android version: {url}')
    elif not passed and not known:
        issues.create(name, 'The daily tests did not pass on every Android version this app supports. Pull requests '
                            'test fewer versions, so a recent change may have broken one they skip.\n\n'
                            f'- Run: {url}\n- Result: {result}\n\nThis issue closes when a daily run passes.')
    return {'passed': passed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    config = load_config(parser.parse_args().root / 'studio.yaml')
    print(json.dumps(report(config, os.environ['STUDIO_RESULT'], os.environ['STUDIO_RUN_URL'])))


if __name__ == '__main__':
    main()
