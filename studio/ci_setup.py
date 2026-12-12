"""Bind a CI job to the standard toolchain and, for promotion, to the reviewed candidate."""
import argparse
import os
from pathlib import Path
import tempfile

from . import toolchains
from .candidate import CandidateError, load_candidate, sha256
from .config import load_config
from .product_root import repository_relative_root
from .providers import execute


def _verify_candidate(root, config, candidate_directory):
    candidate = load_candidate(candidate_directory / 'candidate.json')
    if sha256(root / 'studio.yaml') != sha256(candidate_directory / 'studio.yaml'):
        raise CandidateError('Candidate source policy does not match the reviewed policy')
    if candidate.data.get('product_root', '.') != repository_relative_root(root):
        raise CandidateError('Candidate product root does not match the checked out source')
    if execute(['git', 'rev-parse', 'HEAD'], cwd=root, capture=True) != candidate.data['source_sha']:
        raise CandidateError('Promotion source checkout differs from the candidate')
    implementation = Path(os.environ['STUDIO_ENGINE_ROOT']).resolve()
    if execute(['git', 'rev-parse', 'HEAD'], cwd=implementation, capture=True) != candidate.data['tooling_revision']:
        raise CandidateError('Promotion must execute the candidate tooling revision')
    if candidate.data.get('toolchains') != toolchains.load():
        raise CandidateError('Candidate toolchain differs from the pin of the engine that promotes it')
    return candidate


def sign_in_to_packages():
    # pnpm reads only its user config for registry tokens, so every job that installs
    # packages needs this file, not just the token in its environment.
    if not os.environ.get('NODE_AUTH_TOKEN'):
        return
    path = Path(os.environ.get('RUNNER_TEMP', tempfile.gettempdir())) / 'studio-npmrc'
    path.write_text('//npm.pkg.github.com/:_authToken=${NODE_AUTH_TOKEN}\n')
    path.chmod(0o600)
    os.environ['NPM_CONFIG_USERCONFIG'] = str(path)
    if os.environ.get('GITHUB_ENV'):
        with open(os.environ['GITHUB_ENV'], 'a') as target:
            target.write(f'NPM_CONFIG_USERCONFIG={path}\n')


def setup(root, *, candidate_directory=None, validate_only=False):
    config = load_config(root / 'studio.yaml')
    if candidate_directory:
        _verify_candidate(root, config, candidate_directory)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as target:
            target.writelines(f'{key}={value}\n' for key, value in toolchains.github_outputs().items())
    if validate_only:
        return config
    sign_in_to_packages()
    toolchains.ensure({component['kind'] for component in config.components})
    return config


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--candidate', type=Path)
    parser.add_argument('--source', type=Path, default=Path.cwd())
    parser.add_argument('--validate-only', action='store_true')
    args = parser.parse_args()
    setup(args.source.resolve(), candidate_directory=args.candidate.resolve() if args.candidate else None,
          validate_only=args.validate_only)
