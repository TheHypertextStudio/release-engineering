"""Format a product with the standard formatter for each language.

    ./run format                 format every file in the repository
    ./run format PATH...         format these files or folders
    ./run format --staged        format what is staged, then restage it (pre-commit)
    ./run format --check [BASE]  fail when files are not formatted: every tracked file,
                                 or what changed since BASE; in GitHub Actions BASE is
                                 the push or pull request's own base
    ./run format --install       install the formatters this repository's files need
    ./run format --post-commit   reapply formatting that `git commit PATH` set aside

Each formatter runs once over all of its files:

    Prettier     JavaScript, TypeScript, JSON, CSS, HTML, Markdown, YAML, GraphQL, Astro
    SwiftFormat  Swift
    ktlint       Kotlin (needs Java)
    Ruff         Python

studio/toolchains.json pins every formatter and its download digest, and studio/lint/
holds every style rule. A product file cannot change either. Files no formatter claims
are left alone, as are lock files, generated sources (the conventional folders and files
in toolchains.py and the `generated` paths studio.yaml declares) and anything
.gitattributes marks `-format`, `linguist-generated` or `linguist-vendored`.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.error import URLError

import yaml

from . import toolchains

FORMATTERS = {
    'prettier': 'js jsx mjs cjs ts tsx mts cts json jsonc json5 css scss less html vue '
                'md markdown mdx yml yaml graphql gql astro',
    'swiftformat': 'swift',
    'ktlint': 'kt kts',
    'ruff': 'py pyi',
}
CLAIMS = {suffix: tool for tool, suffixes in FORMATTERS.items() for suffix in suffixes.split()}
MAX_BYTES = 2 * 1024 * 1024
ARGUMENT_BYTES = 64 * 1024
PENDING = 'hypertext-format-pending.json'


class Blocked(Exception):
    """The files cannot be formatted; the commit must not proceed."""


class Unavailable(Exception):
    """A formatter could not be prepared on this machine."""


def formatter(tool):
    try:
        return toolchains.formatter(tool)
    except (OSError, ValueError, URLError, subprocess.SubprocessError) as error:
        raise Unavailable(str(error) or type(error).__name__) from error


def git(root, *args, stdin=None, env=None):
    result = subprocess.run(['git', '--literal-pathspecs', *args], input=stdin, capture_output=True, env=env, cwd=root)
    if result.returncode:
        raise Blocked('git ' + args[0] + ' failed: ' + result.stderr.decode(errors='replace').strip())
    return result.stdout


def names(output):
    return [os.fsdecode(item) for item in output.split(b'\0') if item]


def claimed(path, generated=()):
    """The formatter for this path, or None for a lock file, generated source or unclaimed file."""
    if toolchains.skipped(path, generated):
        return None
    return CLAIMS.get(Path(path).suffix.lower().lstrip('.'))


def declared_generated(root):
    """The generated paths studio.yaml declares.

    Formatting reads only this one fact, so a commit still formats while another part
    of the declaration is broken; the gate reports that, not the formatter.
    """
    from . import config
    try:
        data = yaml.safe_load((Path(root) / 'studio.yaml').read_text())
        value = data.get('generated', []) if isinstance(data, dict) else []
        config._generated(value)
    except (OSError, yaml.YAMLError, config.ConfigError):
        return ()
    return tuple(value)


def read_index(root):
    entries = {}
    for row in git(root, 'ls-files', '--stage', '-z').split(b'\0'):
        if row:
            meta, path = row.split(b'\t', 1)
            mode, oid, stage = meta.decode().split()
            if stage != '0':
                raise Blocked('Resolve merge conflicts before committing.')
            entries[os.fsdecode(path)] = (mode, oid)
    return entries


def opted_out(root, paths, cached):
    """Paths the repository marks as generated, vendored or not to be formatted."""
    if not paths:
        return set()
    output = git(root, 'check-attr', *(['--cached'] if cached else []), '-z', '--stdin', 'format',
                 'linguist-generated', 'linguist-vendored', stdin=b'\0'.join(map(os.fsencode, paths)) + b'\0')
    fields = output.split(b'\0')
    result = set()
    for path, attribute, value in zip(fields[0::3], fields[1::3], fields[2::3]):
        off = (b'unset', b'false') if attribute == b'format' else (b'set', b'true')
        if value in off:
            result.add(os.fsdecode(path))
    return result


def read_blobs(root, oids):
    """Contents of the blobs small enough to format, read with two Git processes."""
    oids = sorted(set(oids))
    if not oids:
        return {}
    sizes = git(root, 'cat-file', '--batch-check', stdin=''.join(oid + '\n' for oid in oids).encode()).decode().splitlines()
    wanted = [line.split()[0] for line in sizes if int(line.split()[2]) <= MAX_BYTES]
    output = git(root, 'cat-file', '--batch', stdin=''.join(oid + '\n' for oid in wanted).encode())
    blobs, position = {}, 0
    for oid in wanted:
        end = output.index(b'\n', position)
        size = int(output[position:end].split()[2])
        blobs[oid] = output[end + 1:end + 1 + size]
        position = end + 2 + size
    return blobs


def text(data):
    """True for content a formatter can read: nonempty UTF-8 text."""
    if data is None or not data.strip() or b'\0' in data:
        return False
    try:
        data.decode('utf-8')
    except UnicodeDecodeError:
        return False
    return True


def batches(paths):
    """Split paths into argument lists that stay well inside the OS limit."""
    batch, size = [], 0
    for path in paths:
        if batch and size + len(path) + 1 > ARGUMENT_BYTES:
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += len(path) + 1
    if batch:
        yield batch


def ktlint_failures(output):
    """ktlint lists what it cannot fix. Only a file it cannot parse blocks."""
    lines = list(dict.fromkeys(line for line in output.splitlines() if line.strip()))
    unreadable = [line for line in lines if 'Not a valid Kotlin file' in line]
    if unreadable or '(cannot be auto-corrected)' in output:
        return unreadable
    raise Unavailable('ktlint did not run: ' + (lines[0] if lines else 'no output'))


def format_tree(tree, groups):
    """Run each formatter once over its files. Returns (unavailable, failures)."""
    unavailable, failures = [], []
    environment = toolchains.environment()
    for tool, paths in sorted(groups.items()):
        try:
            command = formatter(tool)
            if tool == 'ktlint':
                result = subprocess.run(command, cwd=tree, input='\0'.join(paths), capture_output=True, text=True,
                                        errors='replace', timeout=1800, env=environment)
                if result.returncode:
                    failures += ktlint_failures(result.stdout + result.stderr)
                continue
            for batch in batches(paths):
                result = subprocess.run([*command, *batch], cwd=tree, capture_output=True, text=True, errors='replace',
                                        timeout=1800, env=environment)
                if result.returncode:
                    failures.append((result.stderr or result.stdout).strip())
        except Unavailable as error:
            unavailable.append(tool + ': ' + str(error))
        except OSError as error:
            unavailable.append(tool + ': ' + str(error))
    return unavailable, failures


def format_files(contents, selected):
    """Format `selected` in a private tree built from `contents`; return the changes.

    The private tree holds only the files being formatted, so no configuration a
    product carries can reach a formatter: the style comes from studio/lint/ alone.
    """
    groups = {}
    for path in selected:
        groups.setdefault(claimed(path), []).append(path)
    with tempfile.TemporaryDirectory(prefix='studio-format-') as folder:
        tree = Path(folder)
        for path in selected:
            (tree / path).parent.mkdir(parents=True, exist_ok=True)
            (tree / path).write_bytes(contents[path])
        unavailable, failures = format_tree(tree, groups)
        changed = []
        for path in selected:
            new = (tree / path).read_bytes()
            if new != contents[path]:
                changed.append((path, contents[path], new))
    return unavailable, failures, changed


def replace_file(target, data):
    draft = target.with_name('.' + target.name + '.formatting')
    draft.write_bytes(data)
    draft.chmod(target.stat().st_mode & 0o777)
    os.replace(draft, target)


def sync_worktree(root, path, old, new):
    """Bring the working file along. Returns False when unstaged edits overlap."""
    target = root / path
    if target.is_symlink() or not target.is_file():
        return True
    work = target.read_bytes()
    if work == new:
        return True
    if work == old:
        result = new
    elif work.replace(b'\r\n', b'\n') == old:
        result = new.replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
    else:  # partially staged: carry only the formatting change into the working file
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / name for name in ('work', 'base', 'new')]
            for file, data in zip(files, (work, old, new)):
                file.write_bytes(data)
            merged = subprocess.run(['git', 'merge-file', '-p', *map(str, files)], capture_output=True)
        if merged.returncode:
            return False
        result = merged.stdout
    replace_file(target, result)
    return True


def pending_file(root):
    return Path(os.fsdecode(git(root, 'rev-parse', '--absolute-git-dir')).strip()) / PENDING


def alternate_index(root):
    """True for `git commit <paths>`, whose hook sees a temporary index."""
    selected = os.environ.get('GIT_INDEX_FILE')
    if not selected:
        return False
    env = {key: value for key, value in os.environ.items() if key != 'GIT_INDEX_FILE'}
    real = Path(os.fsdecode(git(root, 'rev-parse', '--git-path', 'index', env=env)).strip())
    real = (root / real).resolve()
    return (root / selected).resolve() not in (real, real.with_name(real.name + '.lock'))


def working_files(root, paths):
    """Tracked and new files in the working tree, optionally under `paths`."""
    listing = ['ls-files', '-z', '--cached', '--others', '--exclude-standard']
    everything = names(git(root, *listing))
    if not paths:
        return everything, everything
    chosen = set(names(git(root, *listing, '--full-name', '--', *paths)))
    return everything, [path for path in everything if path in chosen]


def regular(path):
    """A working file small enough to format, and not a link."""
    return path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES


def _fix_selection(root, paths):
    generated = declared_generated(root)
    everything, selected = working_files(root, paths)
    selected = [path for path in selected if regular(root / path) and claimed(path, generated)
                and not toolchains.is_generated_docs(path, lambda sibling: (root / sibling).is_file())]
    selected = [path for path in selected if path not in opted_out(root, selected, cached=False)]
    return selected, {path: (root / path).read_bytes() for path in selected}


def _index_selection(root, mode, base, index):
    generated = declared_generated(root)
    if mode == 'staged':
        pending_file(root).unlink(missing_ok=True)
        selected = names(git(root, 'diff', '--cached', '--name-only', '--no-renames', '-z', '--diff-filter=ACMT'))
    elif base:
        selected = names(git(root, 'diff', '--name-only', '--no-renames', '-z', '--diff-filter=ACMT', base, 'HEAD'))
    else:
        selected = list(index)

    def tracked_file(path):
        return index.get(path, ('',))[0] in ('100644', '100755')

    selected = [path for path in selected if tracked_file(path) and claimed(path, generated)
                and not toolchains.is_generated_docs(path, tracked_file)]
    selected = [path for path in selected if path not in opted_out(root, selected, cached=True)]
    if mode == 'check':
        # The check reads the bytes ./run format writes, so a file passes as soon as it is formatted,
        # whether or not anyone has staged it. In CI the working files are the commit itself.
        return selected, {path: (root / path).read_bytes() for path in selected if regular(root / path)}
    blobs = read_blobs(root, (index[path][1] for path in selected))
    return selected, {path: blobs[index[path][1]] for path in selected if index[path][1] in blobs}


def run(root, mode, base=None, paths=()):
    root = Path(os.fsdecode(git(root, 'rev-parse', '--show-toplevel')).strip())
    index = None
    if mode == 'fix':
        # Paths come from the caller's directory, which ./run leaves unchanged.
        paths = [os.path.relpath(Path(path).resolve(), root) for path in paths]
        selected, contents = _fix_selection(root, paths)
    else:
        index = read_index(root)
        selected, contents = _index_selection(root, mode, base, index)
    selected = [path for path in selected if text(contents.get(path))]
    if not selected:
        return 0
    unavailable, failures, changed = format_files(contents, selected)
    for problem in unavailable:
        print(('Formatting skipped, ' if mode == 'staged' else 'Not formatted, ') + problem + '.', file=sys.stderr)
    if failures:
        raise Blocked('These files could not be formatted:\n' + '\n'.join(failures))
    if mode == 'check':
        if changed:
            print('Not formatted:', file=sys.stderr)
            for path, _, _ in changed:
                print('  ' + path, file=sys.stderr)
            print('Fix with: ./run format', file=sys.stderr)
        return 2 if unavailable else 1 if changed else 0
    if mode == 'fix':
        for path, _, new in changed:
            replace_file(root / path, new)
        if changed:
            print(f'Formatted {len(changed)} file(s).')
        return 2 if unavailable else 0
    if changed:
        _restage(root, index, changed)
    return 0


def _restage(root, index, changed):
    rows, record = [], []
    for path, _, new in changed:
        oid = git(root, 'hash-object', '-w', '--no-filters', '--stdin', stdin=new).decode().strip()
        mode = index[path][0]
        rows.append(mode.encode() + b' ' + oid.encode() + b'\t' + os.fsencode(path))
        record.append([mode, index[path][1], oid, path])
    if alternate_index(root):
        pending_file(root).write_text(json.dumps(record))
    git(root, 'update-index', '-z', '--index-info', stdin=b'\0'.join(rows) + b'\0')
    kept = [path for path, old, new in changed if not sync_worktree(root, path, old, new)]
    print(f'Formatted {len(changed)} file(s).')
    for path in kept:
        print('Left your unstaged edits untouched: ' + path)


def install(root):
    """Prepare the formatter for every kind of tracked file, so one tool cache serves every change here."""
    root = Path(os.fsdecode(git(root, 'rev-parse', '--show-toplevel')).strip())
    generated = declared_generated(root)
    for tool in sorted({claimed(path, generated) for path in read_index(root)} - {None}):
        try:
            formatter(tool)
        except Unavailable as error:
            print(f'Not installed, {tool}: {error}.', file=sys.stderr)
            return 2
    return 0


def post_commit(root):
    """`git commit <paths>` restores its own index afterwards; reapply the formatting."""
    file = pending_file(root)
    if not file.is_file():
        return 0
    record = json.loads(file.read_text())
    file.unlink()
    index = read_index(root)
    rows = [mode.encode() + b' ' + new.encode() + b'\t' + os.fsencode(path)
            for mode, old, new, path in record if index.get(path) == (mode, old)]
    if rows:
        git(root, 'update-index', '-z', '--index-info', stdin=b'\0'.join(rows) + b'\0')
    return 0


def ci_base(root):
    """In GitHub Actions, the commit a push or pull request is compared against."""
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        return None
    from .commits import ci_range
    base = ci_range()[0]
    return os.fsdecode(git(root, 'rev-parse', '--verify', '--quiet', base + '^{commit}')).strip() if base else None


def main(arguments, root=None):
    root = Path(root or Path.cwd())
    option = arguments[0] if arguments else ''
    try:
        if option == '--post-commit' and len(arguments) == 1:
            return post_commit(root)
        if option == '--install' and len(arguments) == 1:
            return install(root)
        if option == '--staged' and len(arguments) == 1:
            return run(root, 'staged')
        if option == '--check' and len(arguments) <= 2:
            return run(root, 'check', arguments[1] if arguments[1:] else ci_base(root))
        if option in ('-h', '--help'):
            print(__doc__.strip())
            return 0
        paths = arguments[1:] if option == '--' else arguments
        if option == '--' or not any(argument.startswith('-') for argument in arguments):
            return run(root, 'fix', paths=paths)
    except Blocked as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:  # a fault in this tool must not block a commit
        print('Formatting skipped, internal error: ' + repr(error), file=sys.stderr)
        return 0 if option in ('--staged', '--post-commit') else 2
    print(__doc__.strip(), file=sys.stderr)
    return 64
