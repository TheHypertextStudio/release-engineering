"""Turn studio.yaml facts into the job matrix product.yml runs."""
import argparse
import json
import os
from pathlib import Path

from . import toolchains
from .config import load_config, packaged
from .health import judged_by_vitals
from .lifecycle import uses_node

# CodeQL languages it analyzes without building, by component kind. Swift and
# Kotlin need a traced build, so they stay out until a lane can afford one.
CODEQL = {kind: 'javascript-typescript' for kind in toolchains.WEB}
DELIVERED = {'direct', 'app-store', 'play', 'maven', 'npm', 'workers', 'cloud-run'}


# Hosted runner labels. Public repositories run every job on these, because GitHub charges no
# minutes for them. Windows and the x86_64 Flatpak have no Studio pool, so they stay hosted
# everywhere. Apple lanes on hosted runners use the Xcode image studio/toolchains.json pins.
LINUX = 'ubuntu-latest'
# Kinds whose lanes build and test a whole Xcode app.
APP_KINDS = {'macos', 'ios'}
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
    """Whether this run's code comes from the repository itself, from STUDIO_FORK_PULL_REQUEST.

    Only an explicit `false` is trusted. A pull request from a fork, or a run whose origin is
    unknown, never runs on a Studio machine.
    """
    value = os.environ.get('STUDIO_FORK_PULL_REQUEST', '') if value is None else value
    return str(value).strip().lower() == 'false'


_trusted = trusted


def runners(is_private, is_trusted=False):
    """The runs-on value for each kind of machine a job needs.

    A private repository pays for every hosted minute, so its jobs run on the Studio's
    self-hosted pools, which studio/toolchains.json names once. Android builds take the Linux
    pool: the pinned Android Gradle Plugin fetches Google's own Linux ARM64 aapt2. A public
    repository's Xcode app lanes take the hosted Xcode image. GitHub runs only a few hosted
    Macs per organization at once, so a trusted run's other Mac lanes take the Studio's Mac
    pool, which admits public repositories. Release jobs keep their hosted machines.
    """
    pins = toolchains.load()
    if is_private:
        pools = pins['runners']
        return {'linux': pools['linux'], 'mac': pools['macos'], 'mac_lane': pools['macos']}
    mac_lane = pins['runners']['macos'] if is_trusted else pins['xcode_runner']
    return {'linux': LINUX, 'mac': pins['xcode_runner'], 'mac_lane': mac_lane}


def _lanes(item, root, machines):
    lane = {'component': item['id'], 'kind': item['kind'],
            'apple': item['kind'] in toolchains.APPLE or item.get('platform') == 'macos',
            'java': item['kind'] == 'gradle',
            'node': uses_node(item, root / item['path']),
            'flatpak': item['kind'] == 'flatpak',
            'dotnet': item['kind'] == 'dotnet',
            'services': bool(item.get('services')),
            'runner': machines['linux']}
    if lane['apple']:
        # A Studio guest runs as an account without sudo, so a component whose tests need root
        # keeps the hosted Xcode image. Xcode app lanes take the general Mac machine, and the
        # lighter Mac lanes take the Mac lane machine, so a public repository's Mac work spreads
        # over the hosted Macs and the Studio pool instead of queueing for one of them.
        if item.get('privileged'):
            lane['runner'] = toolchains.load()['xcode_runner']
        elif item['kind'] in APP_KINDS:
            lane['runner'] = machines['mac']
        else:
            lane['runner'] = machines['mac_lane']
    if item['kind'] == 'homebrew-tap':
        # Tap acceptance installs casks into /Applications, which only a hosted Mac may change.
        lane['runner'] = toolchains.load()['xcode_runner']
    if item['kind'] == 'dotnet':
        lane['runner'] = WINDOWS
    if item['kind'] == 'flatpak':
        arm = machines['linux'] if isinstance(machines['linux'], dict) else FLATPAK_ARCHITECTURES['aarch64']
        return [{**lane, 'arch': 'x86_64', 'runner': FLATPAK_ARCHITECTURES['x86_64']},
                {**lane, 'arch': 'aarch64', 'runner': arm}]
    return [lane]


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


def plan(config, is_private=None, trusted=None):
    components = config.components
    machines = runners(private() if is_private is None else is_private,
                       _trusted() if trusted is None else trusted)
    lanes = [lane for item in components for lane in _lanes(item, config.root, machines)]
    emulators = []
    for item in components:
        emulator = item.get('emulator', {})
        variants = emulator.get('variants')
        # Without a profile the emulator boots a small generic screen that no
        # product targets; pixel_2 is the phone the products tested on before.
        profile = emulator.get('profile', 'pixel_2')
        emulators += [{'component': item['id'], 'api_level': level, 'variant': variant, 'device': '', 'profile': profile}
                      for level in emulator.get('api_levels', []) for variant in variants or ['']]
        emulators += [{'component': item['id'], 'api_level': '', 'variant': variant, 'device': device, 'profile': ''}
                      for device in emulator.get('managed_devices', []) for variant in variants or ['debug']]
    return {
        'lanes': lanes,
        'emulators': emulators,
        'candidate': any(packaged(item) and item['distribution'] in DELIVERED for item in components),
        'apple': any(lane['apple'] for lane in lanes),
        'node_lanes': any(lane['node'] for lane in lanes),
        'java_lanes': any(lane['java'] for lane in lanes),
        'app_store': any(packaged(item) and item['distribution'] == 'app-store' for item in components),
        'direct': any(item.get('distribution') == 'direct' for item in components),
        'google_cloud': uses_google_cloud(config),
        'health': any(item.get('health_url') or judged_by_vitals(item) for item in components),
        'health_access': any(item.get('health_access') for item in components),
        'codeql': sorted({CODEQL[item['kind']] for item in components if item['kind'] in CODEQL}),
        # Each job's machine, as the JSON its runs-on reads with fromJSON.
        'linux_runner': machines['linux'],
        'mac_runner': machines['mac'],
        # The candidate builds every packaged component on one machine, which is a Mac when any is Apple.
        'candidate_runner': machines['mac'] if any(lane['apple'] for lane in lanes) else machines['linux'],
        'promote_runner': machines['mac'] if any(lane['apple'] for lane in lanes) else machines['linux'],
        # The signed installer copies the app into /Applications, which a pool's job account
        # cannot write, so it stays on the hosted Xcode image.
        'installer_runner': toolchains.load()['xcode_runner'],
    }


def outputs(config):
    result = plan(config)
    values = {key: json.dumps(value, separators=(',', ':'))
              if isinstance(value, list) or key.endswith('_runner') else str(value).lower()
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
