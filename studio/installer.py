"""Install a candidate's signed DMG on a clean Mac the way a customer would, then check it.

The lane copies the app out of the DMG with Finder's own semantics, asks Gatekeeper to
assess it, checks the notarization ticket, compares the Sparkle feed and key with the
declared ones and launches it by bundle identifier. It uses only the reviewed bytes.
"""
import hashlib
import json
from pathlib import Path
import plistlib
import subprocess
import tempfile
import time


class InstallerError(RuntimeError):
    pass


def _run(command, **kwargs):
    return subprocess.run(command, check=True, capture_output=True, text=True, **kwargs).stdout


def _dmg(candidate_root, component):
    manifest = json.loads((candidate_root / 'candidate.json').read_text())
    entries = [entry for entry in manifest['artifacts'] if entry['component'] == component['id']
               and entry.get('channel') == 'direct' and entry['path'].endswith('.dmg')]
    if len(entries) != 1:
        raise InstallerError(f'Candidate holds no single DMG for {component["id"]}')
    path = candidate_root / entries[0]['path']
    if hashlib.sha256(path.read_bytes()).hexdigest() != entries[0]['sha256']:
        raise InstallerError(f'DMG digest differs from the candidate manifest: {path.name}')
    return path


def accept(config, candidate_root, *, runner=_run, applications=Path('/Applications'), settle=5):
    candidate_root = Path(candidate_root)
    sparkle = config['release'].get('macos', {}).get('sparkle', {})
    results = {}
    for component in config.components:
        if component['kind'] != 'macos' or component.get('distribution') != 'direct':
            continue
        dmg = _dmg(candidate_root, component)
        name = component.get('macos', {}).get('app_name') or component['scheme']
        installed = Path(applications) / f'{name}.app'
        with tempfile.TemporaryDirectory(prefix='studio-dmg-') as mount:
            runner(['hdiutil', 'attach', '-nobrowse', '-readonly', '-mountpoint', mount, str(dmg)])
            try:
                runner(['ditto', str(Path(mount) / f'{name}.app'), str(installed)])
            finally:
                runner(['hdiutil', 'detach', mount, '-force'])
        runner(['codesign', '--verify', '--deep', '--strict', '--verbose=2', str(installed)])
        runner(['spctl', '--assess', '--type', 'execute', '--verbose=2', str(installed)])
        runner(['xcrun', 'stapler', 'validate', str(installed)])
        info = plistlib.loads((installed / 'Contents/Info.plist').read_bytes())
        expected = {'CFBundleIdentifier': component['bundle_id'], 'SUFeedURL': sparkle.get('feed_url'),
                    'SUPublicEDKey': sparkle.get('public_key')}
        for key, value in expected.items():
            if info.get(key) != value:
                raise InstallerError(f'{key} in the installed app is {info.get(key)!r}, but studio.yaml declares {value!r}')
        runner(['open', '-n', '-b', component['bundle_id']])
        time.sleep(settle)
        if not runner(['pgrep', '-f', str(installed / 'Contents/MacOS')]).strip():
            raise InstallerError(f'{name} exited right after launch')
        results[component['id']] = {'state': 'passed', 'dmg': dmg.name}
    return results
