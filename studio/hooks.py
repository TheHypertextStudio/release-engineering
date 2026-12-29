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
ENGINE_OUTPUT = '.studio/'
# Text that marks a hook installed by tooling the standard replaced: product-standards'
# .githooks and .hypertext/formatting/commit.py, and the scripts/validation hooks.
RETIRED_TOOLING = ('.hypertext/', '.githooks', 'hypertext-formatting-hooks', 'scripts/validation/', 'scripts/hypertext.py')
RETIRED_SUFFIX = '.retired'


def content(name):
    return f'#!/bin/sh\n{MARKER}\nexec ./run hook {name} "$@"\n'


def _git(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def _retire_hooks_paths(common):
    """Unset every core.hooksPath the repository set, in its own config and in each worktree's.

    The standard owns a product's hooks, so a hooks path in repository config only
    points Git at hooks the product or retired tooling installed. Worktree configs
    live beside the common config, so this reaches worktrees whose folders are gone.
    """
    files = [common / 'config', common / 'config.worktree', *sorted((common / 'worktrees').glob('*/config.worktree'))]
    for file in files:
        if file.is_file() and _git(common, 'config', '--file', str(file), '--get-all', 'core.hooksPath') is not None:
            _git(common, 'config', '--file', str(file), '--unset-all', 'core.hooksPath')


def _retire_hook(path):
    target = path.with_name(path.name + RETIRED_SUFFIX)
    index = 1
    while target.exists():
        index += 1
        target = path.with_name(f'{path.name}{RETIRED_SUFFIX}.{index}')
    path.rename(target)
    return target


def _retire_hooks(directory):
    """Move aside hooks the standard replaces and hooks that retired tooling installed."""
    retired = []
    for path in sorted(directory.iterdir()):
        # Git runs only hooks named exactly like an event, and event names have no dot.
        if not path.is_file() or '.' in path.name:
            continue
        text = path.read_text(errors='replace')
        if MARKER in text:
            continue
        if path.name in NAMES or any(token in text for token in RETIRED_TOOLING):
            retired.append(_retire_hook(path))
    return retired


def _exclude_engine_output(common):
    # The engine writes build output and journals under .studio/ in any component, and the
    # clone's own exclude file covers every worktree without a line in each product's .gitignore.
    exclude = common / 'info' / 'exclude'
    text = exclude.read_text() if exclude.is_file() else ''
    if ENGINE_OUTPUT in text.splitlines():
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(text + ('' if not text or text.endswith('\n') else '\n') + ENGINE_OUTPUT + '\n')


def install(root):
    """Install the standard hooks; return their names, or [] where there is nothing to install."""
    root = Path(root)
    if os.environ.get('GITHUB_ACTIONS') == 'true' or _git(root, 'rev-parse', '--is-inside-work-tree') != 'true':
        return []
    common = Path(_git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    _exclude_engine_output(common)
    _retire_hooks_paths(common)
    directory = Path(_git(root, 'rev-parse', '--path-format=absolute', '--git-path', 'hooks'))
    if directory.resolve() != (common / 'hooks').resolve():
        raise ValueError(f'core.hooksPath in your own Git config sends Git to {directory}; unset it so the standard hooks run')
    directory.mkdir(parents=True, exist_ok=True)
    for path in _retire_hooks(directory):
        print(f'Retired {path.name.removesuffix(RETIRED_SUFFIX)} hook: moved it to {path}', file=sys.stderr)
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
    from . import commits, formatting, source_limits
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
            updates = sys.stdin.read(1024 * 1024)
            commits.verify_push(root, arguments[0], updates, policy)
            try:
                source_limits.verify_push(root, arguments[0], updates)
            except ValueError as error:
                print(f'Source limit blocked: {error}', file=sys.stderr)
                return 1
            return 0
    except ValueError as error:
        print(f'Commit policy blocked: {error}', file=sys.stderr)
        return 1
    print(f'Unknown hook {name}', file=sys.stderr)
    return 64
