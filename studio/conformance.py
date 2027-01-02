"""The conformance gate: a product holds code, tests, studio.yaml and the canonical files."""
import hashlib
from importlib import resources
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from . import baseline_profiles, notes, readme_format, toolchains, versioning
from .config import load_config

CANONICAL = {'run': 'run', '.github/workflows/studio.yml': 'studio.yml'}
# The SHA-256 digests of prior canonical bytes a template change replaced. A product keeps
# passing on them until its next change recopies the file, so a new template never stops every
# product at once. Keep only digests the current engine still works with.
REPLACED = {
    'studio.yml': frozenset({
        '58ec854cf5562ae5d2ec7233aff287b78b96db0c8456cc26c13af868c94ea206',
        'f9b592a22fbee6b95ee838b4ff6672f479617881c4e5cde41ba3f82e30e1cd18',
    }),
}
FORBIDDEN = [re.compile(pattern) for pattern in (
    r'\.nvmrc', r'\.node-version', r'\.tool-versions', r'\.java-version', r'\.xcode-version', r'\.python-version',
    r'\.swift-version', r'\.sdkmanrc',
    r'\.swiftlint(?:-[\w-]+)?\.ya?ml', r'\.swiftformat',
    r'\.eslintrc(?:\.\w+)?', r'eslint\.config\.\w+',
    r'\.prettierrc(?:\.\w+)?', r'prettier\.config\.\w+', r'\.prettierignore',
    r'\.?ruff\.toml',
    r'rust-toolchain(?:\.toml)?', r'\.?clippy\.toml', r'\.?rustfmt\.toml', r'\.shellcheckrc',
    r'studio\.lock\.json',
)]
POLICY = re.compile(r'\bcodesign\b|\bnotarytool\b|\bstapler\b|\bgenerate_appcast\b|\bsign_update\b|\bappStoreVersionReleaseRequests\b|\bhdiutil\s+create\b|\bproductbuild\b|\baltool\b.*--upload|\bgcloud\s+run\s+(?:deploy|services\s+update-traffic)\b|\bwrangler\s+(?:deploy|publish|pages\s+deploy)\b|\bcf\s+deploy\b|\bvercel\s+deploy\b|\bpublishReleaseBundle\b|\bpromoteReleaseArtifact\b')
# Copies of standard code that product-standards once installed into products.
# ./run now formats, installs the Git hooks and checks commits itself.
VENDORED = re.compile(r'(?:\.hypertext|\.githooks)/.+|scripts/hypertext\.py'
                      r'|core/(?:format|git_policy|git_setup|gate|setup_files|runner|formatting)\.py')
SKIPPED = {'node_modules', '.git', 'build', '.build', 'DerivedData', 'dist', '.gradle', '.turbo', '.wrangler'}


def template(name):
    return resources.files('studio').joinpath('templates', name).read_bytes()


def _tracked(root):
    try:
        return subprocess.run(['git', 'ls-files', '--cached', '--others', '--exclude-standard'], cwd=root,
                              capture_output=True, text=True, check=True).stdout.splitlines()
    except (subprocess.CalledProcessError, OSError):
        return [str(path.relative_to(root)) for path in root.rglob('*')
                if path.is_file() and not SKIPPED & set(path.relative_to(root).parts)]


def _canonical_files(root):
    for relative, name in CANONICAL.items():
        path = root / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'Product requires the canonical {relative}; run ./run conform --fix to write it')
        data = path.read_bytes()
        if data == template(name):
            continue
        if hashlib.sha256(data).hexdigest() in REPLACED.get(name, ()):
            print(f'studio: {relative} is outdated; run ./run conform --fix to rewrite it', file=sys.stderr)
        else:
            raise ValueError(f'{relative} differs from the canonical templates/{name}; run ./run conform --fix to rewrite it')
    if not os.access(root / 'run', os.X_OK):
        raise ValueError('run must be executable; run ./run conform --fix to restore its mode')


def write_canonical_files(root):
    """Rewrite the launcher and the caller workflow from this engine's templates; return what changed.

    Every template change would otherwise fail the gate in every product until someone copied
    the files by hand, so the engine that owns the templates writes them.
    """
    root = Path(root)
    written = []
    for relative, name in CANONICAL.items():
        path = root / relative
        data = template(name)
        mode = 0o755 if relative == 'run' else 0o644
        current = path.is_file() and not path.is_symlink()
        if current and path.read_bytes() == data and (relative != 'run' or os.access(path, os.X_OK)):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        draft = path.with_name(f'.{path.name}.{os.getpid()}.studio')
        draft.write_bytes(data)
        draft.chmod(mode)
        os.replace(draft, path)
        written.append(relative)
    return written


def _workflows(root, paths):
    for name in paths:
        parts = Path(name).parts
        if parts[:2] == ('.github', 'workflows') and name != '.github/workflows/studio.yml':
            raise ValueError(f'Product workflows other than studio.yml are not allowed: {name}')
        if parts[:2] == ('.github', 'actions') or (parts[:1] == ('.github',) and Path(name).name in {'action.yml', 'action.yaml'}):
            raise ValueError(f'Product composite actions are not allowed: {name}')


def _forbidden(name):
    return any(pattern.fullmatch(Path(name).name) for pattern in FORBIDDEN)


def _package_manifest(path, name, web_root):
    try:
        manifest = json.loads(path.read_text())
    except (OSError, ValueError):
        return
    if not isinstance(manifest, dict):
        return
    if 'version' in manifest:
        versioning.validate_semver(manifest['version'], allow_prerelease=True, label=f'{name} version')
    expected = toolchains.package_manager()
    if isinstance(manifest.get('devEngines'), dict) and 'packageManager' in manifest['devEngines']:
        raise ValueError(f'{name} pins a package manager in devEngines; remove it, because packageManager is the one pin')
    if 'packageManager' in manifest or web_root:
        if manifest.get('packageManager') != expected:
            raise ValueError(f'{name} must declare packageManager {expected}, the standard pnpm; run ./run setup to write it')
    for _, package, declared, version in toolchains.product_package_pins(manifest):
        raise ValueError(f'{name} pins {package} {declared}; the standard is {version}; run ./run setup to write it')


def _toml_manifest(path, name, section):
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return
    table = data.get(section)
    if isinstance(table, dict) and 'version' in table and isinstance(table['version'], str):
        versioning.validate_semver(table['version'], allow_prerelease=True, label=f'{name} version')


def _gradle_versions(path, name):
    in_block_comment = False
    for raw_line in path.read_text(errors='replace').splitlines():
        line = raw_line.strip()
        if in_block_comment:
            if '*/' in line:
                in_block_comment = False
            continue
        if line.startswith('/*'):
            if '*/' not in line:
                in_block_comment = True
            continue
        if line.startswith('//'):
            continue
        match = re.match(r'''^(?:val\s+\w+\s*=\s*)?versionName\s*=?\s*["']([^"']+)["']''', line)
        if match and '$' not in match.group(1):
            versioning.validate_semver(match.group(1), allow_prerelease=False, label=f'{name} versionName')


def _gradle_wrapper(path, name):
    gradle = toolchains.load()['gradle']
    match = re.search(r'distributionUrl=.*gradle-([\d.]+)-(?:bin|all)\.zip', path.read_text())
    if not match or match.group(1) != gradle:
        raise ValueError(f'{name} must use the standard Gradle {gradle}')


def _global_json(path, name):
    try:
        sdk = json.loads(path.read_text()).get('sdk', {})
    except (OSError, ValueError, AttributeError):
        return
    expected = toolchains.load()['dotnet']
    if isinstance(sdk, dict) and 'version' in sdk and sdk['version'] != expected:
        raise ValueError(f'{name} pins the .NET SDK {sdk["version"]}; the standard is {expected}')


def _version_catalog(path, name):
    pins = toolchains.load()
    expected = {'kotlin': pins['kotlin'], 'agp': pins['android_gradle_plugin'], 'android-gradle-plugin': pins['android_gradle_plugin'],
                'androidxBenchmark': pins['androidx_benchmark']}
    for key, value in re.findall(r'(?m)^\s*([\w-]+)\s*=\s*["\']([^"\']+)["\']', path.read_text()):
        if key in expected and value != expected[key]:
            raise ValueError(f'{name} pins {key} {value}; the standard is {expected[key]}')


def _xcode_team(config, path, name):
    team = config['release'].get('macos', {}).get('team_id')
    if not team:
        return
    teams = re.findall(r'(?m)^\s*"?(?:DEVELOPMENT_TEAM|DevelopmentTeam)"?\s*=\s*"?([^";]*?)"?\s*;', path.read_text())
    if not teams or any(value.strip() != team for value in teams):
        raise ValueError(f'Xcode signing team must match declared release team {team}: {name}')


def _xcode_profiles(path, name):
    for variable in re.findall(r'PROVISIONING_PROFILE_SPECIFIER\s*=\s*"?\$[({]([^)}]+)[)}]', path.read_text()):
        if not variable.startswith('STUDIO_PROFILE_'):
            raise ValueError(f'{name} reads a provisioning profile from $({variable}); use the engine setting STUDIO_PROFILE_<BUNDLE>')


def _xcode_marketing_versions(path, name):
    for raw in re.findall(r'(?m)^\s*MARKETING_VERSION\s*=\s*([^;]+);', path.read_text(errors='replace')):
        value = raw.strip().strip('"').strip("'")
        if value and '$(' not in value and '${' not in value:
            versioning.validate_semver(value, allow_prerelease=False, label=f'{name} MARKETING_VERSION')


def _flatpak_manifests(config):
    from . import flatpak
    for component in config.components:
        if component['kind'] != 'flatpak':
            continue
        problem = flatpak.runtime_problem(flatpak.manifest(component, Path(config.root) / component['path']))
        if problem:
            raise ValueError(f'{component["manifest"]} {problem}')


def check(config):
    root = Path(config.root).resolve()
    load_config(root / 'studio.yaml')
    _canonical_files(root)
    _flatpak_manifests(config)
    notes.check(root)
    paths = _tracked(root)
    web_roots = {(root / item['path'] / 'package.json').resolve() for item in config.components if item['kind'] in toolchains.WEB}
    _workflows(root, paths)
    for component in config.components:
        if baseline_profiles.required(component):
            baseline_profiles.check_committed(root, component)
            note = baseline_profiles.staleness(root, component, paths)
            if note:
                print(note, file=sys.stderr)
    for name in paths:
        path = root / name
        if not path.is_file() or SKIPPED & set(Path(name).parts):
            continue
        if VENDORED.fullmatch(name):
            raise ValueError(f'{name} is vendored standard code; delete it, because ./run formats, installs hooks and checks commits')
        if _forbidden(name):
            raise ValueError(f'{name} is forbidden: the standard owns toolchain pins and lint configuration')
        if path.name == 'package.json':
            _package_manifest(path, name, path.resolve() in web_roots)
        elif path.name == 'Cargo.toml':
            _toml_manifest(path, name, 'package')
        elif path.name == 'pyproject.toml':
            _toml_manifest(path, name, 'project')
        elif path.name in {'build.gradle', 'build.gradle.kts'}:
            _gradle_versions(path, name)
        elif path.name == 'gradle-wrapper.properties':
            _gradle_wrapper(path, name)
        elif path.name == 'global.json':
            _global_json(path, name)
        elif path.name == 'libs.versions.toml':
            _version_catalog(path, name)
        elif path.name == 'project.pbxproj':
            _xcode_team(config, path, name)
            _xcode_profiles(path, name)
            _xcode_marketing_versions(path, name)
        if name in CANONICAL or path.suffix not in {'.sh', '.py', '.mjs', '.js', '.ts', '.yml', '.yaml', '.rb', '.kts'}:
            continue
        if any(part in {'tests', '__tests__', 'Tests'} for part in Path(name).parts) or re.search(r'(?:^test_|[.]test[.]|[.]spec[.])', path.name):
            continue
        inspected = '\n'.join(line for line in path.read_text(errors='replace').splitlines() if '--dry-run' not in line)
        if POLICY.search(inspected):
            raise ValueError(f'Product must use shared release policy: {name}')
    readme_format.check(root)
    return {'status': 'passed'}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    arguments = parser.parse_args(argv)
    print(json.dumps(check(load_config(arguments.root / 'studio.yaml'))))


if __name__ == '__main__':
    main()
