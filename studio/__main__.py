"""The product lifecycle command line."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from .candidate import CandidateError, PromotionJournal, load_candidate, validate_promotion
from .config import ConfigError, load_config
from .lifecycle import run


def parser():
    result = argparse.ArgumentParser(prog='studio')
    result.add_argument('--root', type=Path, default=Path.cwd())
    result.add_argument('--config', type=Path, default=Path('studio.yaml'))
    commands = result.add_subparsers(dest='command', required=True)
    for name in ('setup', 'doctor', 'dev', 'check', 'build', 'connected', 'acceptance'):
        command = commands.add_parser(name)
        command.add_argument('--component')
        if name == 'connected':
            command.add_argument('--variant', help='A variant the component declares under emulator.variants')
            command.add_argument('--device', help='A Gradle Managed Device or group under emulator.managed_devices')
            command.add_argument('--shard', help='One instrumentation shard, such as 1/3')
            command.add_argument('--test-class', help='Instrumentation test class filter')
            command.add_argument('--build-only', action='store_true',
                                 help='Assemble the app and androidTest APKs without launching tests')
    shots = commands.add_parser('screenshots', help='Run the Compose Preview screenshot tests a component splits across lanes')
    shots.add_argument('--component', required=True)
    shots.add_argument('--shard', help='One part of the tests, such as 1/3; every test without it')
    shots.add_argument('--record', action='store_true', help='Re-record screenshot references instead of validating them')
    record = commands.add_parser('baseline-profile', help="Record each Play app's Baseline Profile on the standard device")
    record.add_argument('--component')
    conform = commands.add_parser('conform', help='Run the conformance gate alone')
    conform.add_argument('--fix', action='store_true', help='First rewrite run and studio.yml from the standard templates')
    # These pass their own arguments through; each module documents its usage.
    commands.add_parser('format', help='Format files with the standard formatters', add_help=False)
    commands.add_parser('commits', help='Check a range of commits against the commit policy', add_help=False)
    commands.add_parser('land', help='Rebase the current branch onto main and merge its pull request', add_help=False)
    commands.add_parser('hook', help='Run one standard Git hook (installed by setup)', add_help=False)
    install = commands.add_parser('installer', help='Install the candidate DMG on this Mac and verify it')
    install.add_argument('--candidate', type=Path, required=True)
    commands.add_parser('health', help='Probe production and keep one issue per failing component')
    provision = commands.add_parser('provision')
    provision.add_argument('mode', choices=('plan', 'apply'))
    provision.add_argument('--env', required=True)
    release = commands.add_parser('release')
    release.add_argument('mode', choices=('inspect', 'promote', 'tracks', 'bundle'))
    release.add_argument('--candidate')
    release.add_argument('--evidence', type=Path)
    release.add_argument('--manifest-sha256')
    release.add_argument('--track', choices=('alpha', 'beta', 'production'), default='production')
    release.add_argument('--rollout', type=float)
    release.add_argument('--component')
    release.add_argument('--version')
    release.add_argument('--output', type=Path)
    release.add_argument('--keystore', type=Path)
    release.add_argument('--alias')
    release.add_argument('--check-text', action='store_true',
                         help="With tracks: fail when an app Play serves differs in text from its candidate's bundle")
    return result


PASSTHROUGH = {'format', 'commits', 'hook', 'land'}


def main(argv=None):
    arguments, extra = parser().parse_known_args(argv)
    if extra and arguments.command not in PASSTHROUGH:
        parser().error('unrecognized arguments: ' + ' '.join(extra))
    try:
        root = arguments.root.resolve()
        path = arguments.config if arguments.config.is_absolute() else root / arguments.config
        if arguments.command == 'format':
            from .formatting import main as format_main
            return format_main(extra, root=root)
        if arguments.command == 'hook':
            from .hooks import run as hook
            if not extra:
                raise ValueError('Name the hook to run')
            return hook(root, extra[0], extra[1:], lambda: load_config(path))
        config = load_config(path)
        if arguments.command == 'land':
            from .land import main as land_main
            return land_main(config, extra)
        if arguments.command == 'commits':
            from .commits import main as commits_main
            return commits_main(config, extra)
        if arguments.command == 'release':
            if arguments.mode == 'tracks':
                from .ci import play_tracks
                tracks_output = play_tracks(config)
                from . import summary
                summary.append_step_summary(summary.render_summary(config, stage='tracks', tracks=tracks_output))
                print(json.dumps(tracks_output, indent=2))
                if not arguments.check_text:
                    return 0
                from .ci import play_text_report
                report = play_text_report(config, tracks_output)
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return 1 if any(item['changed'] for item in report['checked']) else 0
            if arguments.mode == 'bundle':
                from .play import build_local_bundle
                result = build_local_bundle(
                    config,
                    component_id=arguments.component,
                    version=arguments.version,
                    output=arguments.output,
                    keystore=arguments.keystore,
                    alias=arguments.alias,
                )
                print(json.dumps(result, indent=2))
                return 0
            if not arguments.candidate:
                raise CandidateError('Candidate id or manifest path is required')
            if __import__('re').fullmatch(r'[1-9][0-9]*-[1-9][0-9]*',arguments.candidate):
                from .ci import download
                directory=root/'.studio'/'inspect'/arguments.candidate
                if not (directory/'candidate.json').exists(): download(config['repository'],arguments.candidate,directory)
                candidate_path=directory/'candidate.json'
            else:
                path=Path(arguments.candidate)
                candidate_path=path if path.is_absolute() else root/path
            candidate = load_candidate(candidate_path, expected_product=config.product, expected_repository=config['repository'], expected_digest=arguments.manifest_sha256)
            if arguments.mode == 'inspect':
                print(json.dumps({'manifest_sha256': candidate.digest, **candidate.data}, indent=2))
                return 0
            if config['repository'] != config['owner_repository']:
                raise CandidateError('Promotion must run from the owner repository')
            if not arguments.evidence:
                raise CandidateError('Promotion requires --evidence bound to the candidate digest')
            if arguments.rollout is not None and not 0 < arguments.rollout <= 1:
                raise CandidateError('Play rollout fraction must be between 0 and 1')
            evidence_path = arguments.evidence if arguments.evidence.is_absolute() else root / arguments.evidence
            review = json.loads(evidence_path.read_text())
            validate_promotion(candidate, config, review)
            # The evidence binds the manifest digest, which promotion re-verifies against the downloaded candidate.
            command = ['gh', 'workflow', 'run', 'studio.yml', '--repo', config['owner_repository'], '-f', 'action=promote', '-f', f'promote={candidate.data["id"]}', '-f', f'evidence={evidence_path.read_text()}', '-f', f'track={arguments.track}']
            if arguments.rollout is not None:
                command += ['-f', f'rollout={arguments.rollout}']
            def dispatch():
                subprocess.run(command, cwd=root, check=True)
                return {'state': 'completed', 'dispatched': True}
            dispatch()
            payload = {'candidate_id': candidate.data['id'], 'manifest_sha256': candidate.digest, 'track': arguments.track, 'status': 'dispatched'}
            if arguments.rollout is not None:
                payload['rollout'] = arguments.rollout
            print(json.dumps(payload))
            return 0
        if arguments.command == 'conform':
            from .conformance import check, write_canonical_files
            if arguments.fix:
                for relative in write_canonical_files(root):
                    print(f'Wrote the standard {relative}', file=sys.stderr)
            print(json.dumps(check(config)))
            return 0
        if arguments.command == 'installer':
            from .installer import accept
            print(json.dumps(accept(config, arguments.candidate.resolve())))
            return 0
        if arguments.command == 'health':
            from .health import check
            result = check(config)
            print(json.dumps(result))
            return 1 if result['failing'] else 0
        target = {key: getattr(arguments, key) for key in ('variant', 'device', 'build_only', 'shard', 'test_class', 'record')
                  if getattr(arguments, key, None)}
        result = run(config, arguments.command, component=getattr(arguments, 'component', None), env=getattr(arguments, 'env', None), apply=getattr(arguments, 'mode', None) == 'apply', target=target)
        if arguments.command == 'doctor':
            print(json.dumps(result, indent=2))
            return 0 if all(result.values()) else 1
        return 0
    except (CandidateError, ConfigError, RuntimeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f'studio: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
