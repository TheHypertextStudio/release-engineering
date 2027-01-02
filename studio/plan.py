"""Turn studio.yaml facts into the job matrix product.yml runs."""
import argparse
import json
import os
from pathlib import Path

from . import daily, passed, toolchains
from .config import load_config, packaged
from .crashes import collected
from .health import judged_by_vitals
from .lifecycle import uses_node
from .summary import append_step_summary

# CodeQL languages it analyzes without building, by component kind. Swift and
# Kotlin need a traced build, so they stay out until a lane can afford one.
CODEQL = {kind: 'javascript-typescript' for kind in toolchains.WEB}
DELIVERED = {'direct', 'app-store', 'play', 'maven', 'npm', 'workers', 'cloud-run'}


# Hosted runner labels. Public repositories run every job on these, because GitHub charges no
# minutes for them. Windows has no Studio pool, so it stays hosted everywhere. Apple lanes
# on hosted runners use the Xcode image studio/toolchains.json pins.
LINUX = 'ubuntu-latest'
WINDOWS = 'windows-latest'
FLATPAK_ARCHITECTURES = {'x86_64': LINUX, 'aarch64': 'ubuntu-24.04-arm'}


def private(value=None):
    """Whether this run belongs to a private repository, from the event's repository.private.

    Only an explicit `false` means public. A schedule event carries no repository, and an
    unknown repository must never start paying for hosted minutes, so it counts as private.
    """
    value = os.environ.get('STUDIO_PRIVATE', '') if value is None else value
    return str(value).strip().lower() != 'false'


def trusted(value=None):
    """Whether this run executes trusted repository code allowed to use Studio pools.

    Fail closed: only an explicit `true` counts as trusted, so fork pull requests and
    unspecified callers never reach a self-hosted machine.
    """
    value = os.environ.get('STUDIO_TRUSTED', '') if value is None else value
    return str(value).strip().lower() == 'true'


def runners(is_private):
    """The runs-on value for each kind of machine a job needs.

    One rule decides: a public repository runs on GitHub-hosted runners, which cost it
    nothing, and a private repository runs on the Studio's self-hosted pools, which
    studio/toolchains.json names once. The Linux pool has ARM64 and
    X64 machines and a job runs on whichever is free, so only a job whose output depends on the
    processor names one. Android builds take that pool too: the pinned Android Gradle Plugin
    fetches Google's own aapt2 for either processor. A fork's pull request to a public
    repository therefore never reaches a Studio machine either. Release jobs keep their hosted
    machines.
    """
    pins = toolchains.load()
    if is_private:
        pools = pins['runners']
        return {
            'linux': pools['linux'],
            'linux_arm64': pools['linux_arm64'],
            'linux_x64': pools['linux_x64'],
            'mac': pools['macos'],
        }
    return {
        'linux': LINUX,
        'linux_arm64': FLATPAK_ARCHITECTURES['aarch64'],
        'linux_x64': LINUX,
        'mac': pins['xcode_runner'],
    }


def _lanes(item, root, machines, is_trusted=False):
    pins = toolchains.load()
    lane = {'component': item['id'], 'kind': item['kind'],
            'apple': item['kind'] in toolchains.APPLE or item.get('platform') == 'macos',
            'java': item['kind'] == 'gradle' or toolchains.builds_with_gradle(item, root),
            'node': uses_node(item, root / item['path']),
            'flatpak': item['kind'] == 'flatpak',
            'dotnet': item['kind'] == 'dotnet',
            'services': bool(item.get('services')),
            'runner': machines['linux'],
            'spare': '',
            'spare_mac': False,
            'shard': ''}
    if lane['apple']:
        # A Studio guest runs as an account without sudo, so a component whose tests need root
        # keeps the hosted Xcode image.
        if item.get('privileged'):
            lane['runner'] = pins['xcode_runner']
        else:
            lane['runner'] = machines['mac']
        # GitHub drops jobs when its Apple silicon Macs run out. Trusted public-repo lanes fall
        # back to the self-hosted studio-macos pool (the pinned Xcode), except macOS UI test
        # lanes because those VMs run headless without an Aqua session. Untrusted forks and
        # privileged lanes stay on GitHub's Intel Macs, which carry an older Xcode.
        if lane['runner'] == pins['xcode_runner']:
            needs_macos_gui = item['kind'] == 'macos' and bool(item.get('ui_test_plan'))
            if is_trusted and not item.get('privileged') and item['kind'] != 'homebrew-tap' and not needs_macos_gui:
                lane['spare'] = pins['runners']['macos']
                lane['spare_mac'] = False
            elif item['kind'] not in {'macos', 'ios'}:
                lane['spare'] = pins['spare_mac']['runner']
                lane['spare_mac'] = True
    if item['kind'] == 'homebrew-tap':
        # Tap acceptance installs casks into /Applications, which only a hosted Mac may change.
        lane['runner'] = pins['xcode_runner']
    if item['kind'] == 'dotnet':
        lane['runner'] = WINDOWS
    if item['kind'] == 'flatpak':
        return [{**lane, 'arch': 'x86_64', 'runner': machines['linux_x64']},
                {**lane, 'arch': 'aarch64', 'runner': machines['linux_arm64']}]
    # The component's own lane runs every other check, and each part of its screenshot tests gets a lane.
    shards = item.get('screenshot_shards', 0)
    return [lane, *({**lane, 'shard': f'{number}/{shards}'} for number in range(1, shards + 1))]


def uses_google_cloud(config):
    """Whether any job of this product needs a Google Cloud sign-in.

    Products whose credentials are GitHub secrets never sign in, so a Google Cloud
    outage, billing stop or identity change cannot block their releases.
    """
    release = config['release']
    if release.get('credential_bindings') or release.get('hosting', {}).get('bucket'):
        return True
    return any(item['kind'] == 'cloud-run' or item.get('distribution') == 'play'
               or judged_by_vitals(item) for item in config.components)


def _emulators(item, levels):
    """One emulator job for each Android version and variant."""
    emulator = item.get('emulator', {})
    # Without a profile the emulator boots a small generic screen that no
    # product targets; pixel_2 is the phone the products tested on before.
    profile = emulator.get('profile', 'pixel_2')
    return [{'component': item['id'], 'api_level': level, 'variant': variant, 'device': '', 'profile': profile}
            for level in emulator.get(levels, []) for variant in emulator.get('variants') or ['']]


def _play_apps(config):
    """The phone apps whose Play copy is opened after the upload, each on the newest Android its tests use."""
    return [{'component': item['id'], 'application_id': item['application_id'], 'profile': item['emulator'].get('profile', 'pixel_2'),
             'api_level': max(item['emulator']['api_levels'])}
            for item in config.components
            if packaged(item) and item.get('distribution') == 'play' and not item.get('hold')
            and item.get('form_factor', 'phone') == 'phone' and item.get('emulator', {}).get('api_levels')]


def _daily_scenarios(item):
    """One daily scenario job per declared custom acceptance or restore scenario."""
    emulator = item.get('emulator', {})
    default_profile = emulator.get('profile', 'pixel_2')
    default_variant = (emulator.get('variants') or ['debug'])[0]
    default_device = (emulator.get('managed_devices') or [''])[0]
    default_api = (emulator.get('api_levels') or [''])[0]
    jobs = []
    for scenario in emulator.get('daily_scenarios', []):
        device = scenario.get('device') or ('' if scenario.get('api_level') else default_device)
        api_level = scenario.get('api_level') or ('' if device else default_api)
        jobs.append({
            'component': item['id'],
            'id': scenario['id'],
            'services': list(scenario.get('services') or []),
            'device': device,
            'api_level': api_level,
            'variant': scenario.get('variant') or default_variant,
            'timeout_minutes': scenario.get('timeout_minutes', 75),
            'test_class': scenario.get('test_class') or '',
            'profile': '' if device else default_profile,
        })
    return jobs


def _screenshot_record_lanes(config, machines):
    """Screenshot recording lanes on the Linux comparison host for workflow_dispatch."""
    lanes = []
    for item in config.components:
        if item['kind'] != 'gradle':
            continue
        shards = item.get('screenshot_shards', 0)
        base = {'component': item['id'], 'runner': machines['linux'], 'shard': ''}
        if shards:
            lanes.extend({**base, 'shard': f'{number}/{shards}'} for number in range(1, shards + 1))
        else:
            lanes.append(base)
    return lanes


def plan(config, is_private=None, is_trusted=None):
    pins = toolchains.load()
    components = config.components
    machines = runners(private() if is_private is None else is_private)
    run_trusted = trusted() if is_trusted is None else is_trusted
    lanes = [lane for item in components for lane in _lanes(item, config.root, machines, run_trusted)]
    emulators = []
    for item in components:
        emulator = item.get('emulator', {})
        emulators += _emulators(item, 'api_levels')
        shards = emulator.get('shards')
        for device in emulator.get('managed_devices', []):
            for variant in emulator.get('variants') or ['debug']:
                if shards:
                    emulators += [{'component': item['id'], 'api_level': '', 'variant': variant,
                                   'device': device, 'profile': '', 'shard': f'{index}/{shards}'}
                                  for index in range(1, shards + 1)]
                else:
                    emulators.append({'component': item['id'], 'api_level': '', 'variant': variant,
                                      'device': device, 'profile': ''})
    app_store = any(packaged(item) and item['distribution'] == 'app-store' for item in components)
    candidate_runner = machines['mac'] if any(lane['apple'] for lane in lanes) else machines['linux']
    # Candidate skips checks for non-packaged privileged components (already verified in their
    # hosted lane), so only a packaged privileged component must stay on hosted xcode-27.
    has_privileged_packaged = any(item.get('privileged') and packaged(item) for item in components)
    candidate_spare_runner = (pins['runners']['macos']
                              if candidate_runner == pins['xcode_runner'] and run_trusted and not has_privileged_packaged
                              else candidate_runner)
    return {
        'lanes': lanes,
        'emulators': emulators,
        'play_apps': _play_apps(config),
        'candidate': any(packaged(item) and item['distribution'] in DELIVERED for item in components),
        'apple': any(lane['apple'] for lane in lanes),
        'node_lanes': any(lane['node'] for lane in lanes),
        'java_lanes': any(lane['java'] for lane in lanes),
        'app_store': app_store,
        'direct': any(item.get('distribution') == 'direct' for item in components),
        'google_cloud': uses_google_cloud(config),
        'health': any(item.get('health_url') or judged_by_vitals(item) or collected(item) for item in components),
        'health_access': any(item.get('health_access') for item in components),
        'codeql': sorted({CODEQL[item['kind']] for item in components if item['kind'] in CODEQL}),
        # Each job's machine, as the JSON its runs-on reads with fromJSON.
        'linux_runner': machines['linux'],
        'emulator_runner': machines['linux_x64'],
        'mac_runner': machines['mac'],
        # The candidate builds every packaged component on one machine, which is a Mac when any is Apple.
        'candidate_runner': candidate_runner,
        'candidate_spare_runner': candidate_spare_runner,
        # Promotion moves reviewed bytes. Only the App Store upload needs Apple's tools, so a direct
        # download never waits for a Mac.
        'promote_runner': machines['mac'] if app_store else machines['linux'],
        # The signed installer copies the app into /Applications, which a pool's job account
        # cannot write, so it stays on the hosted Xcode image.
        'installer_runner': pins['xcode_runner'],
    }


def outputs(config):
    result = plan(config)
    every_version = [job for item in config.components for job in _emulators(item, 'daily_api_levels')]
    scenarios = [job for item in config.components for job in _daily_scenarios(item)]
    # Left out of every other run, so a product without daily versions gets the plan it always had.
    if (every_version or scenarios) and daily.due(config['repository']):
        if every_version:
            result['daily_emulators'] = every_version
        if scenarios:
            result['daily_scenarios'] = scenarios
    if os.environ.get('STUDIO_ACTION') == 'screenshots-record':
        machines = runners(private())
        result['screenshot_record_lanes'] = _screenshot_record_lanes(config, machines)
    result['lanes'], result['passed_run'] = passed.remaining(config['repository'], result['lanes'])
    if result['passed_run']:
        append_step_summary(f'Pull request run {result["passed_run"]} already passed the other lanes with exactly these files.')
    values = {key: json.dumps(value, separators=(',', ':'))
              if isinstance(value, list) or key.endswith('_runner') else value if key == 'passed_run' else str(value).lower()
              for key, value in result.items()}
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as target:
            target.writelines(f'{key}={value}\n' for key, value in values.items())
    return values


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    arguments = parser.parse_args(argv)
    print(json.dumps(outputs(load_config(arguments.root / 'studio.yaml')), indent=2))


if __name__ == '__main__':
    main()
