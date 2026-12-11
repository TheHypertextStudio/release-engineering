"""Turn studio.yaml facts into the job matrix product.yml runs."""
import argparse
import json
import os
from pathlib import Path

from . import toolchains
from .config import load_config
from .health import judged_by_vitals

DELIVERED = {'direct', 'app-store', 'play', 'maven', 'npm', 'workers', 'cloud-run'}


def plan(config):
    components = config.components
    lanes = [{'component': item['id'], 'kind': item['kind'],
              'apple': item['kind'] in toolchains.APPLE,
              'java': item['kind'] == 'gradle',
              'node': item['kind'] in toolchains.WEB,
              'services': bool(item.get('services'))} for item in components]
    emulators = []
    for item in components:
        emulator = item.get('emulator', {})
        variants = emulator.get('variants')
        emulators += [{'component': item['id'], 'api_level': level, 'variant': variant, 'device': ''}
                      for level in emulator.get('api_levels', []) for variant in variants or ['']]
        emulators += [{'component': item['id'], 'api_level': '', 'variant': variant, 'device': device}
                      for device in emulator.get('managed_devices', []) for variant in variants or ['debug']]
    return {
        'lanes': lanes,
        'emulators': emulators,
        'candidate': any(item.get('distribution') in DELIVERED for item in components),
        'apple': any(lane['apple'] for lane in lanes),
        'node_lanes': any(lane['node'] for lane in lanes),
        'java_lanes': any(lane['java'] for lane in lanes),
        'app_store': any(item.get('distribution') == 'app-store' for item in components),
        'direct': any(item.get('distribution') == 'direct' for item in components),
        'health': any(item.get('health_url') or judged_by_vitals(item) for item in components),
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
