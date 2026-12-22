"""Bind a CI job to the standard toolchain and, for promotion, to the reviewed candidate."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from . import toolchains
from .candidate import CandidateError, load_candidate, sha256
from .config import load_config
from .product_root import repository_relative_root
from .providers import execute


def _is_live_history(implementation, revision, live_engine):
    return subprocess.run(['git', 'merge-base', '--is-ancestor', revision, live_engine], cwd=implementation,
                          capture_output=True).returncode == 0


def _verify_candidate(root, config, candidate_directory, live_engine):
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
    # v1 only moves forward along main, so an engine outside this history never reached main. Without
    # this, a candidate could name any commit as its engine and bring its own pins.
    if live_engine and not _is_live_history(implementation, candidate.data['tooling_revision'], live_engine):
        raise CandidateError('Candidate engine is not part of the live engine history')
    # Read the pins from the candidate's own engine. The installed engine may be newer than the candidate.
    if candidate.data.get('toolchains') != json.loads((implementation / 'studio/toolchains.json').read_text()):
        raise CandidateError('Candidate toolchain differs from the pin of the engine that built it')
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


def setup(root, *, candidate_directory=None, validate_only=False, live_engine=None):
    if candidate_directory and validate_only and not live_engine:
        raise CandidateError('Validating a candidate before credentials needs the live engine revision')
    config = load_config(root / 'studio.yaml')
    if candidate_directory:
        _verify_candidate(root, config, candidate_directory, live_engine)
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
    parser.add_argument('--live-engine', help='Revision of the engine this run started with')
    args = parser.parse_args()
    setup(args.source.resolve(), candidate_directory=args.candidate.resolve() if args.candidate else None,
          validate_only=args.validate_only, live_engine=args.live_engine)
