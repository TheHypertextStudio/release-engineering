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


# Hosted Linux and Windows runner labels. A Flatpak bundle builds natively on each architecture
# it ships for. Apple lanes run on the Xcode image that studio/toolchains.json pins instead.
LINUX = 'ubuntu-latest'
WINDOWS = 'windows-latest'
FLATPAK_ARCHITECTURES = {'x86_64': LINUX, 'aarch64': 'ubuntu-24.04-arm'}


def _lanes(item, root):
    lane = {'component': item['id'], 'kind': item['kind'],
            'apple': item['kind'] in toolchains.APPLE or item.get('platform') == 'macos',
            'java': item['kind'] == 'gradle',
            'node': uses_node(item, root / item['path']),
            'flatpak': item['kind'] == 'flatpak',
            'dotnet': item['kind'] == 'dotnet',
            'services': bool(item.get('services')),
            # A tap needs a Mac but no Xcode project, so it keeps apple off and names the pinned Mac image.
            'runner': toolchains.load()['xcode_runner'] if item['kind'] == 'homebrew-tap' else LINUX}
    if item['kind'] == 'dotnet':
        lane['runner'] = WINDOWS
    if item['kind'] == 'flatpak':
        return [{**lane, 'arch': arch, 'runner': runner} for arch, runner in FLATPAK_ARCHITECTURES.items()]
    return [lane]


def plan(config):
    components = config.components
    lanes = [lane for item in components for lane in _lanes(item, config.root)]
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
        'health': any(item.get('health_url') or judged_by_vitals(item) for item in components),
        'health_access': any(item.get('health_access') for item in components),
        'codeql': sorted({CODEQL[item['kind']] for item in components if item['kind'] in CODEQL}),
    }


def outputs(config):
    result = plan(config)
    values = {key: json.dumps(value, separators=(',', ':')) if isinstance(value, list) else str(value).lower()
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
