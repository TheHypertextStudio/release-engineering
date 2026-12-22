"""Homebrew taps: every cask is styled, tested and installed from this commit on a clean hosted Mac.

Direct Mac promotion moves a cask's version and digest in the shared tap
(studio/direct.py). That push runs the tap's own pipeline, and this acceptance is
what proves the moved cask installs a signed, notarized app and upgrades the version before it.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .config import ConfigError

BREW = ['env', 'HOMEBREW_NO_AUTO_UPDATE=1', 'HOMEBREW_NO_ANALYTICS=1', 'HOMEBREW_NO_INSTALL_CLEANUP=1', 'brew']
APPLICATIONS = Path('/Applications')
PINNED_VERSION = re.compile(r'(?m)^\s*version\s+"[^"]+"')
PINNED_DIGEST = re.compile(r'(?m)^\s*sha256\s+(?:arm:\s*|intel:\s*)?"[0-9a-f]{64}"')


def tap_name(repository):
    owner, name = repository.split('/', 1)
    if not name.startswith('homebrew-') or name == 'homebrew-':
        raise ConfigError(f'A Homebrew tap lives in a repository named homebrew-<tap>, not {repository}')
    return f'{owner.lower()}/{name.removeprefix("homebrew-").lower()}'


def casks(cwd):
    found = sorted(path.relative_to(cwd).as_posix() for path in (Path(cwd) / 'Casks').glob('*.rb'))
    if not found:
        raise ConfigError('A Homebrew tap component holds its casks in Casks/*.rb')
    for name in found:
        text = (Path(cwd) / name).read_text()
        if not PINNED_VERSION.search(text) or not PINNED_DIGEST.search(text):
            raise ConfigError(f'{name} must pin an exact version and sha256, so an install is reproducible')
    return found


def check_commands(component, cwd, generated=()):
    from . import toolchains
    cwd = Path(cwd)
    return [[*BREW, 'style', *casks(cwd)],
            *([*BREW, 'ruby', test] for test in toolchains.sources(cwd, '_test.rb', generated))]


def _capture(command):
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def previous_cask(name, cwd, capture):
    """The newest earlier recipe with another version, or None for a cask's first version."""
    version = PINNED_VERSION.search((cwd / name).read_text()).group(0)
    git = ['git', '-C', str(cwd)]
    for commit in capture([*git, 'log', '--format=%H', '--diff-filter=AM', '--', name]).split():
        recipe = capture([*git, 'show', f'{commit}:./{name}'])
        pinned = PINNED_VERSION.search(recipe)
        if pinned and pinned.group(0) != version:
            return recipe + '\n'
    return None


def _hosted_mac():
    return os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted' and os.environ.get('RUNNER_OS') == 'macOS'


def acceptance(config, component, cwd, runner, capture=_capture):
    """Install every cask from this commit on a disposable hosted Mac, and upgrade it from its last version."""
    if not _hosted_mac():
        # Installing into /Applications would change the developer's own Mac.
        print(f'{component["id"]}: Homebrew install acceptance runs only on a GitHub-hosted Mac', file=sys.stderr)
        return []
    cwd = Path(cwd)
    tap = tap_name(config['repository'])
    commands = []

    def step(command):
        if runner(command, cwd):
            raise RuntimeError(f'Homebrew acceptance failed for component {component["id"]}: {" ".join(command[len(BREW):] or command)}')
        commands.append(command)

    selected = casks(cwd)
    step([*BREW, 'tap-new', '--no-git', tap])
    tapped = Path(capture([*BREW, '--repository', tap]))
    (tapped / 'Casks').mkdir(parents=True, exist_ok=True)
    for name in selected:
        shutil.copyfile(cwd / name, tapped / name)
    for name in selected:
        token = Path(name).stem
        qualified = f'{tap}/{token}'
        info = json.loads(capture([*BREW, 'info', '--cask', '--json=v2', qualified]))['casks'][0]
        apps = [APPLICATIONS / app for artifact in info.get('artifacts', []) if isinstance(artifact, dict)
                for app in artifact.get('app', []) if isinstance(app, str)]

        def verify():
            listed = capture([*BREW, 'list', '--cask', '--versions', token])
            if listed.split() != [token, info['version']]:
                raise RuntimeError(f'Homebrew installed {listed or "nothing"} instead of {token} {info["version"]}')
            for app in apps:
                step(['codesign', '--verify', '--deep', '--strict', '--verbose=2', str(app)])
                step(['spctl', '--assess', '--type', 'execute', '--verbose', str(app)])
                step(['xcrun', 'stapler', 'validate', str(app)])

        def uninstall():
            step([*BREW, 'uninstall', '--cask', qualified])
            left = [str(app) for app in apps if app.exists()]
            if left:
                raise RuntimeError(f'Uninstalling {token} left {", ".join(left)} behind')

        step([*BREW, 'install', '--cask', qualified])
        verify()
        step([*BREW, 'install', '--cask', qualified])
        uninstall()
        previous = previous_cask(name, cwd, capture)
        if previous:
            (tapped / name).write_text(previous)
            step([*BREW, 'install', '--cask', qualified])
            shutil.copyfile(cwd / name, tapped / name)
            step([*BREW, 'upgrade', '--cask', qualified])
            verify()
            uninstall()
    return commands
