"""Enforce the 500-line limit for authored source and test files before push.

Counts lines from the pushed commit tree rather than the working tree so local
uncommitted edits cannot hide or fabricate violations. Generated directories and
paths marked `linguist-generated` or `linguist-vendored` in Git attributes are
skipped.
"""
from pathlib import Path
import re
import subprocess

MAX_LINES = 500
SOURCE_EXTENSIONS = frozenset({
    '.kt', '.kts', '.java', '.swift', '.m', '.mm', '.h', '.c', '.cc', '.cpp',
    '.rs', '.py', '.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.sh', '.bash',
    '.zsh', '.go', '.cs', '.rb',
})
SKIPPED_DIRS = frozenset({
    'generated', 'build', '.build', 'DerivedData', 'dist', 'node_modules',
    '.gradle', '.turbo', 'vendor',
})
NOT_AUTHORED_ATTRS = ('linguist-generated', 'linguist-vendored')
ATTR_BATCH_SIZE = 100
ZERO_OID = re.compile(r'0+')


def _git_bytes(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True)
    return result.returncode, result.stdout


def _git_lines(root, *args):
    code, output = _git_bytes(root, *args)
    if code != 0:
        return []
    return [line for line in output.decode('utf-8', errors='replace').splitlines() if line]


def _is_candidate_path(path_text):
    path = Path(path_text)
    if path.suffix.lower() not in SOURCE_EXTENSIONS:
        return False
    return not any(part in SKIPPED_DIRS for part in path.parts[:-1])


def _marked_not_authored(root, commit, paths):
    marked = set()
    for start in range(0, len(paths), ATTR_BATCH_SIZE):
        batch = paths[start:start + ATTR_BATCH_SIZE]
        code, output = _git_bytes(
            root, 'check-attr', '--source', commit, '-z', *NOT_AUTHORED_ATTRS, '--', *batch,
        )
        if code != 0:
            code, output = _git_bytes(root, 'check-attr', '-z', *NOT_AUTHORED_ATTRS, '--', *batch)
        if code != 0:
            break
        fields = output.split(b'\0')
        for index in range(0, len(fields) - 2, 3):
            if fields[index + 2] in (b'set', b'true'):
                marked.add(fields[index].decode('utf-8', errors='surrogateescape'))
    return marked


def _blob_line_count(root, commit, path_text):
    code, output = _git_bytes(root, 'cat-file', '-p', f'{commit}:{path_text}')
    if code != 0:
        return 0
    if not output:
        return 0
    newlines = output.count(b'\n')
    return newlines if output.endswith(b'\n') else newlines + 1


def _ref_commits(root, remote, local, published):
    if ZERO_OID.fullmatch(published):
        return _git_lines(root, 'rev-list', local, '--not', f'--remotes={remote}')
    return _git_lines(root, 'rev-list', f'{published}..{local}', '--not', f'--remotes={remote}')


def oversized_in_push(root, remote, updates, max_lines=MAX_LINES):
    """Return `(path, lines)` pairs over `max_lines` for files touched in pushed refs."""
    root = Path(root)
    latest_commit_by_path = {}
    for line in updates.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) != 4:
            continue
        _, local, _, published = parts
        if ZERO_OID.fullmatch(local):
            continue
        commits = _ref_commits(root, remote, local, published)
        for commit in commits:
            touched = _git_lines(root, 'diff-tree', '--root', '--no-commit-id', '--name-only', '-r', '--diff-filter=AM', commit)
            for path_text in touched:
                if _is_candidate_path(path_text) and path_text not in latest_commit_by_path:
                    latest_commit_by_path[path_text] = local

    if not latest_commit_by_path:
        return []

    by_commit = {}
    for path_text, commit in latest_commit_by_path.items():
        by_commit.setdefault(commit, []).append(path_text)

    violations = []
    for commit, paths in by_commit.items():
        ignored = _marked_not_authored(root, commit, sorted(paths))
        for path_text in sorted(paths):
            if path_text in ignored:
                continue
            count = _blob_line_count(root, commit, path_text)
            if count > max_lines:
                violations.append((path_text, count))
    return sorted(violations, key=lambda item: (-item[1], item[0]))


def verify_push(root, remote, updates, max_lines=MAX_LINES):
    """Raise ValueError when any pushed authored source or test file exceeds `max_lines`."""
    violations = oversized_in_push(root, remote, updates, max_lines=max_lines)
    if not violations:
        return 0
    listed = ', '.join(f'{path} ({lines} lines)' for path, lines in violations[:6])
    extra = f' and {len(violations) - 6} more' if len(violations) > 6 else ''
    raise ValueError(f'Authored source and test files must be {max_lines} lines or fewer: {listed}{extra}')
