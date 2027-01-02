"""Build and deploy Cloudflare Worker components from their native configuration.

The component kind and the configuration file it carries decide every command.
A `cloudflare.config.ts`, the Studio's standard, builds with the Cloudflare CLI into a
self-contained Build Output Specification tree; any Wrangler configuration builds a bundle with
`wrangler deploy --dry-run`. Promotion deploys those exact files.
"""
import json
import os
import re
from pathlib import Path
import shutil
import tempfile
import tomllib

from .providers import execute, probe
from .toolchains import tool_path

CONFIGURATIONS = ('cloudflare.config.ts', 'wrangler.jsonc', 'wrangler.json', 'wrangler.toml', 'wrangler.config.ts')
ENVIRONMENTS = ('staging', 'production')
KINDS = {'cloudflare-worker', 'static-site'}
CF_OUTPUT = Path('.cloudflare/output')
WRANGLER_OUTPUT = Path('.studio/worker')
# cf builds by running the component's own Wrangler. Wrangler 4.173 writes version 1 of the Build Output
# Specification, which cf reads from 1.0 and which moves the account ID under `settings`.
SPECIFICATION = CF_OUTPUT / 'v1'
ASSETS = SPECIFICATION / 'workers/default/assets'


def config_path(root, component):
    base = (Path(root) / component['path']).resolve()
    declared = component.get('deploy', {}).get('config')
    if declared:
        path = (base / declared).resolve()
        if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
            raise ValueError(f'{component["id"]} declares a Worker configuration that does not exist: {declared}')
        return path
    return next((base / name for name in CONFIGURATIONS if (base / name).is_file()), None)


def flavor(path):
    return 'cf' if Path(path).name == 'cloudflare.config.ts' else 'wrangler'


def derived(root, component):
    """Components without explicit build facts take every Worker command from their configuration."""
    return component['kind'] in KINDS and 'output' not in component.get('build', {}) and config_path(root, component) is not None


def _build_script(directory):
    try:
        manifest = json.loads((directory / 'package.json').read_text())
    except (OSError, ValueError):
        return False
    return isinstance(manifest, dict) and isinstance(manifest.get('scripts'), dict) and 'build' in manifest['scripts']


def jsonc(text):
    """JSON with the comments and trailing commas Wrangler accepts, read without touching strings."""
    output, index, quoted = [], 0, False
    while index < len(text):
        char = text[index]
        if quoted:
            output.append(char)
            if char == '\\':
                output.append(text[index + 1:index + 2])
                index += 1
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
            output.append(char)
        elif text.startswith('//', index):
            index = text.find('\n', index)
            index = len(text) if index < 0 else index
            continue
        elif text.startswith('/*', index):
            index = text.index('*/', index) + 2
            continue
        elif char in '}]':
            while output and output[-1].isspace():
                output.pop()
            if output and output[-1] == ',':
                output.pop()
            output.append(char)
        else:
            output.append(char)
        index += 1
    return json.loads(''.join(output))


def settings(config):
    """The declared Wrangler settings; a TypeScript configuration states nothing readable."""
    config = Path(config)
    if config.suffix == '.toml':
        return tomllib.loads(config.read_text())
    if config.suffix in {'.json', '.jsonc'}:
        return jsonc(config.read_text())
    return {}


def _environment_settings(config, environment):
    """The settings Wrangler applies to one environment: its own section over the inheritable top level."""
    declared = settings(config)
    section = (declared.get('env') or {}).get(environment) if environment else None
    if not isinstance(section, dict):
        return declared
    # Wrangler never inherits vars or containers into an environment, so those come only from its section.
    inherited = {key: value for key, value in declared.items() if key not in {'env', 'vars', 'containers', 'durable_objects'}}
    return {**inherited, **section}


def _assets(config, environment=None):
    if flavor(config) != 'wrangler':
        return None
    declared = _environment_settings(config, environment)
    directory = declared.get('assets', {}).get('directory') if isinstance(declared.get('assets'), dict) else None
    return (config.parent / directory).resolve() if directory else None


def stage_assets(root, component, environment):
    """Carry a Wrangler Worker's static assets in its candidate, because its bundle does not hold them."""
    config = config_path(root, component)
    source = _assets(config, environment if component.get('distribution') else None) if config else None
    if source is None:
        return
    if not source.is_relative_to(Path(root).resolve()) or not source.is_dir():
        raise ValueError(f'{component["id"]} declares Worker assets that do not exist: {source}')
    target = output_directory(root, component, environment) / 'assets'
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(source, target)


def output_directory(root, component, environment):
    config = config_path(root, component)
    if flavor(config) == 'cf':
        return config.parent / CF_OUTPUT
    return config.parent / WRANGLER_OUTPUT / environment


# cf hands its own configuration loader to anyone who installs it, so a function, a promise or a nested
# configuration means here what it means to `cf build`.
_READ_TEXT_BINDINGS = '''
const [loader, path, mode] = process.argv.slice(1);
const { loadAndParseConfig } = await import(loader);
const { config } = await loadAndParseConfig(path, { mode, isPreview: false });
const text = Object.entries(config.worker?.env ?? {}).filter(([, binding]) => binding?.type === 'text');
process.stdout.write(JSON.stringify(Object.fromEntries(text.map(([name, { value }]) => [name, value]))));
'''


def _text_bindings(config, environment):
    """The plain-text settings a `cloudflare.config.ts` gives its Worker in one environment."""
    loader = Path(tool_path('cf')).parent.parent / '@cloudflare/config/dist/index.mjs'
    return json.loads(execute(['node', '--input-type=module', '--eval', _READ_TEXT_BINDINGS,
                               loader.as_uri(), str(config), environment], cwd=config.parent, capture=True))


def build_variables(config, component, environment):
    """What every build step of one environment sees: the environment's name and its Worker's plain-text vars.

    A framework that inlines public settings at build time, such as Next.js or Vite, then builds each
    environment with the values that environment serves, declared once beside the Worker.
    """
    from .config import RESERVED_INPUTS
    if config is None:
        declared = {}
    elif flavor(config) == 'cf':
        declared = _text_bindings(config, environment)
    else:
        declared = _environment_settings(config, environment if component.get('distribution') else None).get('vars') or {}
    variables = {name: value for name, value in declared.items()
                 if isinstance(value, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) and not RESERVED_INPUTS.fullmatch(name)}
    return {**variables, 'STUDIO_ENVIRONMENT': environment}


def build_steps(root, component, environment):
    if environment not in ENVIRONMENTS:
        raise ValueError(f'Workers build for {", ".join(ENVIRONMENTS)} only')
    base = (Path(root) / component['path']).resolve()
    config = config_path(root, component)
    variables = ['env', *(f'{name}={value}' for name, value in sorted(build_variables(config, component, environment).items()))]
    steps = [([*variables, 'pnpm', 'run', 'build'], base)] if _build_script(base) else []
    if config is None:
        if not steps:
            raise ValueError(f'{component["id"]} has neither a build script nor a Worker configuration')
        return steps
    if flavor(config) == 'cf':
        steps.append(([*variables, tool_path('cf'), 'build', '--mode', environment], config.parent))
    else:
        # Only a component the engine deploys must declare the staging and production environments.
        selected = ['--env', environment] if component.get('distribution') else []
        steps.append(([*variables, tool_path('wrangler'), 'deploy', '--dry-run', '--config', config.name,
                       '--outdir', (WRANGLER_OUTPUT / environment).as_posix(), *selected, *_build_facts()], config.parent))
    return steps


def _build_facts():
    """Constants a Wrangler bundle can read, because its configuration cannot read the environment.

    A component built from cloudflare.config.ts reads STUDIO_VERSION and STUDIO_BUILD there itself.
    """
    return [part for name in ('STUDIO_VERSION', 'STUDIO_BUILD') if os.environ.get(name)
            for part in ('--define', f'{name}:{json.dumps(os.environ[name])}')]


REGISTRY = 'registry.cloudflare.com'


def container_images(root, component, environment, source_sha, runner=execute):
    """Build and push each container image one environment's Worker declares, and name the pushed images.

    Promotion deploys the reviewed configuration with these references in place of the Dockerfiles,
    so it ships exactly the images built here and never rebuilds one.
    """
    config = config_path(root, component)
    if config is None or flavor(config) != 'wrangler':
        return {}
    declared = _environment_settings(config, environment if component.get('distribution') else None)
    account = declared.get('account_id') or os.environ.get('CLOUDFLARE_ACCOUNT_ID')
    worker = declared.get('name') or component['id']
    images = {}
    for container in declared.get('containers') or []:
        image = container.get('image', '')
        dockerfile = (config.parent / image).resolve()
        if image.startswith(REGISTRY) or not dockerfile.is_file():
            continue
        if not account:
            raise ValueError(f'{component["id"]} builds a container image but names no Cloudflare account')
        if not dockerfile.is_relative_to(Path(root).resolve()):
            raise ValueError(f'{component["id"]} declares a container image outside the repository')
        context = (config.parent / container.get('image_build_context', str(Path(image).parent))).resolve()
        name = re.sub(r'[^a-z0-9]+', '-', f'{worker}-{container["class_name"]}'.lower()).strip('-')
        tag = f'{name}:{source_sha}'
        # Cloudflare runs containers on x86-64 whatever machine built them.
        runner(['docker', 'build', '--platform', 'linux/amd64', '--file', str(dockerfile), '--tag', tag, str(context)], cwd=config.parent)
        runner([tool_path('wrangler'), 'containers', 'push', tag], cwd=config.parent,
               env={**os.environ, 'CLOUDFLARE_ACCOUNT_ID': account})
        images[container['class_name']] = f'{REGISTRY}/{account}/{tag}'
    return images


def push_built_images(root, component, environment, source_sha, runner=execute):
    """Push each container image `cf build` left in Docker, and name the pushed images in its output.

    The output refers to those images by a local tag, which the machine that promotes the candidate does
    not have and which the next environment's build removes. An image already in a registry stays as it is.
    """
    built = config_path(root, component).parent
    for path in sorted((built / SPECIFICATION / 'containers').glob('*/container.config.json')):
        account, worker = _output_settings(built)
        container = json.loads(path.read_text())
        # A Durable Object that starts its own containers names several images; any other container has one.
        named = container.get('images') or {}
        for holder, key, label in [*((named, name, name) for name in named), *([(container, 'image', '')] if container.get('image') else [])]:
            local = holder[key].get('localReference')
            if not local:
                continue
            name = re.sub(r'[^a-z0-9]+', '-', f'{worker["name"]}-{container["name"]}-{label}'.lower()).strip('-')
            tag = f'{name}:{source_sha}'
            runner(['docker', 'tag', local, tag], cwd=built)
            runner([tool_path('cf'), 'containers', 'push', '--mode', environment, '--tag', tag], cwd=built,
                   env={**os.environ, 'CLOUDFLARE_ACCOUNT_ID': account})
            holder[key] = {'reference': f'{REGISTRY}/{account}/{tag}'}
        path.write_text(json.dumps(container))


def pin_images(reviewed, images):
    """Point the reviewed Wrangler configuration's containers at the images the candidate pushed."""
    if not any(images.values()):
        return
    declared = settings(reviewed)
    for environment, pushed in images.items():
        section = (declared.get('env') or {}).get(environment) if environment else declared
        for container in (section or {}).get('containers') or []:
            if container.get('class_name') in pushed:
                container['image'] = pushed[container['class_name']]
                container.pop('image_build_context', None)
    reviewed.write_text(json.dumps(declared, indent=2) + '\n')


def add_assets(staged, files):
    """Publish extra files, such as a Sparkle feed, as static assets of a prebuilt Worker."""
    assets = (Path(staged) / ASSETS).resolve()
    if not assets.is_dir():
        raise ValueError('The update host must be a Worker with static assets built from cloudflare.config.ts')
    for relative, source in files.items():
        target = (assets / relative).resolve()
        if not target.is_relative_to(assets) or target == assets:
            raise ValueError(f'Update files must stay inside the Worker assets: {relative}')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def _secrets_file(component, environment):
    """The private file the credentials step staged for this Worker, when it declares secrets."""
    if not component.get('deploy', {}).get('secret_names', {}).get(environment):
        return None
    from .credentials import worker_secrets_path
    path = worker_secrets_path(component['id'])
    if not path.is_file():
        raise ValueError(f'{component["id"]} declares {environment} secrets, but the credentials step staged none')
    return path


def _output_settings(staged):
    output = Path(staged) / SPECIFICATION
    try:
        account = json.loads((output / 'config.json').read_text())['settings']['accountId']
        worker = json.loads((output / 'workers/default/worker.config.json').read_text())
    except (OSError, ValueError, KeyError):
        raise ValueError('The Worker output names no account or bindings to migrate against') from None
    return account, worker


def _cf_deploy(staged, environment, message, secrets, runner):
    command = [tool_path('cf'), 'deploy', '--prebuilt', '--mode', environment, '--provision=false', '--message', message]
    runner([*command, *(['--secrets-file', str(secrets)] if secrets else [])], cwd=staged)


def _migrate(component, staged, environment, directory, secrets, source_sha, runner):
    """Apply pending D1 migrations to the database the reviewed output binds, inside a maintenance window.

    The Worker that ships last is always the reviewed output, so a run that stops halfway
    leaves the next deployment to finish the migrations and end maintenance.
    """
    migrations = component['migrations']
    binding, maintenance = migrations['binding'], migrations.get('maintenance')
    account, worker = _output_settings(staged)
    env = worker.get('env', {})
    database = env.get(binding, {})
    if database.get('type') != 'd1' or not database.get('id') or not database.get('name'):
        raise ValueError(f'The reviewed Worker must bind {binding} to a D1 database by name and id')
    if maintenance and env.get(maintenance) != {'type': 'text', 'value': 'false'}:
        raise ValueError(f'The reviewed Worker must bind {maintenance} as the text "false"; the engine turns it on')
    if directory is None or not Path(directory).is_dir():
        raise ValueError('The candidate holds no reviewed migrations')
    variables = {**os.environ, 'CLOUDFLARE_ACCOUNT_ID': account}
    identity = json.loads(runner([tool_path('cf'), 'd1', 'get', database['id']], cwd=staged, capture=True, env=variables))
    if identity.get('uuid') != database['id'] or identity.get('name') != database['name']:
        raise ValueError(f'D1 database {database["id"]} is not {database["name"]}; nothing was changed')
    location = ['--dir', str(directory)]
    pending = json.loads(runner([tool_path('cf'), 'd1', 'migrations', 'list', database['id'], *location],
                                cwd=staged, capture=True, env=variables) or '[]')
    if not pending:
        return
    if maintenance:
        with tempfile.TemporaryDirectory() as temporary:
            window = Path(temporary)
            shutil.copytree(Path(staged) / CF_OUTPUT, window / CF_OUTPUT)
            closed = {**worker, 'env': {**env, maintenance: {'type': 'text', 'value': 'true'}}}
            (window / SPECIFICATION / 'workers/default/worker.config.json').write_text(json.dumps(closed))
            _cf_deploy(window, environment, f'maintenance for source {source_sha}', secrets, runner)
    runner([tool_path('cf'), 'd1', 'migrations', 'apply', database['id'], *location], cwd=staged, env=variables)


def _migrate_postgres(component, directory, secrets, runner):
    """Run the reviewed Postgres migrator against the environment's database before its Worker ships.

    The migrator is the `migrate.mjs` the component's build wrote into its migrations directory,
    beside every file it reads. It receives the environment's Worker secrets, so it connects to the
    same database the Worker does, and it must apply only what is pending.
    """
    if directory is None or not (Path(directory) / 'migrate.mjs').is_file():
        raise ValueError(f'The candidate holds no reviewed migrate.mjs for {component["id"]}')
    if secrets is None:
        raise ValueError(f'{component["id"]} migrates a Postgres database but declares no secrets to reach it')
    values = json.loads(Path(secrets).read_text())
    runner(['node', 'migrate.mjs'], cwd=directory, env={**os.environ, **values})


def deploy(component, staged, environment, kind, *, source_sha, config=None, migrations=None, runner=execute):
    """Deploy prebuilt files without rebuilding, then probe production."""
    if environment not in ENVIRONMENTS:
        raise ValueError(f'Workers deploy to {", ".join(ENVIRONMENTS)} only')
    staged = Path(staged)
    secrets = _secrets_file(component, environment)
    if kind == 'cf':
        if (component.get('migrations') or {}).get('type') == 'postgres':
            _migrate_postgres(component, migrations, secrets, runner)
        elif component.get('migrations'):
            _migrate(component, staged, environment, migrations, secrets, source_sha, runner)
        _cf_deploy(staged, environment, f'source {source_sha}', secrets, runner)
    else:
        if (component.get('migrations') or {}).get('type') == 'd1':
            raise ValueError('D1 migrations deploy only with a Worker built from cloudflare.config.ts')
        if component.get('migrations'):
            _migrate_postgres(component, migrations, secrets, runner)
        upload = ['--secrets-file', str(secrets)] if secrets else []
        assets = ['--assets', 'assets'] if (staged / 'assets').is_dir() else []
        bundles = sorted(path.name for path in staged.iterdir() if path.suffix in {'.js', '.mjs'})
        if not bundles and config is not None and assets:
            # An assets-only Worker has no script to carry STUDIO_SOURCE_SHA.
            runner([tool_path('wrangler'), 'deploy', '--config', str(config), '--env', environment, *assets, *upload], cwd=staged)
        elif len(bundles) != 1 or config is None:
            raise ValueError('A Wrangler candidate must hold one bundled entry point and its configuration')
        else:
            runner([tool_path('wrangler'), 'deploy', bundles[0], '--no-bundle', '--config', str(config), '--env', environment,
                    *assets, '--var', f'STUDIO_SOURCE_SHA:{source_sha}', *upload], cwd=staged)
    if environment == 'production' and component.get('health_url'):
        probe(component['health_url'])
    return {'state': 'completed', 'environment': environment}
