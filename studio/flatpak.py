"""Flatpak desktop apps in Rust, checked and bundled inside the Flatpak SDK they ship on.

The product's Flatpak manifest is a native project file, like an Xcode project or a
Gradle build. The engine reads its app ID, runtime and modules, and conformance holds
its runtime branch to the pin in studio/toolchains.json.
"""
import hashlib
import json
from pathlib import Path
import subprocess

import yaml

from . import toolchains
from .config import ConfigError
from .toolchains import lint_config, tool_path

FLATHUB = 'https://dl.flathub.org/repo/flathub.flatpakrepo'
RUNTIMES = {'org.gnome.Platform': ('org.gnome.Sdk', 'gnome'), 'org.freedesktop.Platform': ('org.freedesktop.Sdk', 'freedesktop')}
RUST_EXTENSION = 'org.freedesktop.Sdk.Extension.rust-stable'
# GTK tests need a display; CI has none.
DISPLAY = ['xvfb-run', '-a', '-s', '-screen 0 1280x800x24']


def manifest_path(component, cwd):
    return Path(cwd) / component['manifest']


def manifest(component, cwd):
    path = manifest_path(component, cwd)
    try:
        text = path.read_text()
        data = json.loads(text) if path.suffix == '.json' else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigError(f'Cannot read the Flatpak manifest {component["manifest"]}: {error}') from None
    if not isinstance(data, dict) or not isinstance(data.get('modules'), list) or not data['modules']:
        raise ConfigError(f'{component["manifest"]} must be a Flatpak manifest with modules')
    return data


def app_id(data):
    identifier = data.get('id') or data.get('app-id')
    if not isinstance(identifier, str) or not identifier:
        raise ConfigError('The Flatpak manifest must name its app id')
    return identifier


def runtime_problem(data):
    """Why this manifest's runtime differs from the standard, or None."""
    runtime = data.get('runtime')
    if runtime not in RUNTIMES:
        return f'runs on {runtime}; the standard runtimes are {", ".join(sorted(RUNTIMES))}'
    sdk, pin = RUNTIMES[runtime]
    expected = toolchains.load()['flatpak'][pin]
    if str(data.get('runtime-version')) != expected:
        return f'pins runtime-version {data.get("runtime-version")}; the standard is {expected}'
    if data.get('sdk') != sdk:
        return f'builds with {data.get("sdk")}; {runtime} builds with {sdk}'
    return None


def _refs(data):
    problem = runtime_problem(data)
    if problem:
        raise ConfigError(f'The Flatpak manifest {problem}')
    version = str(data['runtime-version'])
    extensions = toolchains.load()['flatpak']['freedesktop']
    return [f'{data["runtime"]}//{version}', f'{data["sdk"]}//{version}',
            *(f'{name}//{extensions}' for name in data.get('sdk-extensions', []))]


def _state(cwd):
    """Build state outside the checkout: manifests copy the component directory into the build."""
    key = hashlib.sha256(str(Path(cwd).resolve()).encode()).hexdigest()[:16]
    return toolchains.cache_root().parent / 'flatpak' / key


def _arch():
    return subprocess.run(['flatpak', '--default-arch'], capture_output=True, text=True, check=True).stdout.strip()


def bundle_path(component, cwd, arch):
    return _state(cwd) / 'bundles' / f'{app_id(manifest(component, cwd))}-{arch}.flatpak'


def setup_commands(component, cwd):
    return [['flatpak', 'remote-add', '--user', '--if-not-exists', 'flathub', FLATHUB],
            ['flatpak', 'install', '--user', '--noninteractive', '-y', 'flathub', *_refs(manifest(component, cwd))]]


def _sources(cwd, suffix, generated):
    return toolchains.sources(cwd, suffix, generated)


def _in_sdk(cwd, *command, options=()):
    state = _state(cwd)
    rust = toolchains.rust_home()
    return ['flatpak', 'build', '--share=network', f'--filesystem={Path(cwd).resolve()}',
            f'--filesystem={toolchains.cache_root().parent}',
            f'--env=PATH={rust / "cargo/bin"}:/app/bin:/usr/bin',
            f'--env=CARGO_HOME={rust / "cargo"}', f'--env=RUSTUP_HOME={rust / "rustup"}',
            f'--env=RUSTUP_TOOLCHAIN={toolchains.load()["rust"]["version"]}',
            f'--env=CARGO_TARGET_DIR={state / "target"}', *options, str(state / 'sdk'), *command]


def check_commands(component, cwd, generated=()):
    cwd = Path(cwd)
    data = manifest(component, cwd)
    _refs(data)
    if not (cwd / 'Cargo.toml').is_file():
        raise ConfigError(f'{component["id"]} is a Rust Flatpak app and needs Cargo.toml in {component["path"]}')
    state = _state(cwd)
    cargo = str((cwd / 'Cargo.toml').resolve())
    commands = []
    scripts = _sources(cwd, '.sh', generated)
    if scripts:
        commands.append([tool_path('shellcheck'), '--rcfile', lint_config('shellcheckrc'), '--', *scripts])
    last = data['modules'][-1]
    name = last.get('name') if isinstance(last, dict) else None
    if not name:
        raise ConfigError('The last module of the Flatpak manifest must be the app, with a name')
    commands.append(['flatpak-builder', '--force-clean', '--disable-rofiles-fuse', '--build-only', f'--stop-at={name}',
                     f'--state-dir={state / "builder"}', str(state / 'sdk'), str(manifest_path(component, cwd).resolve())])
    commands.append(_in_sdk(cwd, 'cargo', 'fmt', '--manifest-path', cargo, '--check', '--', '--config-path', lint_config('rustfmt.toml')))
    clippy = f'--env=CLIPPY_CONF_DIR={Path(lint_config("clippy.toml")).parent}'
    commands.append(_in_sdk(cwd, 'cargo', 'clippy', '--manifest-path', cargo, '--locked', '--all-targets', '--', '-D', 'warnings',
                            options=[clippy]))
    if last.get('buildsystem') == 'meson' and (cwd / 'meson.build').is_file():
        meson_dir = state / 'meson'
        config_opts = [str(opt) for opt in last.get('config-opts', [])]
        commands.append(['rm', '-rf', str(meson_dir)])
        commands.append(_in_sdk(cwd, 'meson', 'setup', '--prefix=/app', *config_opts, str(meson_dir), str(cwd.resolve())))
        commands.append(_in_sdk(cwd, 'meson', 'compile', '-C', str(meson_dir)))
        commands.append([*DISPLAY, *_in_sdk(cwd, 'meson', 'test', '-C', str(meson_dir), '--print-errorlogs', options=['--socket=x11'])])
    else:
        commands.append([*DISPLAY, *_in_sdk(cwd, 'cargo', 'test', '--manifest-path', cargo, '--locked', options=['--socket=x11'])])
    commands.append(_in_sdk(cwd, 'cargo', 'doc', '--manifest-path', cargo, '--locked', '--no-deps', '--document-private-items',
                            options=['--env=RUSTDOCFLAGS=-D warnings']))
    blueprints = _sources(cwd, '.blp', generated)
    if blueprints:
        commands.append(_in_sdk(cwd, 'blueprint-compiler', 'format', *(str(cwd.resolve() / path) for path in blueprints)))
    return commands


def build(component, cwd, runner):
    """Build the manifest with its tests, validate what it exports and bundle it for this architecture."""
    cwd = Path(cwd)
    data = manifest(component, cwd)
    refs = _refs(data)
    state = _state(cwd)
    output = state / 'build'
    arch = _arch()
    commands = []

    def step(command):
        if runner(command, cwd):
            raise RuntimeError(f'build failed for component {component["id"]}')
        commands.append(command)

    step([*DISPLAY, 'flatpak-builder', '--force-clean', '--disable-rofiles-fuse', f'--state-dir={state / "builder"}',
          f'--repo={state / "repo"}', str(output), str(manifest_path(component, cwd).resolve())])
    desktop = sorted((output / 'files/share/applications').glob('*.desktop'))
    metainfo = sorted((output / 'files/share/metainfo').glob('*.xml'))
    if not desktop or not metainfo:
        raise RuntimeError(f'{component["id"]} exports no desktop file or AppStream metainfo')
    sdk = refs[1]
    for path in desktop:
        step(['flatpak', 'run', '--command=desktop-file-validate', f'--filesystem={output}:ro', sdk, str(path)])
    for path in metainfo:
        step(['flatpak', 'run', '--command=appstreamcli', f'--filesystem={output}:ro', sdk, 'validate', '--no-net',
              '--override=cid-maybe-not-rdns=pedantic', str(path)])
    bundle = bundle_path(component, cwd, arch)
    bundle.parent.mkdir(parents=True, exist_ok=True)
    step(['flatpak', 'build-bundle', f'--runtime-repo={FLATHUB}', f'--arch={arch}', str(state / 'repo'), str(bundle), app_id(data)])
    return commands
