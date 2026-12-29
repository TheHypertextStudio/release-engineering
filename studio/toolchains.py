"""The single toolchain pin for every Studio product, and the tools it installs."""
import fnmatch
import hashlib
from importlib import resources
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import zipfile

from .network import download

APPLE = {'macos', 'ios', 'swiftpm'}
WEB = {'pnpm', 'cloudflare-worker', 'cloud-run', 'static-site', 'scripts'}
NODE_TOOLS = ('eslint', 'prettier', 'turbo', 'wrangler', 'cf')
# Generated, vendored and cached trees that no lint or format tool may read, at any depth.
GENERATED = ('build', '.build', 'DerivedData', 'node_modules', '.swiftpm', 'Pods', 'Carthage', 'dist',
             '.gradle', '.turbo', '.wrangler', '.next', '.open-next', '.astro', '.svelte-kit', '.vercel', '.output',
             'coverage', 'generated', '.react-router')
# Files that tools write and own, by name at any depth. Package managers rewrite their
# lock files in their own format, so a formatter must never touch one.
LOCKFILES = ('package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'bun.lock', 'bun.lockb', 'npm-shrinkwrap.json',
             'Package.resolved', '*.lock')
GENERATED_FILES = ('worker-configuration.d.ts', 'next-env.d.ts', '*.gen.*', '*.generated.*', '*.min.js', '*.min.css',
                   '*.map', '*.snap')
# studio-docs writes docs.json beside docs.site.json with JSON.stringify(..., null, 2) and checks exact bytes.
DOCS_CONFIG = 'docs.json'
DOCS_SITE_CONFIG = 'docs.site.json'


def _glob(pattern):
    """A path glob where `**` crosses folders and `*` does not; it also matches everything under a folder."""
    expression, index = '', 0
    while index < len(pattern):
        if pattern.startswith('**/', index):
            expression, index = expression + '(?:.*/)?', index + 3
        elif pattern.startswith('**', index):
            expression, index = expression + '.*', index + 2
        elif pattern[index] == '*':
            expression, index = expression + '[^/]*', index + 1
        elif pattern[index] == '?':
            expression, index = expression + '[^/]', index + 1
        else:
            expression, index = expression + re.escape(pattern[index]), index + 1
    return re.compile(expression + '(?:/.*)?')


def is_generated_docs(path, exists):
    """True when `path` is a docs.json file whose directory also contains a docs.site.json file."""
    candidate = Path(path)
    return candidate.name == DOCS_CONFIG and bool(exists(candidate.with_name(DOCS_SITE_CONFIG).as_posix()))


def generated_docs(directory):
    """docs.json paths below `directory` that sit beside a docs.site.json file, relative to it."""
    root = Path(directory)
    if not root.is_dir():
        return []
    found = []
    for folder, children, files in os.walk(root):
        children[:] = sorted(child for child in children if child not in GENERATED and child != '.git')
        if DOCS_CONFIG in files and DOCS_SITE_CONFIG in files and (Path(folder) / DOCS_SITE_CONFIG).is_file():
            found.append((Path(folder) / DOCS_CONFIG).relative_to(root).as_posix())
    return sorted(found)


def skipped(path, generated=()):
    """True when no lint or format tool may read this repository-relative path."""
    parts = Path(path).parts
    if any(part in GENERATED for part in parts[:-1]):
        return True
    if any(fnmatch.fnmatchcase(parts[-1], pattern) for pattern in LOCKFILES + GENERATED_FILES):
        return True
    return any(_glob(entry.rstrip('/')).fullmatch(Path(path).as_posix()) for entry in generated)


def component_generated(generated, component_path):
    """Declared generated paths, relative to the component folder that lint tools run in."""
    base = Path(component_path or '.').as_posix().strip('/')
    base = '' if base == '.' else base + '/'
    result = []
    for entry in generated:
        entry = entry.rstrip('/')
        if not base or entry.startswith('**'):
            result.append(entry)
        elif entry.startswith(base):
            result.append(entry[len(base):])
    return result


def git_ignored(directory):
    """Paths below this directory that Git ignores, relative to it, with each ignored folder given once.

    Tools write output such as `.cloudflare/` that a product ignores in Git and nowhere else, so no lint or
    format tool may read what Git ignores. Outside a Git work tree nothing is ignored.
    """
    # `git status` looks inside untracked folders, which `git ls-files --directory` stops at, and
    # --ignored=matching names an ignored folder once rather than every file in it.
    try:
        prefix = subprocess.run(['git', 'rev-parse', '--show-prefix'], cwd=directory, capture_output=True, text=True,
                                check=True).stdout.strip()
        listing = subprocess.run(['git', 'status', '--porcelain', '-z', '--ignored=matching', '--untracked-files=all',
                                  '--', '.'], cwd=directory, capture_output=True, check=True).stdout
    except (subprocess.CalledProcessError, OSError):
        return []
    entries = (entry[3:] for entry in listing.decode(errors='surrogateescape').split('\0') if entry.startswith('!! '))
    return sorted({entry[len(prefix):].rstrip('/') for entry in entries if entry.startswith(prefix) and entry[len(prefix):].rstrip('/')})


def skip_patterns(generated=()):
    """Globs, relative to where a lint tool runs, for every tree and file it must not read."""
    return ([f'**/{name}/**' for name in GENERATED] + [f'**/{name}' for name in LOCKFILES + GENERATED_FILES]
            + [pattern for entry in generated for pattern in (entry, f'{entry}/**')])


def load():
    return json.loads(resources.files('studio').joinpath('toolchains.json').read_text())


def package_manager():
    """The packageManager value every web component declares. Turbo refuses to run without it."""
    return f'pnpm@{load()["pnpm"]}'


# Packages a product must install itself at the standard version. cf loads `cf/config` from the component and
# hands control to the component's own cf and Wrangler, so the engine's copies alone cannot set the versions.
PRODUCT_PACKAGES = ('cf', 'wrangler')
DEPENDENCY_SECTIONS = ('dependencies', 'devDependencies', 'optionalDependencies')


def product_package_pins(manifest):
    """(section, package, declared version, standard version) for each standard package this manifest pins otherwise."""
    pins = load()
    return [(section, name, declared, pins[name]) for section in DEPENDENCY_SECTIONS
            if isinstance(manifest.get(section), dict)
            for name, declared in manifest[section].items() if name in PRODUCT_PACKAGES and declared != pins[name]]


def write_package_manager(path, *, required=True):
    """Write the standard pnpm and standard package versions into this package.json, keeping its indentation and
    key order. A manifest that is not `required` gets packageManager only when it already declares one."""
    path = Path(path)
    text = path.read_text()
    manifest = json.loads(text)
    if not isinstance(manifest, dict):
        return False
    changed = False
    if (required or 'packageManager' in manifest) and manifest.get('packageManager') != package_manager():
        manifest['packageManager'] = package_manager()
        changed = True
    for section, name, _, version in product_package_pins(manifest):
        manifest[section][name] = version
        changed = True
    if not changed:
        return False
    indent = re.search(r'\n([ \t]+)"', text)
    path.write_text(json.dumps(manifest, indent=indent.group(1) if indent else 2, ensure_ascii=False) + '\n')
    return True


def github_outputs():
    pins = load()
    return {'python': pins['python'], 'node': pins['node'], 'pnpm': pins['pnpm'],
            'java': pins['java']['setup_java'], 'java_distribution': pins['java']['distribution'],
            'xcode': pins['xcode'], 'xcode_runner': pins['xcode_runner'], 'gradle': pins['gradle'], 'dotnet': pins['dotnet'],
            'turbo': pins['turbo'], 'wrangler': pins['wrangler']}


def cache_root():
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'hypertext-studio' / 'tools'


def fetch_verified(url, digest):
    data = download(url)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'Downloaded tool SHA-256 does not match the standard pin: {url}')
    return data


def _binary_dir(name):
    return cache_root() / name / load()[name]['version']


def _node_tools_dir():
    pins = load()
    key = hashlib.sha256(json.dumps(_node_tools_manifest(pins), sort_keys=True).encode()).hexdigest()[:16]
    return cache_root() / 'node-tools' / key


def _node_tools_manifest(pins):
    return {'name': 'studio-standard-tools', 'private': True, 'type': 'module',
            'dependencies': {'eslint': pins['eslint'], '@eslint/js': pins['eslint_js'],
                             'typescript-eslint': pins['typescript_eslint'], 'globals': pins['eslint_globals'],
                             '@eslint-react/eslint-plugin': pins['eslint_react'],
                             'eslint-plugin-jsx-a11y-x': pins['eslint_jsx_a11y'],
                             '@next/eslint-plugin-next': pins['eslint_next'], 'eslint-plugin-astro': pins['eslint_astro'],
                             'eslint-plugin-perfectionist': pins['eslint_perfectionist'],
                             'prettier': pins['prettier'], 'prettier-plugin-astro': pins['prettier_astro'],
                             'turbo': pins['turbo'], 'wrangler': pins['wrangler'], 'cf': pins['cf']}}


def tool_path(name):
    if name in NODE_TOOLS:
        path = _node_tools_dir() / 'node_modules/.bin' / name
    else:
        path = _binary_dir(name) / load()[name]['binary']
    if not path.is_file():
        raise ValueError(f'The standard {name} is not installed; run ./run setup')
    return str(path)


def sources(root, suffix, generated=()):
    """The product's own files with this suffix, skipping generated trees and files."""
    root = Path(root)
    found = []
    for directory, children, files in os.walk(root):
        children[:] = sorted(child for child in children if child not in GENERATED and not child.startswith('.'))
        found += [path for name in sorted(files) if name.endswith(suffix)
                  for path in [(Path(directory) / name).relative_to(root).as_posix()] if not skipped(path, generated)]
    return found


def lint_config(name):
    """Shared lint configs live in the engine; native tools need them on disk."""
    data = resources.files('studio').joinpath('lint', name).read_bytes()
    directory = cache_root() / 'lint' / hashlib.sha256(data).hexdigest()[:16]
    path = directory / name
    if not path.is_file():
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / (name + '.partial')
        temporary.write_bytes(data)
        temporary.replace(path)
    if name == 'eslint.config.mjs':
        # Flat configs resolve their imports from their own directory.
        target = _node_tools_dir() / name
        if target.parent.is_dir() and (not target.is_file() or target.read_bytes() != data):
            target.write_bytes(data)
        return str(target)
    return str(path)


def node_modules():
    """The engine's web packages, which ESLint plugins that resolve from the working directory fall back to."""
    return str(_node_tools_dir() / 'node_modules')


def eslint_config(kind, frameworks=()):
    """The shared ESLint config, specialised for one component's kind and declared frameworks."""
    shared = Path(lint_config('eslint.config.mjs'))
    frameworks = sorted(set(frameworks))
    options = json.dumps({'kind': kind, 'frameworks': frameworks})
    text = f"import {{ studio }} from './eslint.config.mjs';\n\nexport default studio({options});\n"
    path = shared.with_name(f'eslint.{kind}.{"-".join(frameworks) or "plain"}.config.mjs')
    # Like the shared file, it lives beside the installed packages once ./run setup made them.
    if path.parent.is_dir() and (not path.is_file() or path.read_text() != text):
        path.write_text(text)
    return str(path)


def asset(name, platform_key=None):
    """The pinned download for this machine: a platform build, or the one universal build."""
    pin = load()[name]
    if platform_key is None:
        platform_key = '-'.join(_platform())
    selected = pin.get('platforms', {}).get(platform_key)
    if selected:
        return selected
    if 'url' in pin:
        return {'url': pin['url'], 'sha256': pin['sha256']}
    raise ValueError(f'The standard pins no {name} build for {platform_key}')


def _member(name, data, url, binary):
    """The executable inside a downloaded archive: the file named like the tool, or its only file."""
    if url.endswith('.zip'):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files = [item for item in archive.namelist() if not item.endswith('/')]
            matches = [item for item in files if Path(item).name == binary] or (files if len(files) == 1 else [])
            if len(matches) == 1:
                return archive.read(matches[0])
    elif url.endswith(('.tar.gz', '.tgz')):
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            files = [item for item in archive.getmembers() if item.isfile()]
            matches = [item for item in files if Path(item.name).name == binary] or (files if len(files) == 1 else [])
            if len(matches) == 1:
                return archive.extractfile(matches[0]).read()
    else:
        return data
    raise ValueError(f'The {name} archive does not contain one {binary} executable')


def _install_binary(name):
    pin = load()[name]
    directory = _binary_dir(name)
    binary = directory / pin['binary']
    if binary.is_file() and os.access(binary, os.X_OK):
        return binary
    selected = asset(name)
    data = _member(name, fetch_verified(selected['url'], selected['sha256']), selected['url'], pin['binary'])
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / (pin['binary'] + f'.{os.getpid()}.partial')
    temporary.write_bytes(data)
    temporary.chmod(0o755)
    temporary.replace(binary)
    return binary


def _node():
    """Any installed Node runs Prettier the same way; install the pinned one only when none exists."""
    if _probe(['node', '--version']):
        return
    _install_node()


PRETTIER_PLUGINS = ('prettier-plugin-astro',)


def prettier_plugins(node_modules):
    """--plugin arguments for the standard Prettier plugins installed in this node_modules folder.

    Prettier imports a plugin path as a module, so it needs the package's entry file.
    """
    arguments = []
    for name in PRETTIER_PLUGINS:
        package = Path(node_modules) / name
        # Setup installs the plugins with Prettier itself, so they are missing only where Prettier is.
        if not (package / 'package.json').is_file():
            continue
        entry = json.loads((package / 'package.json').read_text()).get('main', 'index.js')
        arguments += ['--plugin', str(package / entry)]
    return arguments


def _install_prettier():
    """Prettier and its plugins alone, so formatting a commit never installs the whole web toolchain."""
    pins = load()
    version = pins['prettier']
    prefix = cache_root() / 'prettier' / f'{version}-astro-{pins["prettier_astro"]}'
    script = prefix / 'node_modules/prettier/bin/prettier.cjs'
    if script.is_file():
        return script
    _node()
    staging = prefix.with_name(f'{version}.{os.getpid()}.partial')
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    subprocess.run(['npm', 'install', '--prefix', str(staging), '--no-save', '--no-package-lock', '--ignore-scripts',
                    '--no-audit', '--no-fund', '--loglevel=error', f'prettier@{version}',
                    f'prettier-plugin-astro@{pins["prettier_astro"]}'],
                   check=True, capture_output=True, timeout=300, env=environment())
    try:
        staging.rename(prefix)
    except OSError:
        # Another process finished the same install first.
        shutil.rmtree(staging, ignore_errors=True)
    return script


def formatter(name, check=False):
    """The command that rewrites files in place with the pinned formatter and the shared style.

    With `check`, the same Prettier command reports unformatted files instead, so a lint lane accepts
    exactly what `./run format` writes.
    """
    if check and name != 'prettier':
        raise ValueError(f'The standard checks only Prettier formatting in lint lanes, not {name}')
    if name == 'prettier':
        script = _install_prettier()
        return ['node', str(script), '--config', lint_config('prettier.config.mjs'), '--no-editorconfig',
                *prettier_plugins(script.parents[2]), '--check' if check else '--write', '--log-level', 'warn', '--']
    if name == 'swiftformat':
        return [str(_install_binary('swiftformat')), '--config', lint_config('swiftformat'), '--quiet']
    if name == 'ruff':
        return [str(_install_binary('ruff')), 'format', '--config', lint_config('ruff.toml'), '--quiet', '--']
    if name == 'ktlint':
        # ktlint ships as a jar behind a /bin/sh header that parses `java -version` with sed.
        # On the Linux runner guests that parse yields "." and the header dies before
        # formatting anything, so the pinned JDK runs the jar directly. Paths arrive on stdin,
        # so one JVM formats any number of files.
        return [_pinned_java(), '-Xmx512m', '-jar', str(_install_binary('ktlint')), '--format', '--relative',
                '--editorconfig', lint_config('ktlint.editorconfig'), '--patterns-from-stdin=']
    raise ValueError(f'The standard has no formatter named {name}')


def _platform():
    system = {'Darwin': 'darwin', 'Linux': 'linux'}[platform.system()]
    machine = {'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'x64', 'AMD64': 'x64'}[platform.machine()]
    return system, machine


def _install_node():
    version = load()['node']
    system, machine = _platform()
    name = f'node-v{version}-{system}-{machine}'
    directory = cache_root() / 'node' / version
    if (directory / name / 'bin/node').is_file():
        return directory / name / 'bin'
    sums = download(f'https://nodejs.org/dist/v{version}/SHASUMS256.txt').decode()
    digest = next(line.split()[0] for line in sums.splitlines() if line.endswith(f'  {name}.tar.gz'))
    data = fetch_verified(f'https://nodejs.org/dist/v{version}/{name}.tar.gz', digest)
    directory.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(directory, filter='data')
    return directory / name / 'bin'


def _install_java():
    pin = load()['java']
    directory = cache_root() / 'java' / pin['version']
    homes = list(directory.glob('*/Contents/Home')) + list(directory.glob('*/bin/..'))
    if homes and (homes[0] / 'bin/java').is_file():
        return homes[0].resolve()
    selected = asset('java')
    data = fetch_verified(selected['url'], selected['sha256'])
    directory.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(directory, filter='data')
    return _install_java()


def _pinned_java():
    """Path of a `java` that is the pinned version: the one on PATH if it matches, else the cached JDK."""
    pin = load()['java']['version'].split('+')[0]
    if _matches(_probe(['java', '-version']), pin):
        found = shutil.which('java', path=environment().get('PATH'))
        if found:
            return found
    return str(_install_java() / 'bin' / 'java')


def rust_home():
    return cache_root() / 'rust' / load()['rust']['version']


def _install_rust():
    """The pinned Rust with rustfmt and clippy, through rustup-init checked against its pinned digest."""
    home = rust_home()
    version = load()['rust']['version']
    if (home / 'cargo/bin/cargo').is_file() and (home / 'rustup/toolchains').is_dir() and \
            any(path.name.startswith(version) for path in (home / 'rustup/toolchains').iterdir()):
        return home
    rustup = _install_binary('rustup')
    environment_ = {**os.environ, 'RUSTUP_HOME': str(home / 'rustup'), 'CARGO_HOME': str(home / 'cargo')}
    subprocess.run([str(rustup), '-y', '--no-modify-path', '--no-update-default-toolchain', '--profile', 'minimal',
                    '--default-toolchain', version, '--component', 'rustfmt', '--component', 'clippy'],
                   check=True, env=environment_, timeout=900)
    return home


def on_spare_mac():
    return os.environ.get('STUDIO_SPARE_MAC') == 'true'


def _select_xcode():
    pins = load()
    version = pins['spare_mac']['xcode'] if on_spare_mac() else pins['xcode']
    for app in sorted(Path('/Applications').glob('Xcode*.app')):
        developer = app / 'Contents/Developer'
        result = subprocess.run(['/usr/bin/xcodebuild', '-version'], env={**os.environ, 'DEVELOPER_DIR': str(developer)},
                                capture_output=True, text=True, check=False)
        if result.returncode == 0 and result.stdout.splitlines()[:1] == [f'Xcode {version}']:
            return developer
    raise RuntimeError(f'Xcode {version} is not installed; install it from developer.apple.com/download')


def _android_sdk():
    """The runner's SDK, Android Studio's, or else one the standard keeps in its own cache."""
    for name in ('ANDROID_HOME', 'ANDROID_SDK_ROOT'):
        if os.environ.get(name):
            return Path(os.environ[name])
    for candidate in (Path.home() / 'Library/Android/sdk', Path.home() / 'Android/Sdk'):
        if candidate.is_dir():
            return candidate
    return cache_root() / 'android-sdk'


def ensure_android_sdk():
    """Accept the pinned SDK licenses, so the Android Gradle Plugin installs the platform, build tools and
    platform tools that the project's own build files name. No product or engine file repeats compileSdk."""
    root = _android_sdk()
    licenses = root / 'licenses'
    licenses.mkdir(parents=True, exist_ok=True)
    for name, digest in load()['android_sdk_licenses'].items():
        path = licenses / name
        accepted = path.read_text().split() if path.is_file() else []
        if digest not in accepted:
            path.write_text('\n' + '\n'.join([*accepted, digest]))
    os.environ['ANDROID_HOME'] = str(root)
    return root


def _probe(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, env=environment())
    except OSError:
        return ''
    return result.stdout + result.stderr if result.returncode == 0 else ''


def _install_node_tools():
    directory = _node_tools_dir()
    if all((directory / 'node_modules/.bin' / name).is_file() for name in NODE_TOOLS):
        return directory
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'package.json').write_text(json.dumps(_node_tools_manifest(load()), indent=2) + '\n')
    subprocess.run(['npm', 'install', '--no-audit', '--no-fund', '--save-exact', '--prefix', str(directory)],
                   check=True, env=environment())
    return directory


def _install_pnpm():
    version = load()['pnpm']
    prefix = cache_root() / 'pnpm' / version
    if not (prefix / 'node_modules/.bin/pnpm').is_file():
        subprocess.run(['npm', 'install', '--no-audit', '--no-fund', '--prefix', str(prefix), f'pnpm@{version}'],
                       check=True, env=environment())
    return prefix / 'node_modules/.bin'


def builds_with_gradle(component, root):
    """Whether an app's Xcode project runs Gradle in a build phase, as one with a shared Kotlin framework does."""
    project = component.get('project') or component.get('workspace')
    if component['kind'] not in {'macos', 'ios'} or not project:
        return False
    # A workspace names its projects in a file of its own, so look at those beside it.
    base = Path(root) / component['path'] / project
    projects = [base] if base.suffix == '.xcodeproj' else sorted(base.parent.glob('*.xcodeproj'))
    return any('gradlew' in (item / 'project.pbxproj').read_text() for item in projects if (item / 'project.pbxproj').is_file())


def needed_by(components, root):
    """The kinds whose tools these components need, with `kotlin` for an Xcode project that runs Gradle."""
    kinds = {component['kind'] for component in components}
    return kinds | {'kotlin'} if any(builds_with_gradle(component, root) for component in components) else kinds


def required_tools(kinds):
    tools = set()
    if 'kotlin' in kinds:
        tools |= {'java', 'android-sdk'}
    if kinds & APPLE:
        tools |= {'xcode', 'swiftformat', 'swiftlint'}
    if 'gradle' in kinds:
        tools |= {'java', 'ktlint', 'detekt', 'android-sdk'}
    if kinds & WEB:
        tools |= {'node', 'pnpm', 'node-tools'}
    if 'scripts' in kinds:
        tools |= {'shellcheck', 'ruff'}
    if 'flatpak' in kinds:
        tools |= {'shellcheck', 'rust'}
    if 'dotnet' in kinds:
        tools.add('dotnet')
    return tools


def ensure(kinds):
    """Install or select exactly the pinned tools that these component kinds need."""
    tools = required_tools(set(kinds))
    pins = load()
    selected = {}
    if 'xcode' in tools:
        selected['DEVELOPER_DIR'] = str(_select_xcode())
        os.environ['DEVELOPER_DIR'] = selected['DEVELOPER_DIR']
    for name in ('swiftformat', 'swiftlint', 'ktlint', 'detekt', 'shellcheck', 'ruff'):
        if name in tools:
            selected[name] = str(_install_binary(name))
    if 'rust' in tools:
        selected['rust'] = str(_install_rust())
    if 'java' in tools and not _matches(_probe(['java', '-version']), pins['java']['version'].split('+')[0]):
        selected['JAVA_HOME'] = str(_install_java())
        os.environ['JAVA_HOME'] = selected['JAVA_HOME']
    if 'android-sdk' in tools:
        selected['ANDROID_HOME'] = str(ensure_android_sdk())
    if 'node' in tools and not _matches(_probe(['node', '--version']), pins['node']):
        selected['node'] = str(_install_node())
    if 'pnpm' in tools and not _matches(_probe(['pnpm', '--version']), pins['pnpm']):
        selected['pnpm'] = str(_install_pnpm())
    if 'node-tools' in tools:
        selected['node-tools'] = str(_install_node_tools())
    _export(selected)
    return selected


def _export(selected):
    if not os.environ.get('GITHUB_ENV'):
        return
    with open(os.environ['GITHUB_ENV'], 'a') as target:
        for name in ('DEVELOPER_DIR', 'JAVA_HOME', 'ANDROID_HOME'):
            if name in selected:
                target.write(f'{name}={selected[name]}\n')
    if os.environ.get('GITHUB_PATH'):
        with open(os.environ['GITHUB_PATH'], 'a') as target:
            for directory in _bin_directories():
                target.write(f'{directory}\n')


def _bin_directories():
    pins = load()
    root = cache_root()
    system_bins = []
    try:
        system, machine = _platform()
        system_bins.append(root / 'node' / pins['node'] / f'node-v{pins["node"]}-{system}-{machine}' / 'bin')
    except KeyError:
        pass
    system_bins.append(root / 'pnpm' / pins['pnpm'] / 'node_modules/.bin')
    java = root / 'java' / pins['java']['version']
    system_bins += [home / 'bin' for home in java.glob('*/Contents/Home')] + [path for path in java.glob('*/bin')]
    return [str(path) for path in system_bins if path.is_dir()]


def environment(base=None):
    """Subprocess environment with the installed standard tools ahead of anything else."""
    env = dict(os.environ if base is None else base)
    directories = _bin_directories()
    if directories:
        env['PATH'] = os.pathsep.join([*directories, env.get('PATH', '')])
    for directory in directories:
        if directory.endswith('/bin') and '/java/' in directory:
            env.setdefault('JAVA_HOME', str(Path(directory).parent))
    if 'ANDROID_HOME' not in env and (cache_root() / 'android-sdk').is_dir():
        env['ANDROID_HOME'] = str(cache_root() / 'android-sdk')
    return env


def _matches(output, expected):
    return re.search(r'(?<![\d.])' + re.escape(expected) + r'(?![\d.])', output or '') is not None


def version_report(tools, probe=_probe):
    pins = load()
    expectations = {
        'python': (None, pins['python']), 'node': (['node', '--version'], pins['node']),
        'pnpm': (['pnpm', '--version'], pins['pnpm']), 'java': (['java', '-version'], pins['java']['version'].split('+')[0]),
        'xcode': (['xcodebuild', '-version'], pins['xcode']),
        'swiftformat': ([_safe_path('swiftformat'), '--version'], pins['swiftformat']['version']),
        'swiftlint': ([_safe_path('swiftlint'), 'version'], pins['swiftlint']['version']),
        'ktlint': ([_safe_path('ktlint'), '--version'], pins['ktlint']['version']),
        'shellcheck': ([_safe_path('shellcheck'), '--version'], pins['shellcheck']['version']),
        'dotnet': (['dotnet', '--version'], pins['dotnet']),
        # rustup's proxies need RUSTUP_HOME, so the probe runs the toolchain's own rustc.
        'rust': ([next((str(path) for path in (rust_home() / 'rustup/toolchains').glob(f'{pins["rust"]["version"]}-*/bin/rustc')),
                       'rustc'), '--version'], pins['rust']['version']),
    }
    report = {}
    for name in sorted(tools):
        if name not in expectations:
            continue
        command, expected = expectations[name]
        output = platform.python_version() if command is None else probe(command)
        report[f'version:{name}'] = _matches(output, expected)
    return report


def _safe_path(name):
    try:
        return tool_path(name)
    except ValueError:
        return name


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--github-output', action='store_true')
    arguments = parser.parse_args(argv)
    values = github_outputs()
    if arguments.github_output and os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as target:
            target.writelines(f'{key}={value}\n' for key, value in values.items())
    print(json.dumps(values, indent=2))


if __name__ == '__main__':
    main()
