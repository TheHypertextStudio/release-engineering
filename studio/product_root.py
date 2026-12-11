"""Resolve a product's lifecycle root without following checkout symlinks."""
import argparse
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
def _candidate_error(message):
    from .candidate import CandidateError
    return CandidateError(message)


def validate_product_root(value):
    if not isinstance(value, str) or not value or any(ord(char) < 32 for char in value):
        raise _candidate_error('Product root must be a safe relative path')
    if '\\' in value or PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute():
        raise _candidate_error('Product root must be a safe relative path')
    if value != '.' and (value.startswith('/') or any(part in {'', '.', '..'} for part in value.split('/'))):
        raise _candidate_error('Product root must be a canonical checkout-relative path')
    return value


def resolve_product_root(checkout, value='.'):
    value = validate_product_root(value)
    checkout = Path(checkout).absolute()
    if checkout.is_symlink():
        raise _candidate_error('Product checkout cannot be a symlink')
    root = checkout
    if value != '.':
        for part in value.split('/'):
            root = root / part
            if root.is_symlink():
                raise _candidate_error('Product root cannot traverse a symlink')
    if not root.is_dir():
        raise _candidate_error('Product root is not a directory')
    manifest = root / 'studio.yaml'
    if manifest.is_symlink() or not manifest.is_file():
        raise _candidate_error('Product root requires a regular studio.yaml')
    return root


def repository_relative_root(root):
    root = Path(root).resolve()
    try:
        result = __import__('subprocess').run(
            ['git', 'rev-parse', '--show-toplevel'], cwd=root, check=True,
            capture_output=True, text=True)
        if not isinstance(result.stdout, str):
            return '.'
        top = Path(result.stdout.strip()).resolve()
        relative = root.relative_to(top).as_posix()
    except __import__('subprocess').CalledProcessError:
        # Older unit/integration callers construct temporary configs without a Git checkout.
        return '.'
    except (OSError, TypeError, ValueError) as error:
        raise _candidate_error('Product root must be inside its source repository') from error
    return validate_product_root(relative if relative != '.' else '.')


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('product_root', nargs='?', default='.')
    parser.add_argument('--checkout', type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    value = validate_product_root(args.product_root)
    root = resolve_product_root(args.checkout, value)
    output = os.environ.get('GITHUB_OUTPUT')
    if output:
        with open(output, 'a') as target:
            target.write(f'product_root={value}\nproduct_root_path={root}\n')
    print(root)


if __name__ == '__main__':
    main()
