"""Read product declarations: facts only, against one closed schema.

A product declares what it is, never how to build, check or ship it. Every
level of the document is closed, so an unknown key fails instead of becoming
a private extension that only one product understands.
"""
from dataclasses import dataclass
from pathlib import Path
import re
import yaml

from . import commits, toolchains, versioning

KINDS = {'macos', 'ios', 'swiftpm', 'pnpm', 'gradle', 'cloud-run', 'cloudflare-worker', 'static-site', 'scripts', 'flatpak',
         'homebrew-tap', 'dotnet'}
DISTRIBUTIONS = {
    'macos': {'direct', 'app-store'},
    'ios': {'app-store'},
    'swiftpm': set(),
    'gradle': {'play', 'maven'},
    'pnpm': {'npm'},
    'cloudflare-worker': {'workers'},
    'static-site': {'workers'},
    'cloud-run': {'cloud-run'},
    'scripts': set(),
    'flatpak': set(),
    'homebrew-tap': set(),
    'dotnet': set(),
}
REQUIRED_DISTRIBUTION = {'macos', 'cloud-run'}
SERVICES = {'postgres', 'redis'}
# Play form factors in version-code order; play.candidate_version_codes numbers them in this order.
FORM_FACTORS = ('phone', 'wear', 'tv', 'automotive')
FRAMEWORKS = {'react', 'next', 'astro'}
# The gateways a production probe may need to pass; each maps to one standard service token.
HEALTH_ACCESS = {'cloudflare-access'}
# Image build arguments the engine fills from studio/toolchains.json for every image.
IMAGE_PINS = {'NODE_VERSION': 'node', 'PNPM_VERSION': 'pnpm'}
TOP_LEVEL = {'schema', 'product', 'repository', 'owner_repository', 'components', 'release', 'development', 'infrastructure',
             'commit_scopes', 'commit_identity', 'generated'}
# Kinds that Xcode builds from a project or workspace and a scheme.
XCODE = {'macos', 'ios'}
# Kinds whose lane may run on a hosted Mac when their tests call Apple tools. Every other kind
# fixes its runner: Apple kinds need Xcode, Gradle needs KVM for emulators, Flatpak and Cloud Run
# need Linux and Docker, .NET runs on Windows and a Homebrew tap installs on a Mac.
PLATFORM_KINDS = {'pnpm', 'cloudflare-worker', 'static-site', 'scripts'}
# Settings the engine owns for signing, versioning and updates; a product never sets them.
ENGINE_SETTINGS = re.compile(r'(?:CODE_SIGN|PROVISIONING_PROFILE|DEVELOPMENT_TEAM|MARKETING_VERSION|CURRENT_PROJECT_VERSION'
                             r'|ARCHS|ONLY_ACTIVE_ARCH|INFOPLIST_KEY_SU|STUDIO_PROFILE_)')
# Commit facts name product domains, which may share a name with a command word.
COMMIT_FACTS = {'commit_scopes', 'commit_identity'}
RELEASE = {'required_checks', 'required_evidence', 'next_version', 'version', 'macos', 'store',
           'hosting', 'dependencies', 'compatibility_versions', 'credential_bindings'}
COMPONENT = {'id', 'kind', 'path', 'platform', 'privileged', 'distribution', 'build', 'deploy', 'publish', 'migrations', 'health_url',
             'health_access', 'services',
             # Apple facts
             'project', 'workspace', 'scheme', 'test_plan', 'ui_test_plan', 'test_mode', 'bundle_id', 'app_name', 'app_store_id',
             'min_system_version', 'store_configuration', 'build_settings', 'store_scheme', 'entitlements',
             'store_entitlements', 'nested_binaries', 'nested_entitlements', 'direct_provisioning_profiles',
             'store_provisioning_profiles', 'macos', 'testflight_url', 'testflight',
             # Android facts
             'application_id', 'emulator', 'form_factor', 'google_services', 'release_variant', 'sideload_variant',
             'internal_testing_url', 'screenshot_shards',
             # Builds and records the candidate artifact without delivering it
             'hold',
             # Non-secret values the build reads from its environment
             'inputs',
             # Web facts: the frameworks whose lint rules the component gets
             'frameworks',
             # Linux desktop facts
             'manifest'}
WORKER_KINDS = {'cloudflare-worker', 'static-site'}
WORKER_MIGRATIONS = {'type', 'binding', 'directory', 'maintenance'}
BUILD = {'configuration', 'output', 'include', 'profile', 'environment', 'image_repository', 'dockerfile', 'arguments', 'source'}
RETIRED = {
    'toolchain': 'toolchain is pinned once by the standard in studio/toolchains.json; remove it',
    'checks': 'checks are derived from the component kind; remove checks',
    'legacy_files': 'legacy_files exceptions no longer exist; delete the legacy implementation',
    'channels': 'release channels moved to each component distribution',
    'dev': 'development commands are derived from the component kind; remove dev',
    'architectures': 'every macOS release is universal (arm64 and x86_64); remove architectures',
    'build_setting': 'the engine passes each direct profile as STUDIO_PROFILE_<BUNDLE>; declare only the profile name',
}
EXECUTABLE = {'argv', 'command', 'commands', 'script', 'scripts', 'run', 'shell', 'exec', 'tasks', 'hook', 'hooks',
              'release_hooks', 'pre_release', 'post_release'}
# Inputs are public build values. These prefixes belong to the runner, the toolchain and the engine.
RESERVED_INPUTS = re.compile(r'(?:PATH|HOME|SHELL|TMPDIR|CI|(?:GITHUB|RUNNER|ACTIONS|ANDROID|JAVA|GRADLE|ORG_GRADLE|STUDIO|XDG|NODE|NPM|PNPM)_\w*)')
SECRET_INPUTS = re.compile(r'\w*(?:SECRET|TOKEN|PASSWORD|PASSPHRASE|KEY|CREDENTIALS?)')
CREDENTIALS = {'secret', 'secrets', 'password', 'api_token', 'private_key', 'token', 'credentials', 'env'}


class ConfigError(ValueError):
    pass


class _DeclarationLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in mapping:
            raise ConfigError('Declaration mapping keys must be unique strings')
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_DeclarationLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


@dataclass(frozen=True)
class Config:
    root: Path
    data: dict

    @property
    def product(self):
        return self.data['product']

    @property
    def components(self):
        return tuple(self.data['components'])

    def __getitem__(self, key):
        return self.data[key]


def packaged(component):
    """Whether a candidate packages this component. An App Store app is packaged once its store record exists."""
    if component.get('distribution') is None:
        return False
    return component['distribution'] != 'app-store' or 'app_store_id' in component


def channels(config):
    """The Apple distribution channels the product's macOS components use."""
    data = config.data if hasattr(config, 'data') else config
    return sorted({item['distribution'] for item in data['components'] if item['kind'] == 'macos'})


def _reject_policy(value, prefix=''):
    if isinstance(value, dict):
        for key, child in value.items():
            name = str(key).lower()
            if not prefix and name in COMMIT_FACTS:
                continue
            if name == 'credential_bindings':
                if prefix != 'release.' or not isinstance(child, dict) or any(not re.fullmatch(r'[A-Z][A-Z0-9_]*', variable) or not isinstance(reference, str) or not re.fullmatch(r'projects/[^/]+/secrets/[^/]+/versions/(?:latest|[0-9]+)', reference) for variable, reference in child.items()):
                    raise ConfigError('Credential bindings must map environment names to Secret Manager resources')
                if any(variable.startswith('VERCEL_') for variable in child):
                    raise ConfigError('Retired hosting credentials are not supported by the Workers standard')
                continue
            if name in RETIRED:
                raise ConfigError(f'{prefix}{key}: {RETIRED[name]}')
            if name in EXECUTABLE:
                raise ConfigError(f'{prefix}{key} is a command; studio.yaml declares facts only')
            if name in CREDENTIALS or name.endswith(('_password', '_token', '_private_key')):
                raise ConfigError(f'{prefix}{key} cannot contain hooks or credentials')
            _reject_policy(child, f'{prefix}{key}.')
    elif isinstance(value, list):
        for child in value:
            _reject_policy(child, prefix)


def _closed(mapping, allowed, label):
    unknown = sorted(set(mapping) - allowed)
    if unknown:
        raise ConfigError(f'{label} has unknown keys: {", ".join(unknown)}')


def _relative_path(root, value, label):
    if not isinstance(value, str) or Path(value).is_absolute() or not (root / value).resolve().is_relative_to(root):
        raise ConfigError(f'{label} must remain inside the repository')


def _names(value, label):
    if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
        raise ConfigError(f'{label} must contain names')
    return value


def _daily_scenarios(identifier, emulator):
    scenarios = emulator.get('daily_scenarios')
    if scenarios is None:
        return
    if not isinstance(scenarios, list) or not scenarios:
        raise ConfigError(f'{identifier}.emulator.daily_scenarios must be a non-empty list')
    allowed = {'id', 'services', 'device', 'api_level', 'variant', 'timeout_minutes', 'test_class'}
    seen = set()
    managed = set(emulator.get('managed_devices') or ())
    for entry in scenarios:
        if not isinstance(entry, dict) or not set(entry) <= allowed:
            raise ConfigError(f'{identifier}.emulator.daily_scenarios entries may declare only {", ".join(sorted(allowed))}')
        scenario_id = entry.get('id')
        if not isinstance(scenario_id, str) or not re.fullmatch(r'[a-z][a-z0-9-]*', scenario_id) or scenario_id in seen:
            raise ConfigError(f'{identifier}.emulator.daily_scenarios requires unique lower-kebab id values')
        seen.add(scenario_id)
        services = entry.get('services')
        if services is not None and (not isinstance(services, list) or not set(services) <= SERVICES):
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id}.services must name standard services: {", ".join(sorted(SERVICES))}')
        device = entry.get('device')
        if device is not None and (not isinstance(device, str) or device not in managed):
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id}.device must name a declared managed device')
        level = entry.get('api_level')
        if level is not None and (type(level) is not int or not 21 <= level <= 99):
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id}.api_level must be an integer Android API level')
        variant = entry.get('variant')
        if variant is not None and (not isinstance(variant, str) or not re.fullmatch(r'[a-z][A-Za-z0-9]*', variant)):
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id}.variant must be a lower camel case Gradle name')
        timeout = entry.get('timeout_minutes')
        if timeout is not None and (type(timeout) is not int or not 1 <= timeout <= 120):
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id}.timeout_minutes must be 1 to 120')
        test_class = entry.get('test_class')
        if test_class is not None and (not isinstance(test_class, str) or not re.fullmatch(
            r'[A-Za-z_][\w.$]*(?:#[A-Za-z_][\w$]*)?(?:,[A-Za-z_][\w.$]*(?:#[A-Za-z_][\w$]*)?)*', test_class
        )):
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id}.test_class must name valid test classes')
        if device is None and level is None and not emulator.get('api_levels') and not managed:
            raise ConfigError(f'{identifier}.emulator.daily_scenarios.{scenario_id} requires device or api_level')


def _emulator(identifier, kind, emulator):
    """Device suites: emulator API levels, Gradle Managed Devices or groups, shards, and daily scenarios."""
    allowed = {'api_levels', 'daily_api_levels', 'variants', 'managed_devices', 'profile', 'shards', 'daily_scenarios'}
    if kind != 'gradle' or not isinstance(emulator, dict) or not set(emulator) <= allowed:
        raise ConfigError(f'{identifier}.emulator may declare only api_levels, daily_api_levels, variants, managed_devices, profile, shards and daily_scenarios')
    profile = emulator.get('profile')
    # An AVD hardware profile name, such as pixel_6, from `avdmanager list device`.
    if profile is not None and (not isinstance(profile, str) or not re.fullmatch(r'[a-z0-9_]+', profile)):
        raise ConfigError(f'{identifier}.emulator.profile must be an AVD device profile such as pixel_6')
    if not emulator.get('api_levels') and not emulator.get('managed_devices'):
        raise ConfigError(f'{identifier}.emulator must list api_levels or managed_devices')
    for key in ('api_levels', 'daily_api_levels'):
        levels = emulator.get(key)
        if levels is not None and (not isinstance(levels, list) or not levels or any(type(level) is not int or not 21 <= level <= 99 for level in levels)):
            raise ConfigError(f'{identifier}.emulator.{key} must list integer Android API levels')
    for key in ('variants', 'managed_devices'):
        names = emulator.get(key)
        # Gradle task names start with these, so they keep Gradle's lower camel case.
        if names is not None and (not isinstance(names, list) or not names or any(not isinstance(name, str) or not re.fullmatch(r'[a-z][A-Za-z0-9]*', name) for name in names)):
            raise ConfigError(f'{identifier}.emulator.{key} must list lower camel case Gradle names')
    shards = emulator.get('shards')
    if shards is not None:
        if type(shards) is not int or not 2 <= shards <= 10:
            raise ConfigError(f'{identifier}.emulator.shards must be 2 to 10')
        if not emulator.get('managed_devices'):
            raise ConfigError(f'{identifier}.emulator.shards requires managed_devices')
    _daily_scenarios(identifier, emulator)


def _testflight(identifier, distribution, testflight):
    label = f'{identifier}.testflight'
    if distribution != 'app-store' or not isinstance(testflight, dict) or not testflight:
        raise ConfigError(f'{label} applies only to app-store components and must be a mapping')
    allowed = {'group', 'description', 'feedback_email', 'marketing_url', 'privacy_policy_url',
               'review_notes', 'what_to_test', 'public_link', 'locale'}
    _closed(testflight, allowed, label)
    for key in ('group', 'description', 'feedback_email', 'review_notes', 'what_to_test', 'locale'):
        if key in testflight and (not isinstance(testflight[key], str) or not testflight[key].strip()):
            raise ConfigError(f'{label}.{key} must be a non-empty string')
    for key in ('marketing_url', 'privacy_policy_url'):
        if key in testflight and (not isinstance(testflight[key], str) or not re.fullmatch(r'https://[^\s]+', testflight[key])):
            raise ConfigError(f'{label}.{key} must be an https URL')
    if 'public_link' in testflight and type(testflight['public_link']) is not bool:
        raise ConfigError(f'{label}.public_link must be true or false')


def _build_settings(identifier, kind, settings):
    """Per-environment Xcode build settings: public facts such as API origins, never credentials."""
    label = f'{identifier}.build_settings'
    if kind not in XCODE:
        raise ConfigError(f'{label} applies only to Xcode app components')
    if not isinstance(settings, dict) or not settings or not set(settings) <= {'staging', 'production'}:
        raise ConfigError(f'{label} maps staging and production to build settings')
    for environment, values in settings.items():
        if not isinstance(values, dict) or not values:
            raise ConfigError(f'{label}.{environment} must map setting names to values')
        for name, value in values.items():
            if not re.fullmatch(r'[A-Z][A-Z0-9_]*', name) or not isinstance(value, str):
                raise ConfigError(f'{label}.{environment}.{name} must be an uppercase setting with a string value')
            if re.search(r'(?:SECRET|PASSWORD|TOKEN|PRIVATE_KEY|CREDENTIAL)', name):
                raise ConfigError(f'{label}.{environment}.{name} looks like a credential; credentials stay GitHub environment secrets')
            if ENGINE_SETTINGS.match(name):
                raise ConfigError(f'{label}.{environment}.{name} is set by the standard')


def _component(root, component):
    if not isinstance(component, dict) or component.get('kind') not in KINDS:
        raise ConfigError('Invalid component kind')
    _closed(component, COMPONENT, f'Component {component.get("id", "?")}')
    kind = component['kind']
    identifier = component.get('id')
    if not isinstance(identifier, str) or not re.fullmatch(r'[\w.-]+', identifier):
        raise ConfigError('Component identifiers must be unique')
    _relative_path(root, component.get('path'), 'Component path')
    if 'platform' in component and (kind not in PLATFORM_KINDS or component['platform'] not in {'linux', 'macos'}):
        raise ConfigError(f'{identifier}.platform applies only to {", ".join(sorted(PLATFORM_KINDS))} '
                          'and must be linux or macos')
    distribution = component.get('distribution')
    if distribution is None:
        if kind in REQUIRED_DISTRIBUTION:
            raise ConfigError(f'{identifier} requires distribution: one of {", ".join(sorted(DISTRIBUTIONS[kind]))}')
    elif distribution not in DISTRIBUTIONS[kind]:
        allowed = ', '.join(sorted(DISTRIBUTIONS[kind])) or 'none'
        raise ConfigError(f'{identifier} distribution must be one of: {allowed}')
    if kind in XCODE:
        if not isinstance(component.get('scheme'), str) or not component['scheme']:
            raise ConfigError(f'{kind} component requires scheme')
        if ('project' in component) == ('workspace' in component):
            raise ConfigError(f'{kind} component requires exactly one of project or workspace')
        for key in ('project', 'workspace'):
            if key in component:
                _relative_path(root, component[key], key)
    if 'ui_test_plan' in component and kind not in XCODE:
        raise ConfigError(f'{identifier}.ui_test_plan applies only to Xcode app components')
    if 'test_mode' in component and (kind not in XCODE or component['test_mode'] not in {'xcode', 'headless'}):
        raise ConfigError(f'{identifier}.test_mode applies only to Xcode app components and must be xcode or headless')
    if 'testflight' in component:
        _testflight(identifier, distribution, component['testflight'])
    for key in ('test_plan', 'ui_test_plan', 'bundle_id', 'store_scheme', 'app_store_id', 'app_name'):
        if key in component and (not isinstance(component[key], (str, int)) or not str(component[key])):
            raise ConfigError(f'{identifier}.{key} must be a value')
    for key in ('direct_provisioning_profiles', 'store_provisioning_profiles'):
        profiles = component.get(key, {})
        if not isinstance(profiles, dict) or any(not isinstance(bundle, str) or not isinstance(name, str) or not name for bundle, name in profiles.items()):
            raise ConfigError(f'{identifier}.{key} must map each bundle identifier to its profile name; '
                              'the engine passes direct profiles as STUDIO_PROFILE_<BUNDLE>')
    if 'app_store_id' in component and not re.fullmatch(r'\d+', str(component['app_store_id'])):
        raise ConfigError(f'{identifier}.app_store_id must be the numeric App Store Connect app identifier')
    if 'testflight_url' in component:
        value = component['testflight_url']
        if distribution != 'app-store' or not isinstance(value, str) or any(ch.isspace() for ch in value) \
                or not value.startswith('https://testflight.apple.com/join/'):
            raise ConfigError(
                f'{identifier}.testflight_url requires distribution: app-store and an https://testflight.apple.com/join/... URL'
            )
    if 'internal_testing_url' in component:
        value = component['internal_testing_url']
        if distribution != 'play' or not isinstance(value, str) or any(ch.isspace() for ch in value) \
                or not value.startswith(('https://play.google.com/apps/internaltest/', 'https://play.google.com/apps/testing/')):
            raise ConfigError(
                f'{identifier}.internal_testing_url requires distribution: play and an https://play.google.com/apps/internaltest/... or /testing/... URL'
            )
    if kind == 'gradle' and distribution == 'play':
        if not isinstance(component.get('application_id'), str) or not re.fullmatch(r'[a-zA-Z][\w]*(\.[a-zA-Z][\w]*)+', component['application_id']):
            raise ConfigError(f'{identifier} requires the Android application_id it publishes')
    if 'google_services' in component:
        target = component['google_services']
        parts = target.split('/') if isinstance(target, str) else []
        if kind != 'gradle' or not parts or parts[-1] != 'google-services.json' or target.startswith('/') or any(part in ('', '.', '..') for part in parts):
            raise ConfigError(f'{identifier}.google_services must be a google-services.json path inside the component')
        if not isinstance(component.get('application_id'), str) or not re.fullmatch(r'[a-zA-Z][\w]*(\.[a-zA-Z][\w]*)+', component['application_id']):
            raise ConfigError(f'{identifier}.google_services requires the application_id the Firebase config must cover')
    if 'release_variant' in component and (kind != 'gradle' or distribution != 'play' or not isinstance(component['release_variant'], str)
                                           or not re.fullmatch(r'[a-z][A-Za-z0-9]*Release', component['release_variant'])):
        raise ConfigError(f'{identifier}.release_variant must name the release variant a Play component ships, such as gmsRelease')
    if 'sideload_variant' in component and (kind != 'gradle' or distribution != 'play' or not isinstance(component['sideload_variant'], str)
                                            or not re.fullmatch(r'[a-z][A-Za-z0-9]*Release', component['sideload_variant'])):
        raise ConfigError(f'{identifier}.sideload_variant must name the release variant whose APK people install directly, such as plainRelease')
    if 'form_factor' in component and (kind != 'gradle' or distribution != 'play' or component['form_factor'] not in FORM_FACTORS):
        raise ConfigError(f'{identifier}.form_factor must be one of {", ".join(FORM_FACTORS)} on a Play component')
    if 'hold' in component and (type(component['hold']) is not bool or distribution is None):
        raise ConfigError(f'{identifier}.hold must be true or false on a component with a distribution')
    if 'screenshot_shards' in component:
        shards = component['screenshot_shards']
        if kind != 'gradle' or type(shards) is not int or not 2 <= shards <= 10:
            raise ConfigError(f'{identifier}.screenshot_shards must be 2 to 10 lanes on a gradle component')
    if 'emulator' in component:
        _emulator(identifier, kind, component['emulator'])
    if 'inputs' in component:
        inputs = component['inputs']
        if not isinstance(inputs, dict) or not inputs:
            raise ConfigError(f'{identifier}.inputs must map environment names to values')
        for name, value in inputs.items():
            if not re.fullmatch(r'[A-Z][A-Z0-9_]*', name) or RESERVED_INPUTS.fullmatch(name):
                raise ConfigError(f'{identifier}.inputs.{name} must be an upper-case name the runner does not own')
            if SECRET_INPUTS.fullmatch(name):
                raise ConfigError(f'{identifier}.inputs.{name} looks like a credential; keep credentials in GitHub environment secrets')
            if not isinstance(value, str) or not value:
                raise ConfigError(f'{identifier}.inputs.{name} must be a non-empty string')
    if kind == 'flatpak' or 'manifest' in component:
        manifest = component.get('manifest')
        if kind != 'flatpak' or not isinstance(manifest, str) or Path(manifest).suffix not in {'.json', '.yml', '.yaml'}:
            raise ConfigError(f'{identifier}.manifest must name the Flatpak manifest, and only a flatpak component has one')
        _relative_path((root / component['path']).resolve(), manifest, f'{identifier}.manifest')
    if 'health_url' in component and (not isinstance(component['health_url'], str) or not re.fullmatch(r'https://[^\s]+', component['health_url'])):
        raise ConfigError(f'{identifier}.health_url must be an https URL')
    if 'frameworks' in component:
        frameworks = component['frameworks']
        if kind not in toolchains.WEB or not isinstance(frameworks, list) or not frameworks \
                or any(not isinstance(item, str) for item in frameworks) or not set(frameworks) <= FRAMEWORKS \
                or len(set(frameworks)) != len(frameworks):
            raise ConfigError(f'{identifier}.frameworks must list web frameworks: {", ".join(sorted(FRAMEWORKS))}')
    if 'health_access' in component:
        if component['health_access'] not in HEALTH_ACCESS:
            raise ConfigError(f'{identifier}.health_access must be one of: {", ".join(sorted(HEALTH_ACCESS))}')
        if 'health_url' not in component:
            raise ConfigError(f'{identifier}.health_access requires the health_url it guards')
    if 'services' in component and (not isinstance(component['services'], list) or not set(component['services']) <= SERVICES):
        raise ConfigError(f'{identifier}.services must name standard services: {", ".join(sorted(SERVICES))}')
    if 'build_settings' in component:
        _build_settings(identifier, kind, component['build_settings'])
    build = component.get('build', {})
    if not isinstance(build, dict):
        raise ConfigError('Build must use native profile inputs')
    _closed(build, BUILD, f'{identifier}.build')
    arguments = build.get('arguments', {})
    if not isinstance(arguments, dict) or any(not isinstance(key, str) or not isinstance(value, (str, int)) for key, value in arguments.items()):
        raise ConfigError(f'{identifier}.build.arguments must map names to values')
    pinned = sorted(set(arguments) & set(IMAGE_PINS))
    if pinned:
        raise ConfigError(f'{identifier}.build.arguments cannot set {", ".join(pinned)}; the standard passes the pinned version')
    deploy = component.get('deploy', {})
    if not isinstance(deploy, dict):
        raise ConfigError('Deployment bindings must be a mapping')
    if build.get('profile') == 'vercel-prebuilt' or deploy.get('provider') in {'pages', 'vercel'}:
        raise ConfigError('Website hosting uses native Cloudflare Workers in its frontend repository')
    # A Worker that builds from build.output keeps the older migrations facts that providers.deploy_worker reads.
    legacy_worker = kind in WORKER_KINDS and 'output' in build
    if 'migrations' in component and not legacy_worker:
        _worker_migrations(root, identifier, component)
    if 'secret_names' in deploy:
        _worker_secret_names(identifier, component)


def _worker_migrations(root, identifier, component):
    """Database migrations the engine applies before it deploys the Worker that reads them.

    A D1 database is migrated by the Cloudflare CLI from SQL files. A Postgres database is migrated
    by the migrate.mjs the component's build writes into its migrations directory, which connects
    with the Worker's own secrets for that environment.
    """
    migrations = component['migrations']
    label = f'{identifier}.migrations'
    if component.get('distribution') != 'workers' or component['kind'] not in WORKER_KINDS:
        raise ConfigError(f'{label} applies only to a Worker with distribution: workers')
    if isinstance(migrations, dict) and migrations.get('type') == 'postgres':
        if set(migrations) != {'type', 'directory'}:
            raise ConfigError(f'{label} for Postgres declares type and directory')
        _relative_path((root / component['path']).resolve(), migrations['directory'], f'{label}.directory')
        named = component.get('deploy', {}).get('secret_names', {})
        if not all(named.get(environment) for environment in ('staging', 'production')):
            raise ConfigError(f'{label} for Postgres needs staging and production deploy.secret_names to reach the database')
        return
    if not isinstance(migrations, dict) or not {'type', 'binding', 'directory'} <= set(migrations) <= WORKER_MIGRATIONS:
        raise ConfigError(f'{label} declares type, binding, directory and optionally maintenance')
    if migrations['type'] != 'd1':
        raise ConfigError(f'{label}.type must be d1 or postgres')
    if not isinstance(migrations['binding'], str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', migrations['binding']):
        raise ConfigError(f'{label}.binding must name the D1 binding of the Worker')
    _relative_path((root / component['path']).resolve(), migrations['directory'], f'{label}.directory')
    maintenance = migrations.get('maintenance')
    if maintenance is not None and (not isinstance(maintenance, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]*', maintenance)):
        raise ConfigError(f'{label}.maintenance must name the upper-case Worker variable that turns maintenance on')


def _worker_secret_names(identifier, component):
    """GitHub environment secrets the engine uploads as Worker secrets with each deployment."""
    from .credentials import STANDARD_SECRETS
    label = f'{identifier}.deploy.secret_names'
    names = component['deploy']['secret_names']
    if component.get('distribution') != 'workers':
        raise ConfigError(f'{label} applies only to a Worker with distribution: workers')
    if not isinstance(names, dict) or not names or not set(names) <= {'staging', 'production'}:
        raise ConfigError(f'{label} maps staging and production to secret names')
    maintenance = (component.get('migrations') or {}).get('maintenance')
    for environment, listed in names.items():
        if not isinstance(listed, list) or not listed or len(set(listed)) != len(listed) \
                or any(not isinstance(name, str) or not re.fullmatch(r'[A-Z][A-Z0-9_]*', name) for name in listed):
            raise ConfigError(f'{label}.{environment} must list distinct upper-case secret names')
        reserved = sorted(set(listed) & {*STANDARD_SECRETS, maintenance})
        if reserved:
            raise ConfigError(f'{label}.{environment} cannot upload {", ".join(reserved)}; the pipeline owns it')


def _generated(value):
    """Repository-relative paths or globs of committed files that a tool or codegen writes."""
    if not isinstance(value, list) or any(
            not isinstance(entry, str) or not entry or entry.startswith(('/', '!')) or '..' in Path(entry).parts
            for entry in value):
        raise ConfigError('generated must list repository-relative paths or globs')


def load_config(path='studio.yaml'):
    path = Path(path).resolve()
    try:
        data = yaml.load(path.read_text(), Loader=_DeclarationLoader)
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(f'Cannot read declaration: {error}') from error
    if not isinstance(data, dict) or data.get('schema') != 1:
        raise ConfigError('Declaration requires schema 1')
    _reject_policy(data)
    _closed(data, TOP_LEVEL, 'studio.yaml')
    try:
        commits.validate_registry(data)
    except ValueError as error:
        raise ConfigError(str(error)) from None
    for key in ('product', 'repository', 'owner_repository', 'components', 'release'):
        if key not in data:
            raise ConfigError(f'Missing {key}')
    if not isinstance(data['product'], str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*', data['product']):
        raise ConfigError('Invalid product identifier')
    for key in ('repository', 'owner_repository'):
        if not isinstance(data[key], str) or not re.fullmatch(r'[\w.-]+/[\w.-]+', data[key]):
            raise ConfigError(f'{key} must be owner/repository')
    if not isinstance(data['release'], dict):
        raise ConfigError('release must be a mapping')
    _closed(data['release'], RELEASE, 'release')
    if not isinstance(data['components'], list) or not data['components']:
        raise ConfigError('At least one component is required')
    ids = set()
    for component in data['components']:
        _component(path.parent, component)
        if component['id'] in ids:
            raise ConfigError('Component identifiers must be unique')
        ids.add(component['id'])
    listings = {}
    for component in data['components']:
        if component.get('distribution') == 'play':
            key = (component['application_id'], component.get('form_factor', 'phone'))
            if key in listings:
                raise ConfigError(f'{component["id"]} and {listings[key]} ship {key[0]} on one Play form_factor; give each its own')
            listings[key] = component['id']
    if 'development' in data:
        development = data['development']
        if not isinstance(development, dict) or set(development) != {'component'}:
            raise ConfigError('development must be a mapping containing only component')
        selected = development['component']
        if not isinstance(selected, str):
            raise ConfigError('development.component must be a component identifier string')
        if selected not in ids:
            raise ConfigError('development.component must name a declared component')
    if 'generated' in data:
        _generated(data['generated'])
    if any(component['kind'] == 'homebrew-tap' for component in data['components']) and \
            not data['repository'].split('/', 1)[1].startswith('homebrew-'):
        raise ConfigError('A homebrew-tap component lives in a repository named homebrew-<tap>, so Homebrew can tap it')
    release = data['release']
    if 'next_version' in release and release['next_version'] is not None:
        try:
            versioning.validate_semver(release['next_version'], allow_prerelease=False, label='release.next_version')
        except ValueError as error:
            raise ConfigError(str(error)) from None
    for key in ('required_checks', 'required_evidence'):
        _names(release.get(key, []), f'release.{key}')
    unknown = sorted(set(release.get('required_checks', [])) - ids)
    if unknown:
        raise ConfigError(f'release.required_checks must name declared components: {", ".join(unknown)}')
    return Config(path.parent, data)
