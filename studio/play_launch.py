"""Google Play launch: open the app Play made on an emulator and fail if it crashes on startup.

Device tests run a debug build. This installs the shrunk, signed APKs that testers get, with whatever Play changed.
"""
import argparse
import functools
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from . import play_text
from .play import Client, tracks

# Long enough for the first screens to draw on a cold emulator that renders in software.
WATCH_SECONDS = 25
LAUNCHES = 2
DENSITIES = ('xxhdpi', 'xhdpi', 'xxxhdpi', 'hdpi', 'tvdpi', 'mdpi', 'ldpi')
# A crash names its process in its first lines. Reading on would match later, unrelated system messages.
CRASH_HEAD, CRASH_SHOWN = 15, 60
CRASH = re.compile(r'FATAL EXCEPTION|Fatal signal|ANR in')


class LaunchError(RuntimeError):
    """Play's copy of the app could not be installed, or it crashed on startup."""


def adb(*arguments, timeout=120, check=True):
    result = subprocess.run(['adb', *arguments], capture_output=True, text=True, timeout=timeout, check=False)
    if check and result.returncode:
        raise LaunchError(f'adb {arguments[0]} failed: {(result.stderr or result.stdout).strip()}')
    return result.stdout


def _config(split):
    return split.get('splitId', '').rpartition('config.')[2]


def pick_splits(key, *, language='en', processor='x86_64'):
    """Choose the APKs Play would send an emulator: the app's base, its language, its processor and one density."""
    # Google advises trying an app without its automatic protection, which stops installs from outside Play.
    splits = key.get('unprotectedGeneratedSplitApks') or key.get('generatedSplitApks', [])
    # A device takes the highest variant that fits it, and an emulator runs a current Android.
    newest = max((split.get('variantId', 0) for split in splits), default=0)
    base = [split for split in splits if split.get('variantId', 0) == newest and split.get('moduleName', 'base') == 'base']
    chosen = [split for split in base if not split.get('splitId')]
    if not chosen:
        raise LaunchError('Google Play generated no base APK to install')
    configs = {_config(split): split for split in base if split.get('splitId')}
    processors = [name for name in configs if re.fullmatch(r'armeabi.*|arm64_v8a|x86(_64)?|riscv64', name)]
    if processors and processor not in processors:
        raise LaunchError(f'Google Play generated no {processor} APK, so an emulator cannot run the app')
    density = next((name for name in DENSITIES if name in configs), None)
    return [*chosen, *(configs[name] for name in (language, processor, density) if name in configs)]


def newest_internal(component, client):
    """The version code internal testers get now."""
    codes = [code for track in tracks(component, client=client)['tracks'] if track['track'] == 'internal'
             for release in track['releases'] for code in release['version_codes']]
    if not codes:
        raise LaunchError(f'No internal testing release holds {component["application_id"]}')
    return max(codes)


def without_archived(key, download):
    """Leave out the placeholder Play makes for an archived app, which opens Google Play instead of the app."""
    def kept(splits):
        return [split for split in splits if split.get('splitId') or not play_text.is_archived(download(split))]
    return {name: kept(key.get(name, [])) for name in ('unprotectedGeneratedSplitApks', 'generatedSplitApks')}


def install(component, code, client, *, wait=0):
    path, keys = play_text.generated_apks(component, code, client=client, wait=wait)

    @functools.cache
    def fetch(identifier):
        return client.download(f'{path}/downloads/{identifier}:download')

    key = without_archived(keys[0], lambda split: fetch(split['downloadId']))
    with tempfile.TemporaryDirectory(prefix='studio-play-app-') as directory:
        files = []
        chosen = pick_splits(key)
        print('studio: installing ' + ', '.join(split.get('splitId') or 'base' for split in chosen)
              + f' of {component["application_id"]} {code}', file=sys.stderr, flush=True)
        for index, split in enumerate(chosen):
            target = Path(directory) / f'{index}.apk'
            target.write_bytes(fetch(split['downloadId']))
            files.append(str(target))
        adb('install-multiple', '-r', *files, timeout=300)


def crash_of(application, log):
    """Return the crash log's part about the application, or nothing when other apps crashed."""
    blocks = re.split(r'(?=^.*(?:FATAL EXCEPTION|Fatal signal|ANR in))', log, flags=re.MULTILINE)
    named = re.compile(rf'(?:Process: |>>> |ANR in ){re.escape(application)}(?![\w.])')
    for lines in (block.strip().splitlines() for block in blocks if CRASH.search(block)):
        if named.search('\n'.join(lines[:CRASH_HEAD])):
            return '\n'.join(lines[:CRASH_SHOWN])
    return ''


def open_app(application, *, sleep=time.sleep):
    """Open the app from its launcher icon twice, each time as a new process, and fail if either one ends."""
    for attempt in range(1, LAUNCHES + 1):
        adb('shell', 'am', 'force-stop', application)
        adb('logcat', '-b', 'crash,system', '-c')
        adb('shell', 'monkey', '-p', application, '-c', 'android.intent.category.LAUNCHER', '1')
        sleep(WATCH_SECONDS)
        crash = crash_of(application, adb('logcat', '-b', 'crash,system', '-d'))
        if crash:
            raise LaunchError(f'{application} crashed on start {attempt}:\n{crash}')
        # pidof answers with a failure when nothing runs, which is the finding here.
        if not adb('shell', 'pidof', application, check=False).strip():
            raise LaunchError(f'{application} closed by itself on start {attempt}')


def main(argv=None):
    """Install and open Play's copy of the app on the connected emulator."""
    parser = argparse.ArgumentParser(prog='python -m studio.play_launch', description=main.__doc__)
    parser.add_argument('--application-id', required=True)
    parser.add_argument('--version-code', type=int, help='defaults to the newest internal testing release')
    options = parser.parse_args(argv)
    client = Client(os.environ.get('PLAY_ACCESS_TOKEN'))
    component = {'id': options.application_id, 'application_id': options.application_id}
    try:
        code = options.version_code or newest_internal(component, client)
        install(component, code, client, wait=play_text.READY_SECONDS)
        open_app(options.application_id)
    except (LaunchError, play_text.PlayTextError) as error:
        print(f"studio: Google Play's copy did not start: {error}", file=sys.stderr)
        return 1
    print(f"studio: Google Play's copy of {options.application_id} {code} opened {LAUNCHES} times without a crash")
    return 0


if __name__ == '__main__':
    sys.exit(main())
