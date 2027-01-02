"""GitHub-owned candidate provenance and promotion orchestration."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from .candidate import CandidateError, PromotionJournal, load_candidate, sha256, validate_promotion, write_candidate
from . import toolchains
from .config import XCODE, load_config, packaged
from .lifecycle import image_build_command, inputs, run
from .providers import deploy_cloud_run, deploy_worker, publish_npm, execute, probe, upload_asset, worker_plan, verify_download
from .product_root import repository_relative_root, validate_product_root
from .versioning import version_from_git
from . import direct, workers


def api(route, *, method=None, payload=None):
    command = ['gh', 'api', route]
    if method:
        command += ['--method', method]
    if payload is not None:
        command += ['--input', '-']
    result = subprocess.run(command, input=json.dumps(payload) if payload is not None else None,
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout) if result.stdout.strip() else None


def verify_run(manifest, record, default_branch, *, attempt=None):
    expected = {'id': manifest['workflow_run_id'], 'run_attempt': attempt or manifest['workflow_run_attempt'],
                'head_sha': manifest['source_sha'], 'head_branch': default_branch,
                'event': manifest.get('trigger_event','push'), 'conclusion': 'success', 'path': '.github/workflows/studio.yml'}
    if expected['event'] not in {'push','repository_dispatch'} or any(record.get(key) != value for key, value in expected.items()) or record.get('repository', {}).get('full_name') != manifest['repository']:
        raise CandidateError('Candidate did not originate in a successful default-branch candidate run')


CANDIDATE_JOB = 'studio / Candidate'


def _candidate_job(run, attempt):
    """What identifies one execution of the candidate job. GitHub gives a carried-over job a new id only."""
    jobs = [job for job in api(f'{run}/attempts/{attempt}/jobs?per_page=100')['jobs'] if job['name'] == CANDIDATE_JOB]
    if len(jobs) != 1 or jobs[0]['conclusion'] != 'success' or not jobs[0]['started_at'] or not jobs[0]['runner_id']:
        return None
    return tuple(jobs[0][key] for key in ('started_at', 'completed_at', 'runner_id', 'runner_name'))


def verify_hosted(candidate):
    repository = candidate.data['repository']
    metadata = api(f'repos/{repository}')
    run = f'repos/{repository}/actions/runs/{candidate.data["workflow_run_id"]}'
    built = candidate.data['workflow_run_attempt']
    record = api(f'{run}/attempts/{built}')
    attempt = built
    if record.get('conclusion') != 'success':
        # GitHub drops jobs when it has no machine for them, and a rerun of only those jobs is a new
        # attempt. That attempt vouches for the candidate when every job passed and it carried over
        # the job that built these bytes instead of building others.
        latest = api(run)
        if latest.get('run_attempt', 0) > built and latest.get('conclusion') == 'success':
            job = _candidate_job(run, built)
            if job is not None and job == _candidate_job(run, latest['run_attempt']):
                record, attempt = latest, latest['run_attempt']
    verify_run(candidate.data, record, metadata['default_branch'], attempt=attempt)


def promotion_order(components, host=None):
    rank = {'cloud-run':0, 'cloudflare-worker':0, 'swiftpm':1, 'pnpm':1, 'gradle':1, 'macos':2, 'ios':2, 'static-site':3}
    # The update host serves the feed, so it deploys only after the app's release exists.
    return sorted(components, key=lambda component: (component['id'] == host, rank[component['kind']]))


BUILD_TAG = 'refs/tags/build/'


def _pages(route):
    """Every item of a paginated GitHub list route, 100 at a time."""
    page = 1
    while True:
        items = api(f'{route}{"&" if "?" in route else "?"}per_page=100&page={page}') or []
        yield from items
        if len(items) < 100:
            return
        page += 1


def used_build_numbers(repository):
    """Build numbers this repository's candidates already claimed or released.

    Each candidate claims its number with a build/<number> tag. Promotion and production records also carry
    the build numbers of candidates that predate the tags."""
    numbers = set()
    for ref in _pages(f'repos/{repository}/git/matching-refs/tags/build/'):
        name = ref['ref'].removeprefix(BUILD_TAG)
        if name.isdigit():
            numbers.add(int(name))
    for release in _pages(f'repos/{repository}/releases'):
        if not release['tag_name'].startswith(('promotion-', 'production-')):
            continue
        try:
            number = json.loads(release['body']).get('build_number')
        except (ValueError, TypeError, AttributeError):
            continue
        if type(number) is int:
            numbers.add(number)
    return numbers


def claim_build_number(config, source_sha, *, version=None, store_client=None):
    """Claim the candidate's build number: one above every build number the product already used.

    Apple build numbers (CFBundleVersion, the Sparkle feed and App Store Connect) and candidate ordering read
    this number. App Store Connect's own builds count too, since TestFlight refuses a build number it holds.
    Candidate runs of one repository queue one at a time, so the build/<number> tag records the claim rather
    than racing for it. When version is provided, an annotated tag records studio-version so later candidates
    advance SemVer monotonically before first production promotion. A rerun claims the next number."""
    numbers = used_build_numbers(config['repository'])
    stores = [item for item in delivered(config.components) if item.get('distribution') == 'app-store']
    if stores:
        from . import store
        client = store_client or store.AppStoreClient()
        for component in stores:
            numbers |= store.build_numbers(component, client=client)
    number = max(numbers, default=0) + 1
    target_sha = source_sha
    if version is not None:
        tag_object = api(
            f'repos/{config["repository"]}/git/tags',
            method='POST',
            payload={
                'tag': f'build/{number}',
                'message': f'studio-version: {version}\n',
                'object': source_sha,
                'type': 'commit',
            },
        )
        if not isinstance(tag_object, dict) or not tag_object.get('sha'):
            raise CandidateError(f'Failed to create annotated candidate tag build/{number}')
        target_sha = tag_object['sha']
    api(f'repos/{config["repository"]}/git/refs', method='POST',
        payload={'ref': f'{BUILD_TAG}{number}', 'sha': target_sha})
    return number


def assert_current_authorization(candidate, records):
    current = [record for record in records if record.get('candidate_id') == candidate.data['id']]
    if len(current) != 1 or current[0].get('manifest_sha256') != candidate.digest or current[0].get('authorization') != 'authorized':
        raise CandidateError('Candidate authorization is absent, revoked, or replaced')
    if any(record.get('build_number',0) > candidate.data['build_number'] for record in records):
        raise CandidateError('A newer approved candidate supersedes this candidate')
    return True


def authorizations(repository):
    records = []
    for release in api(f'repos/{repository}/releases?per_page=100'):
        if release['tag_name'].startswith('promotion-'):
            try:
                records.append(json.loads(release['body']))
            except (ValueError,TypeError):
                raise CandidateError('Product promotion history contains an invalid authorization') from None
    return records


def production_baseline(repository):
    delivered=[]
    for release in api(f'repos/{repository}/releases?per_page=100'):
        if not release['tag_name'].startswith('production-'): continue
        record=json.loads(release['body'])
        operations=record.get('operations',{})
        if record.get('state')=='completed' or any(value.get('state')=='completed' for name,value in operations.items() if name.endswith((':direct',':store-release'))):
            delivered.append(record)
    return max(delivered,key=lambda record:record['build_number']) if delivered else None


def delivered(components):
    """Components that leave the candidate. A held component still builds and records its artifact."""
    return [item for item in components if packaged(item) and not item.get('hold')]


def require_completed(result):
    if not isinstance(result,dict) or result.get('state') != 'completed':
        raise CandidateError('A prerequisite operation did not complete')
    return result


def artifact(path, output, component, channel, **metadata):
    path = Path(path)
    return {'component': component, 'channel': channel, 'path': path.relative_to(output).as_posix(),
            'sha256': sha256(path), 'size': path.stat().st_size, **metadata}


def pack_tree(source, target):
    source = Path(source).resolve()
    if not source.is_dir():
        raise CandidateError(f'Native build output is missing: {source.name}')
    with zipfile.ZipFile(target, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob('*')):
            if path.is_symlink() and not path.resolve().is_relative_to(source):
                raise CandidateError('Build output symlink leaves the artifact')
            if path.is_file():
                archive.write(path, path.relative_to(source))
    if not zipfile.ZipFile(target).namelist():
        raise CandidateError('Native build output is empty')


def unpack(source, target):
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(source) as archive:
        for info in archive.infolist():
            if not (target / info.filename).resolve().is_relative_to(target) or (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise CandidateError('Artifact contains a path escape or symlink')
        archive.extractall(target)


def _check_names(config):
    """Each component's kind-derived checks pass or fail together under its id."""
    return [component['id'] for component in config.components]


def _engine_revision(tooling_revision):
    if not isinstance(tooling_revision, str) or not re.fullmatch('[0-9a-f]{40}', tooling_revision):
        raise CandidateError('Candidates record the full commit of the engine that built them')
    engine = os.environ.get('STUDIO_ENGINE_ROOT')
    if not engine or execute(['git','rev-parse','HEAD'], cwd=engine, capture=True) != tooling_revision:
        raise CandidateError('Candidate tooling revision must be the engine commit running this job')
    return tooling_revision


def create(config, output, tooling_revision):
    if os.environ.get('GITHUB_EVENT_NAME') not in {'push','repository_dispatch'} or os.environ.get('GITHUB_REF') != f'refs/heads/{api("repos/" + config["repository"])["default_branch"]}':
        raise CandidateError('Candidates require a push to the default branch')
    if os.environ.get('GITHUB_REPOSITORY') != config['repository']:
        raise CandidateError('Candidate declaration belongs to another repository')
    _engine_revision(tooling_revision)
    source_sha = execute(['git','rev-parse','HEAD'], cwd=config.root, capture=True)
    if source_sha != os.environ.get('GITHUB_SHA'):
        raise CandidateError('Candidate checkout differs from the push revision')
    execute(['git','diff','--exit-code','HEAD','--'],cwd=config.root,capture=True)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    # Non-packaged privileged components already ran in their dedicated hosted lane, so Candidate
    # skips re-running them and can fail over to rootless studio-macos when GitHub drops xcode-27.
    privileged_unpackaged = {
        item['id'] for item in config.components if item.get('privileged') and not packaged(item)
    }
    run(config, 'check', exclude=privileged_unpackaged)
    version = version_from_git(config.root, config['release'].get('next_version'),previous=production_baseline(config['repository']))
    number = claim_build_number(config, source_sha, version=version)
    # Every build command below inherits these, so a service can name its own build in a crash report.
    os.environ.update(STUDIO_VERSION=version, STUDIO_BUILD=str(number))
    identifier = f'{os.environ["GITHUB_RUN_ID"]}-{os.environ["GITHUB_RUN_ATTEMPT"]}'
    from . import bindings
    resolved,files=bindings.snapshot(config,output,source_sha,api)
    artifacts=[artifact(path,output,'_bindings','policy') for path in files]
    if any(item['kind']=='macos' and item.get('distribution')=='direct' for item in config.components):
        update_host=direct.host(config)
        if not update_host and not config['release'].get('hosting',{}).get('bucket'):
            raise CandidateError('Direct distribution needs release.macos.sparkle.host, the Workers component that serves its feed')
        if update_host and not any(item['id']==update_host and item.get('distribution')=='workers' for item in config.components):
            raise CandidateError('release.macos.sparkle.host must name a component with distribution: workers')
    notes=direct.release_notes(config.root,version)
    if notes:
        # Promotion publishes the notes reviewed with these bytes, never a newer branch's.
        shutil.copyfile(notes,output/'release-notes.md')
        artifacts.append(artifact(output/'release-notes.md',output,'_policy','release-notes'))
    play_codes = {}
    if any(item.get('distribution') == 'play' and packaged(item) for item in resolved):
        from . import play
        play_codes = play.candidate_version_codes([item for item in resolved if packaged(item)])
    for component in resolved:
        kind = component['kind']
        directory = output / component['id']
        directory.mkdir()
        if not packaged(component):
            continue
        if kind in XCODE:
            from . import macos, store
            for channel in [component['distribution']]:
                adapter = macos if channel == 'direct' else store
                prepared=config
                if channel=='direct':
                    import copy
                    from .config import Config
                    policy=copy.deepcopy(config.data)
                    sparkle=policy['release']['macos']['sparkle']
                    sparkle['download_url']=(sparkle.get('download_url') or direct.download_url(config,version)).replace('{candidate_id}',identifier)
                    prepared=Config(config.root,policy)
                paths = adapter.prepare(prepared, component, directory / channel, version, number, channel)
                artifacts += [artifact(path, output, component['id'], channel) for path in paths]
        elif kind == 'cloud-run':
            build = component['build']
            tag = f'{build["image_repository"]}:candidate-{identifier}'
            execute(image_build_command(component, tag=tag, labels={'org.opencontainers.image.revision': source_sha}),
                    cwd=config.root / component['path'])
            execute(['docker','push',tag])
            digest = execute(['docker','inspect','--format={{index .RepoDigests 0}}',tag], capture=True)
            descriptor = directory / 'image.json'
            descriptor.write_text(json.dumps({'image':digest, 'source_sha':source_sha}))
            artifacts.append(artifact(descriptor, output, component['id'], 'service', image=digest,
                                      revision=f'{component["deploy"]["environments"]["production"]["service"]}-{identifier}',source_sha=source_sha))
        elif kind == 'gradle':
            with inputs(component):
                artifacts += _gradle_candidate(config, component, directory, output, version, play_codes.get(component['id']))
        elif workers.derived(config.root, component):
            artifacts += _worker_candidate(config, component, directory, output, source_sha)
        else:
            run(config, 'build', component=component['id'])
            source = config.root / component['path'] / component['build']['output']
            for relative in component['build'].get('include',[]):
                origin = (config.root / component['path'] / relative).resolve()
                if Path(relative).is_absolute() or not origin.is_relative_to(config.root) or '..' in Path(relative).parts:
                    raise CandidateError('Build inputs must stay inside the product repository')
                destination = source / relative
                if origin.is_dir():
                    shutil.copytree(origin,destination,dirs_exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(origin,destination)
            target = directory / 'build.zip'
            pack_tree(source, target)
            artifacts.append(artifact(target, output, component['id'], 'web' if kind == 'static-site' else 'service',
                                      entrypoint=component.get('deploy', {}).get('entrypoint'), source_sha=source_sha))
        if component.get('deploy',{}).get('config'):
            relative = Path(component['path']) / component['deploy']['config']
            binding = output / relative
            if not binding.resolve().is_relative_to(output):
                raise CandidateError('Provider bindings must stay inside the candidate')
            binding.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(config.root / relative,binding)
            artifacts.append(artifact(binding,output,'_bindings','policy'))
    # Preserve the declared policy with the bytes being reviewed. Promotion cannot read a newer branch.
    snapshot = output / 'studio.yaml'
    shutil.copyfile(config.root / 'studio.yaml', snapshot)
    artifacts.append(artifact(snapshot, output, '_policy', 'policy'))
    prerequisites = {'tooling-revision':'passed'}
    compatibility = {}
    for dependency in config['release'].get('dependencies', []):
        reference = ready_dependency(dependency, output)
        artifacts += reference['artifacts']
        compatibility[dependency['id']] = {'status':'passed', 'manifest_sha256':reference['manifest_sha256']}
    data = {'schema':1, 'id':identifier, 'product':config.product, 'repository':config['repository'],
            'product_root':repository_relative_root(config.root),
            'source_sha':source_sha, 'trigger_event':os.environ['GITHUB_EVENT_NAME'], 'workflow_run_id':int(os.environ['GITHUB_RUN_ID']),
            'workflow_run_attempt':int(os.environ['GITHUB_RUN_ATTEMPT']), 'version':version,
            'build_number':number, 'tooling_revision':tooling_revision, 'toolchains':toolchains.load(),
            'artifacts':artifacts, 'checks':{name:'passed' for name in _check_names(config)},
            'prerequisites':prerequisites, 'compatibility':compatibility}
    execute(['git','diff','--exit-code','HEAD','--'],cwd=config.root,capture=True)
    candidate = write_candidate(output / 'candidate.json', data)
    # Staging consumes the candidate's immutable files. It never receives production identities.
    discovered_links = {}
    for component in delivered(config.components):
        if component.get('distribution') in {'cloud-run','workers'}:
            promote_component(config, candidate, component, 'staging')
        elif component.get('distribution') == 'play':
            play_result = _play_beta(candidate, component)
            if isinstance(play_result, dict) and play_result.get('internal_app_sharing_url'):
                discovered_links[component['id']] = {
                    'internal_app_sharing_url': play_result['internal_app_sharing_url'],
                }
    tf_results = testflight(config, candidate)
    for comp_id, tf_result in tf_results.items():
        if isinstance(tf_result, dict) and tf_result.get('testflight_url'):
            discovered_links.setdefault(comp_id, {})['testflight_url'] = tf_result['testflight_url']
    if discovered_links:
        from . import summary
        summary.save_discovered_links(output, discovered_links)
    write_review(candidate, output, config=config, discovered_links=discovered_links)
    return candidate


def _worker_candidate(config, component, directory, output, source_sha):
    """Build each environment's Worker output once; promotion deploys these files as they are."""
    configuration = workers.config_path(config.root, component)
    kind = workers.flavor(configuration)
    metadata = {'flavor': kind, 'source_sha': source_sha}
    if kind == 'wrangler':
        binding = directory / configuration.name
        shutil.copyfile(configuration, binding)
        metadata['config'] = binding.relative_to(output).as_posix()
    entries = []
    images = {}
    for environment in workers.ENVIRONMENTS:
        for command, cwd in workers.build_steps(config.root, component, environment):
            execute(command, cwd=cwd)
        workers.stage_assets(config.root, component, environment)
        if kind == 'wrangler':
            images[environment] = workers.container_images(config.root, component, environment, source_sha, runner=execute)
        else:
            workers.push_built_images(config.root, component, environment, source_sha, runner=execute)
        target = directory / f'{environment}.zip'
        pack_tree(workers.output_directory(config.root, component, environment), target)
        entries.append(artifact(target, output, component['id'], environment, **metadata))
    if kind == 'wrangler':
        workers.pin_images(binding, images)
    if component.get('migrations'):
        # Promotion applies exactly the migrations that were reviewed with this output.
        target = directory / 'migrations.zip'
        pack_tree(config.root / component['path'] / component['migrations']['directory'], target)
        entries.append(artifact(target, output, component['id'], 'migrations'))
    return entries


def testflight(config, candidate):
    """Deliver each App Store build to TestFlight, the beta channel. Promotion later finds it there."""
    from . import store
    return {component['id']: store.upload(config, candidate, component, authorized_digest=candidate.digest)
            for component in delivered(config.components)
            if component['distribution'] == 'app-store'}


def _gradle_candidate(config, component, directory, output, version, code):
    """Build the shipping bytes once; promotion only moves them."""
    from . import baseline_profiles, maven, play
    from .lifecycle import gradle_wrapper
    cwd = config.root / component['path']
    wrapper = gradle_wrapper(config.root, cwd)
    if component['distribution'] == 'play':
        keystore = Path(os.environ.get('RUNNER_TEMP', tempfile.gettempdir())) / 'studio-signing' / 'upload.jks'
        signed = keystore.is_file()
        # A held component never leaves the candidate, so it proves the build before the upload key exists.
        if not signed and not component.get('hold'):
            raise CandidateError('Play candidates require the prepared upload keystore')
        variant = play.bundle_directory(component)
        apk_variant = play.sideload_variant(component)
        env = toolchains.environment()
        with play.signing_init_script() as init_script:
            subprocess.run(
                play.bundle_command(version, code, keystore if signed else None, wrapper, variant, init_script=init_script,
                                    apk_variant=apk_variant),
                cwd=cwd,
                check=True,
                env=play.bundle_env(
                    env,
                    signed=signed,
                    keystore=keystore if signed else None,
                    variant=variant,
                    version=version,
                    build_number=code,
                ),
            )
        bundles = sorted(cwd.glob(f'**/build/outputs/bundle/{variant}/*.aab'))
        if len(bundles) != 1:
            raise CandidateError('A Play candidate must produce exactly one release bundle')
        try:
            if signed:
                play.verify_signed_bundle(
                    bundles[0],
                    env=env,
                    expected_version_code=code,
                    expected_version_name=version,
                )
            else:
                play.verify_bundle_versions(
                    bundles[0],
                    expected_version_code=code,
                    expected_version_name=version,
                )
            baseline_profiles.verify_bundle(bundles[0])
        except ValueError as error:
            raise CandidateError(str(error)) from error
        target = directory / 'app-release.aab'
        shutil.copyfile(bundles[0], target)
        entries = [artifact(target, output, component['id'], 'play', version_code=code, signed=signed)]
        if apk_variant:
            # The sideload APK comes from the same Gradle run, version and upload key as the Play bundle.
            try:
                apk = play.find_apk(cwd, apk_variant)
                if signed:
                    play.verify_signed_apk(apk, env=env)
            except ValueError as error:
                raise CandidateError(str(error)) from error
            apk_target = directory / f'{component["id"]}-{version}.apk'
            shutil.copyfile(apk, apk_target)
            entries.append(artifact(apk_target, output, component['id'], 'sideload', version_code=code, signed=signed))
        return entries
    staged = Path(tempfile.mkdtemp(prefix='studio-maven-'))
    subprocess.run(maven.stage_command(staged, wrapper), cwd=cwd, check=True, env=toolchains.environment())
    target = directory / 'maven.zip'
    pack_tree(staged, target)
    return [artifact(target, output, component['id'], 'maven')]


# Play is given this long to generate a new bundle's apps while no track holds it.
PLAY_UNRELEASED_SECONDS = 300


def _require_play_text(component, bundle_path, code, wait):
    """Report how Play's apps differ from the bundle, and stop the release when they show other text."""
    from . import play_text, summary
    found = play_text.compare(component, bundle_path, code, wait=wait)
    lines = play_text.describe(f'{component["id"]} {code}', found)
    print('\n'.join(lines), file=sys.stderr)
    summary.append_step_summary('\n'.join(['## Google Play text', '', lines[0], *(f'- `{line}`' for line in lines[1:]), '']))
    if found.changed:
        raise CandidateError(lines[0])
    if found.languages:
        print(f'::warning::{" ".join(lines[1:])}', file=sys.stderr)


def _play_internal(component, bundle_path, code):
    """Upload the bundle, and release it to internal testers once Play's apps carry its text."""
    from . import play, play_text
    play.upload(component, bundle_path, code)
    try:
        _require_play_text(component, bundle_path, code, PLAY_UNRELEASED_SECONDS)
        checked = True
    except play_text.NotGeneratedError:
        # Google does not say whether it generates apps for a bundle no track holds, so ask again once one does.
        checked = False
    result = play.release_internal(component, code)
    if not checked:
        _require_play_text(component, bundle_path, code, play_text.READY_SECONDS)
    return result


def _play_beta(candidate, component):
    from . import play
    entry = next(item for item in candidate.data['artifacts'] if item['component'] == component['id'] and item['channel'] == 'play')
    bundle_path = candidate.path.parent / entry['path']
    result = _play_internal(component, bundle_path, entry['version_code'])
    try:
        sharing_url = play.upload_internal_app_sharing(component, bundle_path)
    except Exception as error:
        print(f'Internal App Sharing upload skipped for {component["id"]}: {error}', file=sys.stderr)
        sharing_url = None
    if sharing_url and isinstance(result, dict):
        result = {**result, 'internal_app_sharing_url': sharing_url}
    return result


def download(repository, identifier, destination, *, expected_product_root=None):
    if not re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*', identifier):
        raise CandidateError('Candidate id must be run-id and attempt')
    run_id, attempt = map(int, identifier.split('-'))
    # Artifact names include the attempt, so a rerun cannot replace approved bytes.
    try:
        execute(['gh','run','download',str(run_id),'--repo',repository,'--name',f'candidate-{identifier}','--dir',str(destination)])
    except subprocess.CalledProcessError:
        with tempfile.TemporaryDirectory() as temporary:
            execute(['gh','release','download',f'component-ready-{identifier}','--repo',repository,'--pattern',f'candidate-{identifier}.zip','--dir',temporary])
            unpack(Path(temporary)/f'candidate-{identifier}.zip',destination)
    candidate = load_candidate(Path(destination) / 'candidate.json', expected_repository=repository)
    if expected_product_root is not None and candidate.data.get('product_root', '.') != validate_product_root(expected_product_root):
        raise CandidateError('Downloaded candidate belongs to another product root')
    if candidate.data['id'] != identifier or candidate.data['workflow_run_id']!=run_id or candidate.data['workflow_run_attempt']!=attempt:
        raise CandidateError('Downloaded artifact belongs to another candidate')
    verify_hosted(candidate)
    return candidate


def ready_dependency(dependency, output):
    repository = dependency['repository']
    # A supporting repo owns its ready record. Selection happens only while assembling a new candidate.
    releases = api(f'repos/{repository}/releases?per_page=100')
    ready = [release for release in releases if release['tag_name'].startswith('component-ready-') and release['draft']]
    if not ready:
        raise CandidateError(f'No accepted supporting candidate exists for {repository}')
    release = sorted(ready, key=lambda item:item['created_at'], reverse=True)[0]
    identifier = release['tag_name'].removeprefix('component-ready-')
    destination = output / 'dependencies' / dependency['id']
    candidate = download(repository, identifier, destination)
    declared = load_config(destination / 'studio.yaml')
    for records in ('checks','prerequisites','compatibility'):
        from .candidate import _statuses
        if any(status != 'passed' for status in _statuses(candidate.data[records]).values()):
            raise CandidateError('Supporting candidate has unresolved gates')
    if declared.product != dependency.get('product') or declared['owner_repository'] != dependency['owner_repository']:
        raise CandidateError('Supporting candidate targets another product')
    if dependency.get('compatibility_version') not in declared['release'].get('compatibility_versions', []):
        raise CandidateError('Supporting candidate does not support the installed client contract')
    paths = [candidate.path, candidate.path.with_suffix('.json.sha256')]
    paths += [destination / entry['path'] for entry in candidate.data['artifacts']]
    return {'manifest_sha256':candidate.digest, 'artifacts':[artifact(path,output,dependency['id'],'dependency') for path in paths]}


def write_review(candidate, output, config=None, discovered_links=None):
    data = candidate.data
    previous = api(f'repos/{data["repository"]}/releases?per_page=100')
    completed=[]
    for item in previous:
        if item['tag_name'].startswith('production-'):
            try: delivered=json.loads(item['body'])
            except (ValueError,TypeError): continue
            if delivered.get('state')=='completed' or any(operation.get('state')=='completed' and (name.endswith(':direct') or name.endswith(':store-release')) for name,operation in delivered.get('operations',{}).items()):
                completed.append(item)
    prior = max(completed, key=lambda item:item['created_at'])['target_commitish'] if completed else None
    comparison = f'https://github.com/{data["repository"]}/compare/{prior}...{data["source_sha"]}' if prior else f'https://github.com/{data["repository"]}/commit/{data["source_sha"]}'
    body = f'# Review candidate {data["id"]}\n\nThe reviewer must install the shipping artifact and attach the declared acceptance evidence before invoking Promote.\n\nManifest SHA-256: `{candidate.digest}`.\n\n[Changes since production]({comparison}).\n\nThe candidate contains version {data["version"]} and numeric build {data["build_number"]}. Each artifact digest appears in candidate.json. Staging does not replace installation and upgrade evidence for these bytes.\n'
    if config is not None:
        from . import summary
        links = summary.render_links_section(
            config,
            stage='candidate',
            candidate=candidate,
            discovered_links=discovered_links,
        )
        if links:
            body += '\n' + links
    (Path(output) / 'review.md').write_text(body)


def record_ready(config, candidate):
    from . import summary
    tag = f'component-ready-{candidate.data["id"]}'
    digest_line = f'Manifest SHA-256: {candidate.digest}'
    links_section = summary.render_links_section(config, stage='candidate', candidate=candidate)
    notes = f'{digest_line}\n\n{links_section}'.rstrip() if links_section else digest_line
    existing=next((entry for entry in api(f'repos/{config["repository"]}/releases?per_page=100') if entry['tag_name']==tag),None)
    if existing:
        first_line = (existing.get('body') or '').splitlines()[0] if existing.get('body') else ''
        if first_line != digest_line:
            raise CandidateError('A duplicate readiness notification names different bytes')
    else:
        execute(['gh','release','create',tag,'--repo',config['repository'],'--target',candidate.data['source_sha'],
                 '--draft','--title',f'Component candidate {candidate.data["id"]}','--notes',notes])
    bundle_name=f'candidate-{candidate.data["id"]}.zip'
    existing_assets = {asset['name'] for asset in existing.get('assets', [])} if existing else set()
    if bundle_name not in existing_assets:
        with tempfile.TemporaryDirectory() as temporary:
            bundle=Path(temporary)/bundle_name
            pack_tree(candidate.path.parent,bundle)
            execute(['gh','release','upload',tag,str(bundle),'--repo',config['repository']])
    # Upload standalone sideload APKs so testers download the installer directly without unzipping the candidate.
    for entry in candidate.data.get('artifacts', []):
        if entry.get('channel') == 'sideload':
            apk_path = candidate.path.parent / entry['path']
            if apk_path.is_file() and apk_path.name not in existing_assets:
                execute(['gh','release','upload',tag,str(apk_path),'--repo',config['repository']])
    if config['repository'] != config['owner_repository']:
        if not os.environ.get('STUDIO_DISPATCH_TOKEN'):
            raise CandidateError('Cross-repository notification requires the product-scoped dispatch credential')
        env = {**os.environ,'GH_TOKEN':os.environ['STUDIO_DISPATCH_TOKEN']}
        subprocess.run(['gh','api',f'repos/{config["owner_repository"]}/dispatches','--input','-'],
                       input=json.dumps({'event_type':'component-ready','client_payload':{'repository':config['repository'], 'candidate_id':candidate.data['id'], 'manifest_sha256':candidate.digest}}),
                       env=env,text=True,check=True,capture_output=True)


def _play_release_notes(candidate):
    notes = candidate.path.parent / 'release-notes.md'
    return notes.read_text().strip() if notes.is_file() else None


def play_tracks(config):
    from . import play
    return {
        'product': config.product,
        'components': {
            component['id']: play.tracks(component)
            for component in config.components
            if component.get('distribution') == 'play'
        },
    }


def play_text_report(config, tracks_output):
    """Compare every version a Play track holds with the bundle its candidate kept."""
    from . import play_text
    wanted = {(component['id'], code): component
              for component in config.components if component['id'] in tracks_output['components']
              for item in tracks_output['components'][component['id']]['tracks']
              for release in item['releases'] for code in release['version_codes']}
    report = {}
    releases = api(f'repos/{config["repository"]}/releases?per_page=100')
    ready = [release for release in releases if release['tag_name'].startswith('component-ready-')]
    for release in sorted(ready, key=lambda item: item['created_at'], reverse=True):
        if len(report) == len(wanted):
            break
        with tempfile.TemporaryDirectory(prefix='studio-play-text-') as directory:
            identifier = release['tag_name'].removeprefix('component-ready-')
            try:
                candidate = download(config['repository'], identifier, Path(directory) / 'candidate')
            except (CandidateError, subprocess.CalledProcessError) as error:
                print(f'Candidate {identifier} could not be read: {error}', file=sys.stderr)
                continue
            for entry in candidate.data['artifacts']:
                key = (entry['component'], entry.get('version_code'))
                if entry['channel'] == 'play' and key in wanted and key not in report:
                    report[key] = play_text.compare(wanted[key], candidate.path.parent / entry['path'], key[1])
    return {'checked': [{'component': name, 'version_code': code, 'changed': found.changed, 'unused': found.unused,
                         'languages': sorted({f'{language}: {action}' for language, action, _ in found.languages})}
                        for (name, code), found in report.items()],
            'without_a_bundle': [{'component': name, 'version_code': code} for name, code in wanted if (name, code) not in report]}


def promote_component(config, candidate, component, environment, *, play_track='production', rollout=None):
    from .bindings import component as bound_component
    component=bound_component(candidate,component)
    matches = [item for item in candidate.data['artifacts'] if item['component'] == component['id']]
    if component['kind'] == 'cloud-run':
        if len(matches) != 1:
            raise CandidateError('Service must select one immutable image descriptor')
        bound = dict(matches[0])
        deploy = component['deploy']['environments'][environment]
        bound['revision'] = f'{deploy["service"]}-{candidate.data["id"]}'
        binding=dict(deploy)
        if binding.get('env_file'): binding['env_file']=str(candidate.path.parent/binding['env_file'])
        configured={**component,'deploy':{**component['deploy'],'environments':{**component['deploy']['environments'],environment:binding}}}
        return deploy_cloud_run(configured,bound,environment)
    if component['kind'] == 'gradle':
        if environment != 'production':
            raise CandidateError('Store and package channels have no staging deployment')
        # A sideload APK rides along for direct installs; Play and Maven promotion move only their own artifact.
        matches = [item for item in matches if item['channel'] != 'sideload']
        if len(matches) != 1:
            raise CandidateError('Component must select one immutable artifact')
        if component['distribution'] == 'play':
            from . import play
            if rollout is not None and not 0 < float(rollout) <= 1:
                raise CandidateError('Play rollout fraction must be between 0 and 1')
            staged = rollout is not None and float(rollout) < 1
            # Play can change an app's text after the upload, so the reviewed bytes are compared again.
            _require_play_text(component, candidate.path.parent / matches[0]['path'], matches[0]['version_code'], 0)
            return play.promote(
                component,
                matches[0]['version_code'],
                target_track=play_track,
                user_fraction=float(rollout) if staged else None,
                status='inProgress' if staged else 'completed',
                release_notes=_play_release_notes(candidate),
                release_name=f'{play_track} {candidate.data["version"]}',
            )
        from . import maven
        with tempfile.TemporaryDirectory() as staging:
            unpack(candidate.path.parent / matches[0]['path'], staging)
            return maven.publish(staging, config['owner_repository'])
    if any(item['channel'] in workers.ENVIRONMENTS for item in matches):
        entry = next((item for item in matches if item['channel'] == environment), None)
        if entry is None: raise CandidateError(f'Candidate holds no {environment} Worker output')
        with tempfile.TemporaryDirectory() as staging:
            root = Path(staging)
            unpack(candidate.path.parent/entry['path'], root/workers.CF_OUTPUT if entry['flavor']=='cf' else root)
            if environment == 'production':
                files = direct.host_files(config, candidate, component['id'])
                if files: workers.add_assets(root, files)
            binding = candidate.path.parent/entry['config'] if entry.get('config') else None
            reviewed = next((item for item in matches if item['channel'] == 'migrations'), None)
            migrations = None
            if reviewed:
                migrations = Path(staging)/'migrations'
                unpack(candidate.path.parent/reviewed['path'], migrations)
            return workers.deploy(component, root, environment, entry['flavor'], source_sha=entry['source_sha'], config=binding,
                                  migrations=migrations)
    if component['kind'] in {'cloudflare-worker','static-site','pnpm'}:
        if len(matches)!=1: raise CandidateError('Component must select one immutable archive')
        with tempfile.TemporaryDirectory() as staging:
            unpack(candidate.path.parent/matches[0]['path'],staging)
            root=Path(staging)
            if component['kind'] in {'cloudflare-worker','static-site'}:
                return deploy_worker(component,matches[0],environment,root,candidate.path.parent,toolchains.load()['wrangler'])
            if component['kind']=='pnpm':
                packages=list(root.glob('*.tgz'))
                if len(packages)!=1: raise CandidateError('Package candidate must contain exactly one native package tarball')
                return publish_npm(component,packages[0])
    if component['kind'] in XCODE:
        if environment != 'production':
            raise CandidateError('Shipping identities do not deploy to staging')
        from . import store
        result = {}
        hosting = config['release'].get('hosting',{})
        if not hosting.get('bucket'):
            # The GitHub Release holds the downloads and the update host serves the feed.
            return {'state':'completed','hosting':'github-release'}
        for entry in matches:
            if entry['channel'] == 'direct':
                source = candidate.path.parent / entry['path']
                if source.name == 'appcast.xml':
                    continue
                destination = f'{config.product}/releases/{candidate.data["id"]}/{source.name}'
                result[source.name] = upload_asset(hosting['bucket'],source,destination)
                result[source.name]['probe']=verify_download(hosting['bucket'],destination,entry['sha256'])
        # Publish the feed only after all immutable objects exist and services pass production checks.
        for entry in matches:
            if entry['channel'] == 'direct' and Path(entry['path']).name == 'appcast.xml':
                result['feed'] = upload_asset(hosting['bucket'],candidate.path.parent / entry['path'],f'{config.product}/appcast.xml',immutable=False)
                result['feed']['probe']=verify_download(hosting['bucket'],f'{config.product}/appcast.xml',entry['sha256'])
        return {'state':'completed', **result}
    raise CandidateError(f'{component["kind"]} requires a distribution adapter before promotion')


def _restore_asset(repository, release, name, directory):
    if any(asset['name']==name for asset in release.get('assets',[])):
        execute(['gh','release','download',release['tag_name'],'--repo',repository,'--pattern',name,'--dir',str(directory),'--clobber'])
        return True
    return False


def _open_journal(config,candidate,review,journal_path):
    repository=config['repository']
    tag=f'promotion-{candidate.data["id"]}'
    releases=api(f'repos/{repository}/releases?per_page=100')
    release=next((item for item in releases if item['tag_name']==tag),None)
    directory=Path(journal_path).parent
    directory.mkdir(parents=True,exist_ok=True)
    authorization={'candidate_id':candidate.data['id'],'manifest_sha256':candidate.digest,
                   'build_number':candidate.data['build_number'],'source_sha':candidate.data['source_sha'],
                   'reviewer':review['reviewer'],'authorization':'authorized'}
    if release is None:
        execute(['gh','release','create',tag,'--repo',repository,'--target',candidate.data['source_sha'],
                 '--draft','--title',f'Promotion {candidate.data["id"]}','--notes',json.dumps(authorization,sort_keys=True)])
    else:
        if json.loads(release['body']) != authorization:
            raise CandidateError('Existing promotion authorization is revoked or differs from review')
        _restore_asset(repository,release,'journal.json',directory)
        _restore_asset(repository,release,'authorization.json',directory)
    review_path=directory / 'authorization.json'
    if review_path.exists() and json.loads(review_path.read_text()) != review:
        raise CandidateError('A retry cannot replace its recorded review evidence')
    review_path.write_text(json.dumps(review,sort_keys=True))
    execute(['gh','release','upload',tag,str(review_path),'--repo',repository,'--clobber'])
    save=lambda path:execute(['gh','release','upload',tag,str(path),'--repo',repository,'--clobber'])
    return PromotionJournal(journal_path,candidate.digest,on_save=save)


def _authorization_check(config,candidate):
    return assert_current_authorization(candidate,authorizations(config['repository']))


def _promotion_state(journal):
    states=[record['state'] for record in journal.data['operations'].values()]
    if states and all(state=='completed' for state in states):
        return 'completed'
    if any(state in {'failed','partial','running'} for state in states):
        return 'partial' if 'completed' in states else 'failed'
    return 'apple-pending' if 'apple-pending' in states else 'pending'


def _publish_record(config,candidate,journal,*,publish_hosting=True,state_override=None):
    state=state_override or _promotion_state(journal)
    metadata={'schema':1,'product':config.product,'candidate_id':candidate.data['id'],
              'source_sha':candidate.data['source_sha'],'manifest_sha256':candidate.digest,
              'version':candidate.data['version'],'build_number':candidate.data['build_number'],
              'state':state,'operations':journal.data['operations']}
    path=journal.path.parent / 'release.json'
    path.write_text(json.dumps(metadata,sort_keys=True,indent=2)+'\n')
    repository=config['repository']; tag=f'production-{candidate.data["id"]}'
    releases=api(f'repos/{repository}/releases?per_page=100')
    existing=next((release for release in releases if release['tag_name']==tag),None)
    if existing is None:
        # Customers read a public repository's releases as its changelog, so this pipeline record stays a draft.
        execute(['gh','release','create',tag,'--repo',repository,'--target',candidate.data['source_sha'],'--draft',
                 '--title',f'{config.product} {candidate.data["version"]} ({candidate.data["build_number"]})',
                 '--notes',json.dumps(metadata,sort_keys=True),'--latest=false'])
    else:
        api(f'repos/{repository}/releases/{existing["id"]}',method='PATCH',payload={'body':json.dumps(metadata,sort_keys=True)})
    execute(['gh','release','upload',tag,str(path),str(candidate.path),str(candidate.path.with_suffix('.json.sha256')),'--repo',repository,'--clobber'])
    hosting=config['release'].get('hosting',{})
    if publish_hosting and hosting and any(record.get('state')=='completed' for name,record in journal.data['operations'].items() if name.endswith(':direct')):
        _authorization_check(config,candidate)
        upload_asset(hosting['bucket'],path,f'{config.product}/release.json',immutable=False)
    return metadata


def promote(config,candidate,review,journal_path,*,play_track='production',rollout=None):
    from . import play as _play
    if play_track not in _play.PROMOTE_TRACKS:
        raise CandidateError(f'Unsupported Play promotion track: {play_track}')
    selected_root = repository_relative_root(config.root)
    if candidate.data.get('product_root', '.') != selected_root:
        raise CandidateError('Candidate product root differs from the reviewed checkout')
    if candidate.data.get('toolchains') != toolchains.load():
        raise CandidateError('Candidate toolchain differs from the pin of the engine that promotes it')
    _engine_revision(candidate.data['tooling_revision'])
    verify_hosted(candidate)
    validate_promotion(candidate,config,review)
    if os.environ.get('GITHUB_EVENT_NAME')!='workflow_dispatch' or os.environ.get('GITHUB_ACTOR')!=review['reviewer']:
        raise CandidateError('The workflow actor must be the reviewer named in authorization')
    journal=_open_journal(config,candidate,review,journal_path)
    _authorization_check(config,candidate)
    if play_track in {'alpha', 'beta'}:
        targets = [component for component in delivered(config.components) if component.get('distribution') == 'play']
        if not targets:
            raise CandidateError('Track promotion requires at least one delivered Play component')
        for component in targets:
            _authorization_check(config, candidate)
            result = journal.perform(
                f'{component["id"]}:play-{play_track}',
                lambda c=component: promote_component(config, candidate, c, 'production', play_track=play_track, rollout=rollout),
            )
            if not isinstance(result, dict) or result.get('state') not in {'completed', 'pending'}:
                raise CandidateError('Play track promotion did not complete')
        return {
            'schema': 1,
            'product': config.product,
            'candidate_id': candidate.data['id'],
            'source_sha': candidate.data['source_sha'],
            'manifest_sha256': candidate.digest,
            'track': play_track,
            'state': _promotion_state(journal),
            'operations': journal.data['operations'],
        }
    try:
        _authorization_check(config,candidate)
        # Dependency operations must complete before clients become available.
        for dependency in config['release'].get('dependencies',[]):
            directory=candidate.path.parent / 'dependencies' / dependency['id']
            dependent=load_candidate(directory / 'candidate.json')
            verify_hosted(dependent)
            declared=load_config(directory / 'studio.yaml')
            for component in promotion_order(declared.components):
                _authorization_check(config,candidate)
                result=journal.perform(f'dependency:{dependency["id"]}:{component["id"]}',lambda c=component,d=declared,m=dependent:promote_component(d,m,c,'production'))
                require_completed(result)
        for component in promotion_order(delivered(config.components),host=direct.host(config)):
            _authorization_check(config,candidate)
            if component['kind'] in XCODE:
                if component['distribution']=='direct':
                    require_completed(journal.perform(component['id']+':direct',lambda c=component:promote_component(config,candidate,c,'production')))
                    require_completed(journal.perform(component['id']+':release',lambda:direct.github_release(config,candidate)))
                if component['distribution']=='app-store':
                    from . import store
                    journal.perform(component['id']+':store-upload',lambda c=component:store.upload(config,candidate,c,authorized_digest=candidate.digest))
                    journal.perform(component['id']+':store-review',lambda c=component:store.submit(config,candidate,c,authorized_digest=candidate.digest))
            elif component.get('distribution') == 'play':
                result = journal.perform(component['id'], lambda c=component: promote_component(config, candidate, c, 'production', play_track='production', rollout=rollout))
                if not isinstance(result, dict) or result.get('state') not in {'completed', 'pending'}:
                    raise CandidateError('Play promotion did not complete')
            else:
                require_completed(journal.perform(component['id'],lambda c=component:promote_component(config,candidate,c,'production')))

    finally:
        try:
            _authorization_check(config,candidate)
        except CandidateError:
            metadata=_publish_record(config,candidate,journal,publish_hosting=False)
        else:
            metadata=_publish_record(config,candidate,journal)
    return metadata


def reconcile(config):
    results=[]
    for release in api(f'repos/{config["repository"]}/releases?per_page=100'):
        if not release['tag_name'].startswith('promotion-'): continue
        authorization=json.loads(release['body'])
        if authorization.get('authorization')!='authorized': continue
        with tempfile.TemporaryDirectory(prefix='studio-reconcile-dispatch-') as temporary:
            directory=Path(temporary)
            if not _restore_asset(config['repository'],release,'journal.json',directory): continue
            journal=json.loads((directory/'journal.json').read_text())
            if not any(record['state']=='apple-pending' for record in journal['operations'].values()): continue
            candidate=download(config['repository'],authorization['candidate_id'],directory/'candidate')
            if candidate.digest!=authorization['manifest_sha256']: raise CandidateError('Store candidate differs from approval')
            execute(['gh','workflow','run','studio.yml','--repo',config['repository'],
                     '-f','action=reconcile-one','-f',f'promote={candidate.data["id"]}',
                     '-f','evidence='+json.dumps({'manifest_sha256':candidate.digest})])
            results.append({'candidate_id':candidate.data['id'],'state':'dispatched'})
    return results


def reconcile_one(config,candidate,journal_path):
    from . import store
    verify_hosted(candidate)
    release=next((value for value in api(f'repos/{config["repository"]}/releases?per_page=100') if value['tag_name']==f'promotion-{candidate.data["id"]}'),None)
    if release is None: raise CandidateError('Store reconciliation requires existing human approval')
    directory=Path(journal_path).parent; directory.mkdir(parents=True,exist_ok=True)
    for name in ('journal.json','authorization.json'):
        if not _restore_asset(config['repository'],release,name,directory): raise CandidateError('Store approval evidence is missing')
    review=json.loads((directory/'authorization.json').read_text())
    validate_promotion(candidate,config,review)
    _authorization_check(config,candidate)
    save=lambda path:execute(['gh','release','upload',release['tag_name'],str(path),'--repo',config['repository'],'--clobber'])
    journal=PromotionJournal(journal_path,candidate.digest,on_save=save)
    def authorized(value): return _authorization_check(config,value)
    try:
        for component in delivered(config.components):
            if component['kind'] not in XCODE or component['distribution']!='app-store': continue
            authorized(candidate)
            reviewed=journal.perform(component['id']+':store-review',lambda:store.submit(config,candidate,component,authorized_digest=candidate.digest))
            if reviewed.get('state')=='failed': continue
            outcome=journal.perform(component['id']+':store-release',lambda:store.reconcile(config,candidate,component,authorized_digest=candidate.digest,authorize=authorized))
            if outcome.get('state')=='completed':
                journal.data['operations'][component['id']+':store-review']['state']='completed'
                journal._save()
    finally:
        try:
            _authorization_check(config,candidate)
        except CandidateError:
            metadata=_publish_record(config,candidate,journal,publish_hosting=False)
        else:
            metadata=_publish_record(config,candidate,journal)
    return metadata


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=['create','promote','ready','download','reconcile','reconcile-one','withdraw'])
    parser.add_argument('--root',type=Path,default=Path.cwd())
    parser.add_argument('--output',type=Path,default=Path('.studio/candidate'))
    parser.add_argument('--tooling-revision')
    parser.add_argument('--candidate-id')
    parser.add_argument('--manifest-sha256')
    parser.add_argument('--product-root')
    args = parser.parse_args()
    config = load_config(args.root / 'studio.yaml')
    if args.mode == 'reconcile':
        print(json.dumps(reconcile(config)))
    elif args.mode == 'download':
        candidate = download(config['repository'],args.candidate_id,args.output,
                             expected_product_root=args.product_root if args.product_root is not None else repository_relative_root(config.root))
        if candidate.digest != args.manifest_sha256:
            raise CandidateError('Downloaded manifest does not match review')
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'],'a') as target:
                target.write(f'source_sha={candidate.data["source_sha"]}\ntooling_revision={candidate.data["tooling_revision"]}\nproduct_root={candidate.data.get("product_root", ".")}\n')
        print(candidate.data['source_sha'])
    elif args.mode == 'create':
        create(config,args.output,args.tooling_revision)
    else:
        candidate = load_candidate(args.output / 'candidate.json',expected_repository=config['repository'],expected_digest=args.manifest_sha256)
        if args.mode == 'ready':
            record_ready(config,candidate)
            from . import summary
            summary.append_step_summary(summary.render_summary(config, stage='candidate', candidate=candidate))
        else:
            review = json.loads(os.environ['STUDIO_REVIEW_EVIDENCE'])
            if args.mode=='withdraw':
                from .recovery import withdraw
                result=withdraw(config,candidate,args.output.parent/'journal.json')
            else:
                play_track = (os.environ.get('STUDIO_PLAY_TRACK') or 'production').strip() or 'production'
                rollout_raw = (os.environ.get('STUDIO_PLAY_ROLLOUT') or '').strip()
                rollout = float(rollout_raw) if rollout_raw else None
                result = reconcile_one(config,candidate,args.output.parent/'journal.json') if args.mode=='reconcile-one' else promote(config,candidate,review,args.output.parent / 'journal.json', play_track=play_track, rollout=rollout)
                from . import summary
                summary.append_step_summary(
                    summary.render_summary(
                        config,
                        stage='promote',
                        candidate=candidate,
                        play_track=play_track,
                        result=result,
                    )
                )
            print(json.dumps(result))
            if result['state'] in {'failed','partial'}: raise SystemExit(1)

if __name__ == '__main__':
    main()
