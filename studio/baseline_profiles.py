"""Baseline Profiles: the code Android compiles at install, so an app is fast from its first launch."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import zipfile

from . import toolchains
from .config import ConfigError

DIRECTORY = 'src/main/generated/baselineProfiles'
PROFILES = ('baseline-prof.txt', 'startup-prof.txt')
COMPILED = 'BUNDLE-METADATA/com.android.tools.build.profiles/baseline.prof'
R8_REPORT = 'BUNDLE-METADATA/com.android.tools/r8.json'
# Android ignores a compiled profile of 1.5 MB or more.
MAXIMUM_BYTES = 1_500_000
# A profile that names this much code the app no longer has was recorded for screens people no longer see.
STALE_SHARE = 0.1
# Recording builds the app unminified and runs an emulator, which can take 15 GB the first time.
GIGABYTE = 10**9
SPACE_TO_START = 20 * GIGABYTE
SPACE_TO_CONTINUE = 8 * GIGABYTE
SPACE_CHECK_SECONDS = 5
REMEDY = 'record it with ./run baseline-profile and commit the result'


def required(component):
    """Every app that ships through Play carries a profile. There is no setting to turn this off."""
    return component['kind'] == 'gradle' and component.get('distribution') == 'play'


def _build_file(module):
    for name in ('build.gradle.kts', 'build.gradle'):
        if (module / name).is_file():
            return (module / name).read_text(errors='replace')
    return ''


def _namespace(module):
    match = re.search(r'''(?m)^\s*namespace\s*=?\s*["']([\w.]+)["']''', _build_file(module))
    if match:
        return match.group(1)
    raise ConfigError(f'{module.name} has a Baseline Profile but its build file declares no namespace')


def committed(root, component):
    """The baseline-prof.txt of each app module in this component that has recorded either profile."""
    base = (Path(root) / component['path']).resolve()
    # An app module sits at most two directories below its component, as in app/wear.
    return sorted({path.with_name(PROFILES[0]) for depth in ('', '*/', '*/*/') for name in PROFILES
                   for path in base.glob(f'{depth}{DIRECTORY}/{name}')})


def check_committed(root, component):
    """The app's own code is in both committed profiles; libraries alone would leave its screens uncompiled."""
    paths = committed(root, component)
    if not paths:
        raise ConfigError(f'{component["id"]} has no Baseline Profile; {REMEDY}')
    for path in paths:
        module = path.parents[4]
        # Without this in the app's own build, only the recording reads src/main and a release silently omits the profile.
        if not re.search(r'(?m)^\s*mergeIntoMain\s*=\s*true\b', _build_file(module)):
            raise ConfigError(f'{component["id"]} leaves its Baseline Profile out of releases; '
                              f'set baselineProfile {{ mergeIntoMain = true }} in the {module.name} build file')
        rule = f'L{_namespace(module).replace(".", "/")}/'
        for name in PROFILES:
            profile = path.with_name(name)
            if not profile.is_file():
                raise ConfigError(f'{component["id"]} has no {name}; {REMEDY}')
            if rule not in profile.read_text():
                raise ConfigError(f'{component["id"]} has a {name} without any of the app\'s own code; {REMEDY}')


def _declared(root, tracked):
    """The JVM names of the classes the app's Kotlin and Java sources declare."""
    names = set()
    for name in tracked:
        path = Path(root) / name
        if path.suffix not in {'.kt', '.java'} or not path.is_file():
            continue
        text = path.read_text(errors='replace')
        package = re.search(r'(?m)^\s*package\s+([\w.]+)', text)
        if package:
            prefix = package.group(1).replace('.', '/')
            # Kotlin puts top-level functions, which is most of Compose, in a class named after the file.
            names.add(f'{prefix}/{path.stem}Kt')
            names.update(f'{prefix}/{item}' for item in re.findall(r'\b(?:class|interface|object)\s+(\w+)', text))
    return names


def removed_code(root, component, tracked):
    """How many of the app's own classes the committed profile names, and which are gone from its sources."""
    recorded = set()
    for path in committed(root, component):
        package = _namespace(path.parents[4]).replace('.', '/')
        recorded.update(re.findall(rf'(?m)^[HSP]*L({re.escape(package)}/[\w/]+)', path.read_text()))
    # Hilt and Room put an underscore in what they generate; R, BuildConfig and Compose's holders have no source either.
    recorded = {item for item in recorded if '_' not in item
                and not item.endswith(('/R', '/BuildConfig', '/ComposableSingletons'))}
    return len(recorded), sorted(recorded - _declared(root, tracked))


def staleness(root, component, tracked):
    """A sentence for the person changing the app, or None while the profile still matches it."""
    total, removed = removed_code(root, component, tracked)
    if not total or len(removed) / total < STALE_SHARE:
        return None
    return (f'{component["id"]}: {len(removed)} of the {total} classes in its Baseline Profile are gone from the app, '
            'so its first launches are getting slower. Record it again with ./run baseline-profile')


def verify_bundle(path):
    """The shipping bundle carries the compiled profile, and R8 ordered its code for startup."""
    with zipfile.ZipFile(path) as bundle:
        names = set(bundle.namelist())
        if COMPILED not in names:
            raise ValueError('The release bundle has no compiled Baseline Profile')
        size = bundle.getinfo(COMPILED).file_size
        if size >= MAXIMUM_BYTES:
            raise ValueError(f'The compiled Baseline Profile is {size} bytes; Android ignores one of {MAXIMUM_BYTES} or more')
        report = json.loads(bundle.read(R8_REPORT)) if R8_REPORT in names else {}
    if not any(dex.get('startup') for dex in report.get('dexFiles', [])):
        raise ValueError('R8 did not order the release bundle for startup; the release build must minify with R8 '
                         'and read the committed startup profile')


def record(command, cwd):
    """Run the recording, and stop it before it fills a disk that people and other builds also use."""
    # The build writes beside the app; Gradle's caches and the emulator are in the home folder.
    places = (Path(cwd), Path.home())

    def free():
        return min(shutil.disk_usage(place).free for place in places)

    if free() < SPACE_TO_START:
        raise ConfigError(f'Recording a Baseline Profile needs {SPACE_TO_START // GIGABYTE} GB of free disk space, '
                          f'and this computer has {free() // GIGABYTE} GB. Free some space, or record on another computer')
    env = toolchains.environment()
    if env.get('ANDROID_HOME'):
        # Gradle can't set up its emulator when the path to the Android SDK is a link.
        env['ANDROID_HOME'] = str(Path(env['ANDROID_HOME']).resolve())
    recording = subprocess.Popen(command, cwd=cwd, env=env)
    try:
        while True:
            try:
                return recording.wait(timeout=SPACE_CHECK_SECONDS)
            except subprocess.TimeoutExpired:
                if free() < SPACE_TO_CONTINUE:
                    raise ConfigError(f'Stopped the recording because less than {SPACE_TO_CONTINUE // GIGABYTE} GB '
                                      'of disk space was left. Free some space and record again') from None
    finally:
        if recording.poll() is None:
            # Gradle cancels the build and shuts down its emulator when the command that started it ends.
            recording.terminate()
            recording.wait()
