"""Build and deploy Cloudflare Worker components from their native configuration.

The component kind and the configuration file it carries decide every command.
A `cloudflare.config.ts` builds with the Cloudflare CLI into a self-contained
Build Output Specification tree; any Wrangler configuration builds a bundle with
`wrangler deploy --dry-run`. Promotion deploys those exact files.
"""
import json
from pathlib import Path
import shutil
import tomllib

from .providers import execute, probe
from .toolchains import tool_path

CONFIGURATIONS = ('cloudflare.config.ts', 'wrangler.jsonc', 'wrangler.json', 'wrangler.toml', 'wrangler.config.ts')
ENVIRONMENTS = ('staging', 'production')
KINDS = {'cloudflare-worker', 'static-site'}
CF_OUTPUT = Path('.cloudflare/output')
WRANGLER_OUTPUT = Path('.studio/worker')
# The Build Output Specification keeps the default Worker's static assets here.
ASSETS = CF_OUTPUT / 'v0/workers/default/assets'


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


def _jsonc(text):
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
        return _jsonc(config.read_text())
    return {}


def _assets_only(config):
    if flavor(config) != 'wrangler':
        return None
    declared = settings(config)
    directory = declared.get('assets', {}).get('directory') if isinstance(declared.get('assets'), dict) else None
    return None if declared.get('main') or not directory else (config.parent / directory).resolve()


def stage_assets(root, component, environment):
    """Carry an assets-only Worker's files in its candidate, because it has no bundle to hold them."""
    config = config_path(root, component)
    source = _assets_only(config) if config else None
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


def build_steps(root, component, environment):
    if environment not in ENVIRONMENTS:
        raise ValueError(f'Workers build for {", ".join(ENVIRONMENTS)} only')
    base = (Path(root) / component['path']).resolve()
    steps = [(['pnpm', 'run', 'build'], base)] if _build_script(base) else []
    config = config_path(root, component)
    if config is None:
        if not steps:
            raise ValueError(f'{component["id"]} has neither a build script nor a Worker configuration')
        return steps
    if flavor(config) == 'cf':
        steps.append(([tool_path('cf'), 'build', '--mode', environment], config.parent))
    else:
        # Only a component the engine deploys must declare the staging and production environments.
        selected = ['--env', environment] if component.get('distribution') else []
        steps.append(([tool_path('wrangler'), 'deploy', '--dry-run', '--config', config.name,
                       '--outdir', (WRANGLER_OUTPUT / environment).as_posix(), *selected], config.parent))
    return steps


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


def deploy(component, staged, environment, kind, *, source_sha, config=None, runner=execute):
    """Deploy prebuilt files without rebuilding, then probe production."""
    if environment not in ENVIRONMENTS:
        raise ValueError(f'Workers deploy to {", ".join(ENVIRONMENTS)} only')
    staged = Path(staged)
    if kind == 'cf':
        runner([tool_path('cf'), 'deploy', '--prebuilt', '--mode', environment, '--provision=false',
                '--message', f'source {source_sha}'], cwd=staged)
    else:
        bundles = sorted(path.name for path in staged.iterdir() if path.suffix in {'.js', '.mjs'})
        if not bundles and config is not None and (staged / 'assets').is_dir():
            # An assets-only Worker has no script to carry STUDIO_SOURCE_SHA.
            runner([tool_path('wrangler'), 'deploy', '--config', str(config), '--env', environment, '--assets', 'assets'], cwd=staged)
        elif len(bundles) != 1 or config is None:
            raise ValueError('A Wrangler candidate must hold one bundled entry point and its configuration')
        else:
            runner([tool_path('wrangler'), 'deploy', bundles[0], '--no-bundle', '--config', str(config), '--env', environment,
                    '--var', f'STUDIO_SOURCE_SHA:{source_sha}'], cwd=staged)
    if environment == 'production' and component.get('health_url'):
        probe(component['health_url'])
    return {'state': 'completed', 'environment': environment}
