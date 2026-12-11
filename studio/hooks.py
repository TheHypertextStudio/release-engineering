"""The local Git hooks `./run setup` installs in every product checkout.

Each hook only enters `./run hook NAME`, so the launcher picks the pinned Python
and the current engine; a hook never names an interpreter or a copied script.
Hooks live in Git's own hooks directory, which every worktree of a clone shares,
and `./run` resolves to the launcher of the worktree that runs the hook.
"""
import os
from pathlib import Path
import subprocess
import sys

NAMES = ('pre-commit', 'commit-msg', 'pre-push', 'post-commit')
MARKER = '# Studio hook from TheHypertextStudio/release-engineering; ./run setup rewrites it.'
# product-standards once committed hooks to .githooks and pointed core.hooksPath at them.
RETIRED_PATHS = {'.githooks'}


def content(name):
    return f'#!/bin/sh\n{MARKER}\nexec ./run hook {name} "$@"\n'


def _git(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def _retire_hooks_path(root):
    for scope in ('worktree', 'local'):
        value = _git(root, 'config', f'--{scope}', '--get', 'core.hooksPath')
        if value and (value in RETIRED_PATHS or Path(value).name == '.githooks'):
            _git(root, 'config', f'--{scope}', '--unset', 'core.hooksPath')


def install(root):
    """Install the standard hooks; return their names, or [] where there is nothing to install."""
    root = Path(root)
    if os.environ.get('GITHUB_ACTIONS') == 'true' or _git(root, 'rev-parse', '--is-inside-work-tree') != 'true':
        return []
    _retire_hooks_path(root)
    common = Path(_git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    directory = Path(_git(root, 'rev-parse', '--path-format=absolute', '--git-path', 'hooks'))
    if directory.resolve() != (common / 'hooks').resolve():
        raise ValueError(f'core.hooksPath sends Git to {directory}; unset it so the standard hooks run')
    directory.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        path = directory / name
        if path.exists() and path.read_text(errors='replace') != content(name) and MARKER not in path.read_text(errors='replace'):
            raise ValueError(f'{path} is not a standard hook; move its checks into the product and delete it')
    for name in NAMES:
        path = directory / name
        if not path.is_file() or path.read_text() != content(name):
            temporary = path.with_name(name + '.studio')
            temporary.write_text(content(name))
            temporary.chmod(0o755)
            temporary.replace(path)
    return list(NAMES)


def run(root, name, arguments, load):
    """Run one hook. `load` reads the product's studio.yaml, which only the policy hooks need."""
    from . import commits, formatting
    root = Path(root)
    if name == 'install':
        print('Installed hooks: ' + ', '.join(install(root)))
        return 0
    if name == 'post-commit':
        return formatting.main(['--post-commit'], root=root)
    try:
        policy = commits.policy(load())
        if name == 'pre-commit':
            commits.require_identity(root, policy)
            return formatting.main(['--staged'], root=root)
        if name == 'commit-msg':
            message = Path(arguments[0]).read_text(encoding='utf-8')
            # Git leaves comment lines in the file when it opened an editor.
            message = '\n'.join(line for line in message.replace('\r\n', '\n').split('\n') if not line.startswith('#'))
            commits.validate_message(message.strip() + '\n', policy)
            return 0
        if name == 'pre-push':
            commits.verify_push(root, arguments[0], sys.stdin.read(1024 * 1024), policy)
            return 0
    except ValueError as error:
        print(f'Commit policy blocked: {error}', file=sys.stderr)
        return 1
    print(f'Unknown hook {name}', file=sys.stderr)
    return 64
