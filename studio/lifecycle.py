"""Run the standard lifecycle for each component; the kind decides every command."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import yaml

from . import android_acceptance, baseline_profiles, screenshots, toolchains, workers
from .config import IMAGE_PINS, XCODE, ConfigError, channels
from .toolchains import eslint_config, lint_config, tool_path

WEB = toolchains.WEB
SETUP_RETRY_SECONDS = 15
DOTNET = ['--configuration', 'Release', '-warnaserror', '-maxcpucount:2']


def execute(command, cwd):
    return subprocess.run(command, cwd=cwd, check=False, env=toolchains.environment()).returncode


@contextmanager
def inputs(component):
    """Expose the component's declared build inputs to every command it runs, and only to those."""
    declared = component.get('inputs', {})
    previous = {name: os.environ.get(name) for name in declared}
    os.environ.update(declared)
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _xcode_target(component):
    if component.get('workspace'):
        target = ['-workspace', component['workspace']]
    elif component.get('project'):
        target = ['-project', component['project']]
    else:
        raise ConfigError('macOS component requires project or workspace')
    if not component.get('scheme'):
        raise ConfigError('macOS component requires scheme')
    return [*target, '-scheme', component['scheme']]


def gradle_wrapper(root, cwd):
    """The wrapper of the build that holds this project. A component's path may be one project of a larger
    build, and Gradle runs the tasks of the project in its working directory and of the projects below it."""
    root, directory = Path(root).resolve(), Path(cwd).resolve()
    while directory != root and not (directory / 'gradlew').is_file() and directory.is_relative_to(root):
        directory = directory.parent
    if not (directory / 'gradlew').is_file():
        return './gradlew'
    relative = os.path.relpath(directory / 'gradlew', Path(cwd).resolve())
    return relative if relative.startswith('..') else f'./{relative}'


def _destination(component, action):
    """Where xcodebuild runs a component: the Mac itself, or the pinned iOS simulator."""
    if component['kind'] == 'ios':
        if action == 'test':
            # OS=latest follows the pinned Xcode, so the runtime moves with the Xcode pin.
            return f'platform=iOS Simulator,name={toolchains.load()["ios_simulator"]},OS=latest'
        return 'generic/platform=iOS Simulator'
    return 'platform=macOS' if action == 'test' else 'generic/platform=macOS'


def uses_node(component, directory):
    """Whether a component's lane needs Node: every web kind, and a Cloud Run service with a package.json."""
    if component['kind'] == 'cloud-run':
        return (Path(directory) / 'package.json').is_file()
    return component['kind'] in WEB


def build_settings(component, environment):
    """The component's declared Xcode settings for one environment, as xcodebuild arguments."""
    values = component.get('build_settings', {}).get(environment, {})
    return [f'{name}={value}' for name, value in sorted(values.items())]


def image_build_command(component, *, tag=None, labels=None):
    """Build a service image from the repository root with the pinned Node and pnpm.

    The command runs in the component directory, like every lifecycle command, so
    the context climbs back to the root and a Dockerfile can copy shared modules.
    """
    build = component.get('build', {})
    pins = toolchains.load()
    arguments = {**{name: pins[key] for name, key in IMAGE_PINS.items()}, **build.get('arguments', {})}
    command = ['docker', 'build', '--file', build.get('dockerfile', 'Dockerfile')]
    for name, value in arguments.items():
        command += ['--build-arg', f'{name}={value}']
    for name, value in (labels or {}).items():
        command += ['--label', f'{name}={value}']
    if tag:
        command += ['--tag', tag]
    return [*command, os.path.relpath('.', component['path'])]


def _gradle(*tasks, wrapper='./gradlew'):
    return [wrapper, *tasks, '--max-workers=2', '--no-daemon']


def _pnpm_install(component):
    return ['pnpm', 'install', '--no-frozen-lockfile' if component.get('_refresh_lockfile') else '--frozen-lockfile']


def _connected(component, wrapper, target, root=None):
    """Instrumented tests on a declared emulator variant or Gradle Managed Device, never an undeclared one."""
    emulator = component.get('emulator') if component['kind'] == 'gradle' else None
    if not emulator:
        raise ConfigError(f'{component.get("id", component["kind"])} declares no Android emulator suites')
    variant, device = target.get('variant'), target.get('device')
    shard, test_class = target.get('shard'), target.get('test_class')
    build_only = bool(target.get('build_only'))
    extra_args = [*android_acceptance.shard_properties(shard), *android_acceptance.class_properties(test_class)]
    if variant and variant not in emulator.get('variants', ['debug'] if device else []):
        raise ConfigError(f'{component.get("id")} declares no emulator variant {variant}')
    if device:
        if build_only:
            raise ConfigError('Cannot combine --device with --build-only')
        if device not in emulator.get('managed_devices', []):
            raise ConfigError(f'{component.get("id")} declares no managed device {device}')
        # Hosted runners have no GPU, so managed emulators render in software.
        return _gradle(f'{device}{(variant or "debug")[:1].upper()}{(variant or "debug")[1:]}AndroidTest',
                       '-Pandroid.testoptions.manageddevices.emulator.gpu=swiftshader_indirect', *extra_args, wrapper=wrapper)
    if variant:
        cap = f'{variant[:1].upper()}{variant[1:]}'
        if build_only:
            return _gradle(f'assemble{cap}', f'assemble{cap}AndroidTest', wrapper=wrapper)
        return _gradle(f'connected{cap}AndroidTest', *extra_args, wrapper=wrapper)
    # Benchmark modules time and record a release build, and the benchmark library fails any timing on an
    # emulator. `./run baseline-profile` records them on its own device instead.
    modules = sorted({path.parent.name for path in Path(root).glob('benchmark/*/build.gradle*')}) if root else []
    if build_only:
        return _gradle('assembleAndroidTest', *(item for name in modules
                                                  for item in ('--exclude-task', f'benchmark:{name}:assembleAndroidTest')), wrapper=wrapper)
    return _gradle('connectedCheck', *(item for name in modules
                                       for item in ('--exclude-task', f'benchmark:{name}:connectedCheck')), wrapper=wrapper)


def native_command(component, action, wrapper='./gradlew', root=None, target=None):
    kind = component['kind']
    build = component.get('build', {})
    if kind == 'dotnet' and action in {'setup', 'build'}:
        return ['dotnet', 'restore'] if action == 'setup' else ['dotnet', 'build', *DOTNET]
    if kind == 'homebrew-tap' and action in {'setup', 'build'}:
        # Hosted Macs ship Homebrew, and a tap has nothing to build.
        return None
    if kind == 'scripts' and action in {'setup', 'build'}:
        # Repository tooling installs only what its own lockfile pins and builds nothing.
        return _pnpm_install(component) if action == 'setup' and component.get('_locked') else None
    if kind == 'cloud-run' and action in {'setup', 'build'}:
        if action == 'build':
            return image_build_command(component)
        if not uses_node(component, root if root is not None else os.getcwd()):
            return ['docker', 'version']
    if action == 'dev':
        if kind in WEB and kind != 'scripts':
            return ['pnpm', 'run', 'dev']
        if kind == 'gradle' and component.get('application_id'):
            # The first declared device variant is the one the product tests, so it is the one to try.
            variant = component.get('emulator', {}).get('variants', ['debug'])[0]
            return _gradle(f'install{variant[:1].upper()}{variant[1:]}', wrapper=wrapper)
        if kind == 'gradle':
            return _gradle('run', wrapper=wrapper)
        raise ConfigError(f'{component.get("id", kind)} has no development server; open it in its native IDE')
    if action == 'setup':
        if kind == 'swiftpm':
            return ['swift', 'package', 'resolve']
        if kind in XCODE:
            return ['xcodebuild', '-resolvePackageDependencies', *_xcode_target(component)]
        if kind in WEB:
            return _pnpm_install(component)
        if kind == 'gradle':
            return _gradle('dependencies', wrapper=wrapper)
    if action == 'baseline-profile':
        if not baseline_profiles.required(component):
            raise ConfigError(f'{component.get("id", kind)} does not ship through Play, so it has no Baseline Profile')
        # Managed emulators render in software, so a Mac and a runner without a GPU record the same way.
        return _gradle('generateBaselineProfile', '--init-script', lint_config('baseline-profile.init.gradle'),
                       '-Pandroid.testoptions.manageddevices.emulator.gpu=swiftshader_indirect',
                       # An app with several flavors would otherwise start an emulator for each at once. Gradle
                       # still starts their recordings together, and fails one that waits 10 minutes for its turn.
                       '-Pandroid.experimental.testOptions.managedDevices.maxConcurrentDevices=1',
                       '-Pandroid.experimental.testOptions.managedDevices.deviceLockTimeoutMinutes=120', wrapper=wrapper)
    if action == 'screenshots':
        target = target or {}
        record = bool(target.get('record'))
        if not component.get('screenshot_shards') and not record:
            raise ConfigError(f'{component.get("id", kind)} declares no screenshot_shards, so ./run check runs its screenshot tests')
        task = 'studioRecordScreenshots' if record else 'studioScreenshots'
        shard_args = screenshots.properties(component, root if root is not None else os.getcwd(), target.get('shard')) if component.get('screenshot_shards') else []
        return _gradle(task, '--continue', '--init-script', lint_config('verification.init.gradle'),
                       *shard_args, wrapper=wrapper)
    if action == 'connected':
        return _connected(component, wrapper, target or {}, root)
    if action == 'build':
        profile = build.get('profile')
        if profile == 'cloudflare-worker':
            deploy = component['deploy']
            environment = build.get('environment', 'staging')
            binding = deploy.get('environments', {}).get(environment)
            if not isinstance(binding, str) or not binding:
                raise ConfigError('Worker build requires an explicit environment')
            return ['pnpm', 'exec', 'wrangler', 'deploy', '--dry-run', '--config', deploy['config'], '--outdir', build['output'], *(['--env', binding] if binding != 'default' else [])]
        if profile == 'npm-package':
            return ['pnpm', 'pack', '--pack-destination', build['output']]
        if profile == 'vercel-prebuilt':
            raise ConfigError('Website builds use native Cloudflare Workers commands in the frontend repository')
        if kind == 'swiftpm':
            configuration = build.get('configuration', 'release')
            if configuration not in {'debug', 'release'}:
                raise ConfigError('Swift build configuration must be debug or release')
            return ['swift', 'build', '-c', configuration, '--jobs', '2']
        if kind in XCODE:
            return ['xcodebuild', *_xcode_target(component), '-configuration', build.get('configuration', 'Release'), '-destination', _destination(component, 'build'), '-jobs', '2', *build_settings(component, 'staging'), 'CODE_SIGNING_ALLOWED=NO', 'CODE_SIGNING_REQUIRED=NO', 'build']
        if kind == 'gradle':
            if component.get('distribution') == 'play':
                variant = component.get('release_variant', 'release')
                return _gradle(f'bundle{variant[:1].upper()}{variant[1:]}', wrapper=wrapper)
            return _gradle({'maven': 'publishToMavenLocal'}.get(component.get('distribution'), 'assemble'), wrapper=wrapper)
        if kind in WEB:
            return ['pnpm', 'run', 'build']
    raise ConfigError(f'Unsupported {action} for {kind}')


def check_commands(component, root=None, generated=(), wrapper='./gradlew'):
    """The standard checks for a component, decided by its kind alone.

    `generated` lists the product's declared generated paths, relative to the repository.
    """
    kind = component['kind']
    # A component nested inside this one runs its own checks, so this one leaves its folder alone.
    base = root if root is not None else os.getcwd()
    generated = [*toolchains.component_generated(generated, component.get('path', '.')),
                 *toolchains.git_ignored(base), *toolchains.generated_docs(base), *component.get('_nested', ())]
    skip = toolchains.skip_patterns(generated)
    if kind in toolchains.APPLE:
        # Tools resolve excludes written in a shared config against the config's own
        # directory, so the product-relative exclusions travel on the command line.
        excluded = [*(f'**/{name}' for name in toolchains.GENERATED),
                    *(f'**/{name}' for name in toolchains.LOCKFILES + toolchains.GENERATED_FILES), *generated]
        commands = [[tool_path('swiftformat'), '--lint', '--config', lint_config('swiftformat'),
                     '--exclude', ','.join(excluded), '.']]
        swift = toolchains.sources(root if root is not None else os.getcwd(), '.swift', generated)
        if swift:
            commands.append([tool_path('swiftlint'), 'lint', '--strict', '--config', lint_config('swiftlint.yml'), '--', *swift])
        if kind == 'swiftpm' or component.get('test_mode') == 'headless':
            # An Intel Mac encodes HEIC in software, and a few tests encoding at once block every
            # test thread for good, so the spare Mac runs one test at a time.
            serial = ['--no-parallel'] if toolchains.on_spare_mac() else []
            build = ['swift', 'build', '-c', 'release', '--jobs', '2'] if kind == 'swiftpm' else native_command(component, 'build')
            return commands + [['swift', 'test', '--jobs', '2', *serial], build]
        plan = ['-testPlan', str(component['test_plan'])] if component.get('test_plan') else []
        test = ['xcodebuild', 'test', *_xcode_target(component), *plan, '-destination', _destination(component, 'test'), '-jobs', '2',
                '-resultBundlePath', 'build/test.xcresult', *build_settings(component, 'staging'), 'CODE_SIGNING_ALLOWED=NO']
        return commands + [test, native_command(component, 'build')]
    if kind == 'gradle':
        return [['java', '-Xmx512m', '-jar', tool_path('ktlint'), '--editorconfig', lint_config('ktlint.editorconfig'), '**/*.kt', '**/*.kts',
                 *(f'!{pattern}' for pattern in skip)],
                # Full analysis without a classpath resolves each file's own declarations, which the
                # unused-declaration rules need; unresolved library symbols are never reported as unused.
                ['java', '-jar', tool_path('detekt'), '--config', lint_config('detekt.yml'), '--analysis-mode', 'full',
                 # detekt matches excludes below the working directory, where **/ needs a parent
                 # directory, so each pattern also gets a top-level form.
                 '--excludes', ','.join([*skip, *(pattern[3:] for pattern in skip if pattern.startswith('**/'))])],
                _gradle('check', '--init-script', lint_config('verification.init.gradle'),
                        *(['-PstudioScreenshotsApart'] if component.get('screenshot_shards') else []), wrapper=wrapper)]
    if kind == 'scripts':
        base = root if root is not None else os.getcwd()
        commands = _web_lint(skip, component)
        tests = toolchains.sources(base, ('.test.mjs', '.test.js', '.test.cjs'), generated)
        if tests:
            commands.append(['node', '--test', *tests])
        shell = toolchains.sources(base, '.sh', generated)
        if shell:
            commands.append([tool_path('shellcheck'), '--rcfile', lint_config('shellcheckrc'), '--', *shell])
        python = toolchains.sources(base, '.py', generated)
        if python:
            commands.append([tool_path('ruff'), 'check', '--config', lint_config('ruff.toml'), '--', *python])
            # The engine's own Python is the pinned one, so tests run on exactly that version.
            python_tests = [path for path in python if Path(path).name.startswith('test_') or path.endswith('_test.py')]
            if python_tests:
                commands.append([sys.executable, '-m', 'unittest', *python_tests])
            hyphenated_tests = [path for path in python if Path(path).name.startswith('test-') and path not in python_tests]
            commands.extend([sys.executable, '-B', script] for script in hyphenated_tests)
        return commands + [['bash', script] for script in toolchains.sources(base, '.test.sh', generated)]
    if kind == 'dotnet':
        # dotnet format reads the .editorconfig beside the project and has no option to name a shared one.
        return [['dotnet', 'format', '--verify-no-changes'], ['dotnet', 'test', *DOTNET]]
    if kind == 'homebrew-tap':
        from . import homebrew
        return homebrew.check_commands(component, root if root is not None else os.getcwd(), generated)
    if kind == 'flatpak':
        from . import flatpak
        return flatpak.check_commands(component, root if root is not None else os.getcwd(), generated)
    if kind in WEB:
        if not uses_node(component, root if root is not None else os.getcwd()):
            return []
        directory = root if root is not None else os.getcwd()
        turbo = _turbo(directory, component.get('_nested', ()), component.get('_repository'))
        return [*_web_lint(skip, component), *([turbo] if turbo else []), ['pnpm', 'audit', '--prod', '--audit-level', 'high']]
    raise ConfigError(f'Unsupported kind {kind}')


TURBO_TASKS = ('typecheck', 'test', 'build')


def _scripts(manifest):
    try:
        scripts = json.loads(Path(manifest).read_text()).get('scripts')
    except (OSError, ValueError, AttributeError):
        return set()
    return set(scripts) if isinstance(scripts, dict) else set()


def _workspace_packages(directory):
    """The package.json of every package that pnpm-workspace.yaml lists below the component."""
    try:
        patterns = yaml.safe_load((directory / 'pnpm-workspace.yaml').read_text()).get('packages') or []
    except (OSError, yaml.YAMLError, AttributeError):
        return []
    def matches(pattern):
        # pathlib refuses to glob '.', which pnpm accepts as the root package itself.
        return [directory] if pattern.strip('/') in {'', '.'} else directory.glob(pattern)
    included = {path for pattern in patterns if isinstance(pattern, str) and not pattern.startswith('!')
                for path in matches(pattern)}
    excluded = {path for pattern in patterns if isinstance(pattern, str) and pattern.startswith('!')
                for path in matches(pattern[1:])}
    return sorted(path / 'package.json' for path in included - excluded
                  if (path / 'package.json').is_file() and 'node_modules' not in path.parts)


def _workspace_root(directory, repository):
    """The repository folder whose pnpm workspace lists this directory as one of its packages."""
    if repository is None:
        return None
    repository = Path(repository).resolve()
    for folder in directory.parents:
        if not folder.is_relative_to(repository):
            return None
        if (folder / 'pnpm-workspace.yaml').is_file():
            return folder if directory / 'package.json' in _workspace_packages(folder) else None
    return None


def _turbo(directory, nested=(), repository=None):
    """Run the standard tasks of the packages this component owns, with their workspace as Turbo's root.

    Turbo rejects a task no package defines, so a component without a build script skips build.
    --skip-infer keeps the engine's pinned Turbo instead of one the product installs, and it
    also stops Turbo from climbing to an enclosing directory, so the mode is named here.
    A component owns the workspace packages inside its folder except those inside a component
    nested in it, so each package's tasks run in exactly one lane. A component that is itself a
    package of an enclosing workspace runs from that workspace, where its dependencies' tasks live.
    """
    directory = Path(directory).resolve()
    enclosing = _workspace_root(directory, repository)
    root = enclosing or directory
    packages = _workspace_packages(root) if (root / 'pnpm-workspace.yaml').is_file() else []
    # A workspace that lists only its root package, to hold pnpm settings, is one package.
    if not packages or packages == [root / 'package.json']:
        selected = [task for task in TURBO_TASKS if task in _scripts(directory / 'package.json')]
        return [tool_path('turbo'), '--skip-infer', 'run', *selected, '--single-package', '--concurrency=2'] if selected else None
    inner = [(directory / path).resolve() for path in nested]
    owned = [manifest for manifest in packages if manifest.parent != root and manifest.parent.is_relative_to(directory)
             and not any(manifest.parent.is_relative_to(folder) for folder in inner)]
    members = set().union(set(), *(_scripts(manifest) for manifest in owned))
    config = next((root / name for name in ('turbo.json', 'turbo.jsonc') if (root / name).is_file()), None)
    if config is None:
        # Without a turbo.json, Turbo runs each package's own scripts, the root's included.
        rooted = _scripts(root / 'package.json') if directory == root else set()
        mode = ['--experimental-allow-no-turbo-json']
    else:
        try:
            defined = set(workers.jsonc(config.read_text()).get('tasks') or {})
        except (ValueError, AttributeError):
            defined = set()
        # A root script is a Turbo task only when turbo.json declares it as //#task.
        rooted = {task for task in _scripts(root / 'package.json') if f'//#{task}' in defined} if directory == root else set()
        mode = []
    selected = [task for task in TURBO_TASKS if task in members | rooted]
    if not selected:
        return None
    filters = []
    if enclosing is not None or inner:
        filters = [*(['--filter=//'] if rooted & set(selected) else []),
                   *(f'--filter=./{manifest.parent.relative_to(root).as_posix()}' for manifest in owned)]
    location = ['--cwd', str(root)] if enclosing is not None else []
    return [tool_path('turbo'), '--skip-infer', 'run', *selected, *location, *filters, *mode, '--concurrency=2']


def _web_lint(skip, component):
    # eslint-plugin-astro loads jsx-a11y and the TypeScript parser from the working
    # directory, so Node's fallback path points it at the engine's own packages.
    eslint = ['env', f'NODE_PATH={toolchains.node_modules()}', tool_path('eslint'),
              '--config', eslint_config(component['kind'], component.get('frameworks', ()))]
    # A component of shell, Rust or Markdown sources leaves ESLint nothing to lint,
    # which ESLint reports as an error unless told otherwise.
    return [[*eslint, '--no-warn-ignored', '--no-error-on-unmatched-pattern',
             *(argument for pattern in skip for argument in ('--ignore-pattern', pattern)), '.'],
            # The formatter's own command, so the lane accepts exactly what ./run format writes.
            [*toolchains.formatter('prettier', check=True)[:-1], '--ignore-unknown', '--', '.',
             *(f'!{pattern}' for pattern in skip)]]


def doctor(config, runner=execute):
    kinds = toolchains.needed_by(config.components, config.root)
    tools = {'git', 'gh', 'python3'}
    if kinds & WEB:
        tools.add('pnpm')
    if kinds & toolchains.APPLE:
        tools |= {'swift', 'xcodebuild', 'xcrun'}
    if kinds & {'gradle', 'kotlin'}:
        tools.add('java')
    if 'flatpak' in kinds:
        tools |= {'flatpak', 'flatpak-builder', 'xvfb-run'}
    if 'homebrew-tap' in kinds:
        tools.add('brew')
    if 'dotnet' in kinds:
        tools.add('dotnet')
    report = {f'tool:{tool}': shutil.which(tool, path=toolchains.environment().get('PATH')) is not None for tool in sorted(tools)}
    report.update(toolchains.version_report(toolchains.required_tools(kinds) | {'python'}))
    required = set()
    if kinds & XCODE:
        required |= {'APPLE_CERTIFICATE', 'APPLE_CERTIFICATE_PASSWORD', 'APPLE_API_PRIVATE_KEY', 'APPLE_API_KEY_ID', 'APPLE_API_ISSUER'}
        if 'direct' in channels(config):
            required.add('SPARKLE_PRIVATE_KEY')
    report.update({f'credential:{name}': bool(os.environ.get(name)) for name in sorted(required)})
    return report


def _services(selected, runner):
    """Start the declared standard test services on the local Docker host."""
    images = toolchains.load()['services']
    started = []
    for name in sorted({service for item in selected for service in item.get('services', [])}):
        port = {'postgres': '5432', 'redis': '6379'}[name]
        command = ['docker', 'run', '--detach', '--rm', '--name', f'studio-{name}', '--publish', f'127.0.0.1:{port}:{port}',
                   *(['--env', 'POSTGRES_PASSWORD=studio', '--env', 'POSTGRES_USER=studio', '--env', 'POSTGRES_DB=studio'] if name == 'postgres' else []),
                   images[name]]
        if runner(command, None):
            raise RuntimeError(f'Test service {name} did not start')
        started.append(command)
    return started


def _device_test_results(directory, since):
    """The test cases in each device test result written after `since`, or None for a file that stops short."""
    yield from android_acceptance.device_test_results(directory, since)


def report_device_tests(directory, since, lines=12):
    """Count the device tests that ran and name each failed one.

    Gradle prints neither. It succeeds after running no tests at all, and its report may never be uploaded.
    """
    ran = skipped = failed = 0
    for path, cases in _device_test_results(directory, since):
        if cases is None:
            print(f'studio: {path.name} is incomplete, so the test process probably stopped early', file=sys.stderr)
            continue
        for case in cases:
            if case.find('skipped') is not None:
                skipped += 1
                continue
            ran += 1
            problems = [*case.findall('failure'), *case.findall('error')]
            failed += bool(problems)
            for problem in problems:
                print(f'studio: failed device test {case.get("classname")}.{case.get("name")}', file=sys.stderr)
                for line in (problem.text or problem.get('message') or '').strip().splitlines()[:lines]:
                    print(f'  | {line.rstrip()}', file=sys.stderr)
    print(f'studio: device tests: {ran} ran, {failed} failed, {skipped} skipped', file=sys.stderr, flush=True)


def _component_commands(config, item, action, cwd, runner, target=None):
    if item['kind'] == 'flatpak' and action == 'build':
        from . import flatpak
        return flatpak.build(item, cwd, runner)
    if item['kind'] == 'flatpak' and action == 'setup':
        from . import flatpak
        steps = [(command, cwd) for command in flatpak.setup_commands(item, cwd)]
    elif action == 'build' and not item.get('build', {}).get('profile') and workers.derived(config.root, item):
        steps = workers.build_steps(config.root, item, 'staging')
    else:
        wrapper = gradle_wrapper(config.root, cwd) if item['kind'] == 'gradle' else './gradlew'
        commands = (check_commands(item, cwd, config.data.get('generated', ()), wrapper) if action == 'check'
                    else [native_command(item, action, wrapper, root=cwd, target=target)])
        steps = [(command, cwd) for command in filter(None, commands)]
    results = []
    # A file's time comes from a coarser clock than time.time(), so a result written at once can look older.
    started = time.time() - 1
    for command, directory in steps:
        failed = runner(command, directory)
        if failed and action == 'setup':
            # Setup only downloads, and a registry that refuses one request usually answers the next.
            print(f'studio: setup failed for component {item["id"]}; trying once more in {SETUP_RETRY_SECONDS} seconds',
                  file=sys.stderr, flush=True)
            time.sleep(SETUP_RETRY_SECONDS)
            failed = runner(command, directory)
        if action == 'connected' and not (target or {}).get('build_only'):
            if failed and android_acceptance.zero_xml_crash(cwd, started):
                print(f'studio: no device test XML was written for {item["id"]}; retrying once after emulator crash',
                      file=sys.stderr, flush=True)
                started = time.time() - 1
                failed = runner(command, directory)
            report_device_tests(cwd, started)
        if failed:
            raise RuntimeError(f'{action} failed for component {item["id"]}')
        results.append(command)
    return results


def _nested(config, component):
    """The folders, relative to this web component, of the other web components inside it."""
    base = (config.root / component['path']).resolve()
    found = set()
    for other in config.components:
        folder = (config.root / other['path']).resolve()
        if other['kind'] in WEB and folder != base and folder.is_relative_to(base):
            found.add(folder.relative_to(base).as_posix())
    return sorted(found)


def _web_manifests(config, selected):
    """Each package.json inside a selected web component, paired with the innermost component that holds it."""
    components = sorted(((item, (config.root / item['path']).resolve()) for item in selected if item['kind'] in WEB),
                        key=lambda pair: len(pair[1].parts), reverse=True)
    found = {}
    for item, base in components:
        if not base.is_dir():
            continue
        for relative in toolchains.sources(base, 'package.json'):
            path = base / relative
            if path.name == 'package.json':
                found.setdefault(path, item)
    return sorted(((item, path) for path, item in found.items()), key=lambda pair: str(pair[1]))


def run(config, action, *, component=None, env=None, apply=False, gate=True, runner=execute, target=None, exclude=()):
    if action == 'doctor':
        return doctor(config, runner)
    if action == 'provision':
        if not env:
            raise ValueError('Provision requires --env')
        from . import providers
        return providers.provision(config, env=env, apply=apply, runner=runner)
    if action == 'check' and gate:
        from .conformance import check
        check(config)
    selected_component = component
    if action == 'dev' and selected_component is None:
        development = config.data.get('development')
        if development is not None:
            selected_component = development['component']
    selected = [
        item for item in config.components
        if (selected_component is None or item['id'] == selected_component) and item['id'] not in exclude
    ]
    if action == 'baseline-profile' and selected_component is None:
        selected = [item for item in selected if baseline_profiles.required(item)]
        if not selected:
            raise ConfigError('No component ships through Play, so none has a Baseline Profile')
    if action == 'baseline-profile' and runner is execute:
        runner = baseline_profiles.record
    if selected_component is not None and not selected:
        raise ConfigError(f'Unknown component: {selected_component}')
    results = []
    rewritten = set()
    if action == 'setup':
        from . import hooks
        from .ci_setup import sign_in_to_packages
        from .conformance import write_canonical_files
        # Setup moves a clone to the current v1, and the launcher and caller workflow belong to v1.
        # A workflow run builds exactly the commit it checked out, and the candidate refuses a changed
        # file. The conformance gate has already accepted these files or stopped the run.
        if os.environ.get('GITHUB_ACTIONS') != 'true':
            for relative in write_canonical_files(config.root):
                print(f'Wrote the standard {relative}; commit it with your next change')
        hooks.install(config.root)
        sign_in_to_packages()
        # An image-only service builds inside Docker, so it needs none of the Node tools.
        toolchains.ensure(toolchains.needed_by([item for item in selected if item['kind'] != 'cloud-run'
                                                or uses_node(item, config.root / item['path'])], config.root))
        for item, manifest in _web_manifests(config, selected):
            if toolchains.write_package_manager(manifest, required=manifest.parent == (config.root / item['path']).resolve()):
                print(f'Set the standard packageManager and Cloudflare tools in {os.path.relpath(manifest, config.root)}')
                # pnpm records both in the lockfile, so the write above always leaves it stale.
                rewritten.add(item['id'])
        if any(item['kind'] == 'macos' for item in selected) and 'direct' in channels(config):
            from .tools import prepare_sparkle
            prepare_sparkle()
        results += _services(selected, runner)
    for item in selected:
        cwd = (config.root / item['path']).resolve()
        if not cwd.is_relative_to(config.root) or not cwd.is_dir():
            raise ConfigError(f'Component directory does not exist: {item["id"]}')
        if action == 'acceptance':
            from . import acceptance
            with inputs(item):
                acceptance.run(config.root, item, runner)
            continue
        if item['kind'] == 'scripts':
            item = {**item, '_locked': (cwd / 'pnpm-lock.yaml').is_file()}
        if item['kind'] in WEB:
            item = {**item, '_nested': _nested(config, item), '_repository': str(config.root)}
        if action == 'build' and item.get('build', {}).get('profile') == 'static-copy':
            source = (cwd / item['build']['source']).resolve()
            target = (cwd / item['build']['output']).resolve()
            if not source.is_relative_to(config.root) or not target.is_relative_to(config.root) or source == target or target.is_relative_to(source):
                raise ConfigError('Static copy paths must be distinct repository directories')
            shutil.copytree(source, target, dirs_exist_ok=True)
            continue
        if item['id'] in rewritten:
            item = {**item, '_refresh_lockfile': True}
        with inputs(item):
            results += _component_commands(config, item, action, cwd, runner, target)
    return results
