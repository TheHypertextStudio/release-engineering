"""Google Play: build a signed bundle, ship it to internal testing, promote it to production."""
from contextlib import contextmanager
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.request import Request
import zipfile

from . import versioning
from .config import FORM_FACTORS
from .google import access_token
from .network import urlopen

API = 'https://androidpublisher.googleapis.com'
PROMOTE_TRACKS = ('alpha', 'beta', 'production')
STATUSES = ('completed', 'inProgress', 'halted')
# The largest versionCode Google Play accepts.
MAX_VERSION_CODE = 2_100_000_000
SIGNING_ENV_VARS = (
    'ANDROID_UPLOAD_KEYSTORE_PASSWORD',
    'ANDROID_UPLOAD_KEY_ALIAS',
    'ANDROID_UPLOAD_KEY_PASSWORD',
)

ANDROID_NS = 'http://schemas.android.com/apk/res/android'

# Gradle's POSIX wrapper drops dotted ORG_GRADLE_PROJECT_* variables, and AGP 9
# restricts android.injected.* overrides, so configure signing and versioning via DSL hooks.
SIGNING_INIT_SCRIPT = """gradle.lifecycle.beforeProject { proj ->
    proj.plugins.withId('com.android.application') {
        def codeText = proj.providers.gradleProperty('android.injected.version.code')
            .orElse(proj.providers.environmentVariable('STUDIO_PLAY_VERSION_CODE')).orNull
        def nameText = proj.providers.gradleProperty('android.injected.version.name')
            .orElse(proj.providers.environmentVariable('STUDIO_PLAY_VERSION_NAME')).orNull
        def parsedCode = codeText ? Integer.parseInt(codeText.trim()) : null
        def rawTargetVariant = proj.providers.environmentVariable('STUDIO_PLAY_VARIANT').orNull ?: 'release'
        def targetVariant = rawTargetVariant.toLowerCase(java.util.Locale.ROOT)
        def storeFilePath = proj.providers.environmentVariable('ANDROID_UPLOAD_KEYSTORE_PATH').orNull
        def storePass = proj.providers.environmentVariable('ANDROID_UPLOAD_KEYSTORE_PASSWORD').orNull
        def aliasName = proj.providers.environmentVariable('ANDROID_UPLOAD_KEY_ALIAS').orNull
        def keyPass = proj.providers.environmentVariable('ANDROID_UPLOAD_KEY_PASSWORD').orNull
        def hasSigning = storeFilePath && storePass && aliasName && keyPass

        def configureExtension = { extension ->
            if (parsedCode != null) {
                extension.defaultConfig.versionCode = parsedCode
            }
            if (nameText) {
                extension.defaultConfig.versionName = nameText
            }
            if (hasSigning) {
                def studioSigning = extension.signingConfigs.maybeCreate('studioRelease')
                studioSigning.storeFile = proj.file(storeFilePath)
                studioSigning.storePassword = storePass
                studioSigning.keyAlias = aliasName
                studioSigning.keyPassword = keyPass
            }
            extension.buildTypes.configureEach { buildType ->
                def name = buildType.name.toLowerCase(java.util.Locale.ROOT)
                def capName = buildType.name.substring(0, 1).toUpperCase(java.util.Locale.ROOT) + buildType.name.substring(1)
                if (name != 'debug' && (targetVariant == name || rawTargetVariant.endsWith(capName))) {
                    if (buildType.ndk.debugSymbolLevel == null) {
                        buildType.ndk.debugSymbolLevel = 'FULL'
                    }
                    if (hasSigning) {
                        buildType.signingConfig = extension.signingConfigs.getByName('studioRelease')
                    }
                }
            }
        }
        def components = proj.extensions.findByName('androidComponents')
        if (components != null) {
            components.finalizeDsl { extension ->
                configureExtension(extension)
            }
            if (parsedCode != null || nameText) {
                components.onVariants(components.selector().all()) { variant ->
                    def variantName = variant.name.toLowerCase(java.util.Locale.ROOT)
                    def buildType = variant.buildType
                    def capBuildType = buildType ? (buildType.substring(0, 1).toUpperCase(java.util.Locale.ROOT) + buildType.substring(1)) : ''
                    def matchesTarget = variantName == targetVariant ||
                        (buildType != null && buildType.toLowerCase(java.util.Locale.ROOT) != 'debug' &&
                         (targetVariant == buildType.toLowerCase(java.util.Locale.ROOT) || rawTargetVariant.endsWith(capBuildType)))
                    if (matchesTarget) {
                        variant.outputs.each { output ->
                            if (parsedCode != null) {
                                output.versionCode.set(parsedCode)
                            }
                            if (nameText) {
                                output.versionName.set(nameText)
                            }
                        }
                    }
                }
            }
        } else {
            proj.afterEvaluate {
                def android = proj.extensions.findByName('android')
                if (android != null) {
                    configureExtension(android)
                }
            }
        }
    }
}
"""


def published_version_codes(component, *, client):
    """Every version code Play holds for the application: uploaded bundles, uploaded APKs and track releases.

    Reads in an ephemeral edit that is deleted afterwards, so nothing on Play changes."""
    base = f'/androidpublisher/v3/applications/{component["application_id"]}'
    edit = client.request('POST', f'{base}/edits', {})['id']
    try:
        bundles = client.request('GET', f'{base}/edits/{edit}/bundles').get('bundles', [])
        apks = client.request('GET', f'{base}/edits/{edit}/apks').get('apks', [])
        tracks = client.request('GET', f'{base}/edits/{edit}/tracks').get('tracks', [])
    finally:
        client.request('DELETE', f'{base}/edits/{edit}')
    codes = {int(item['versionCode']) for item in [*bundles, *apks] if 'versionCode' in item}
    codes |= {int(code) for item in tracks for release in item.get('releases', []) for code in release.get('versionCodes', [])}
    return codes


def candidate_version_codes(components, *, build_number=1, client=None):
    """Give each Play component of a candidate the next version code Play will accept.

    Play rejects a version code at or below one it already holds, so each application starts one above the
    highest code Play has for it, and the components that share it (phone, then Wear OS, TV and Automotive)
    take consecutive codes from there. Candidate runs of one repository queue one at a time and upload in the
    same job, so no other run can claim the code in between. A held component never reaches Play, so it
    proves its build with code 1 and never asks Play.

    People install a sideload_variant without Play, held or not, and Android refuses an older version only
    when its code is lower. Such a component therefore never gets a code below build_number, the candidate's
    own number, which rises with every candidate of the product."""
    plays = [item for item in components if item.get('distribution') == 'play']
    codes = {item['id']: build_number if sideload_variant(item) else 1 for item in plays if item.get('hold')}
    shipping = sorted((item for item in plays if not item.get('hold')),
                      key=lambda item: FORM_FACTORS.index(item.get('form_factor', 'phone')))
    if not shipping:
        return codes
    client = client or Client()
    highest = {}
    for component in shipping:
        application = component['application_id']
        if application not in highest:
            highest[application] = max(published_version_codes(component, client=client), default=0)
        highest[application] = max(highest[application] + 1, build_number if sideload_variant(component) else 1)
        if highest[application] > MAX_VERSION_CODE:
            raise ValueError(f'Play version codes for {application} are exhausted')
        codes[component['id']] = highest[application]
    return codes


def track(name, component):
    """Play names form-factor tracks with the form factor as a prefix, such as wear:internal."""
    form_factor = component.get('form_factor', 'phone')
    return name if form_factor == 'phone' else f'{form_factor}:{name}'


def bundle_directory(component):
    """A flavored app names the variant Play ships, such as gmsRelease; AGP writes its bundle under that name."""
    return component.get('release_variant', 'release')


@contextmanager
def signing_init_script():
    """Write a mode-0600 Gradle init script that reads Play signing and version fields from env/properties."""
    fd, raw_path = tempfile.mkstemp(prefix='studio-play-signing-', suffix='.init.gradle')
    path = Path(raw_path)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(SIGNING_INIT_SCRIPT)
        os.chmod(path, 0o600)
        yield path
    finally:
        path.unlink(missing_ok=True)


def sideload_variant(component):
    """The release variant whose APK people install without Play, such as plainRelease, or None."""
    return component.get('sideload_variant')


def bundle_command(version, build_number, keystore, wrapper='./gradlew', variant='release', *, init_script=None, apk_variant=None):
    """Build a Play bundle with injected version metadata and an init script for DSL signing/versioning.
    Without a keystore AGP leaves the bundle unsigned, which only a held component may record.
    An apk_variant also assembles that variant's APK in the same Gradle run, signed and versioned the same way."""
    resolved_version = versioning.validate_semver(version, allow_prerelease=False, label='Play release version')
    if keystore and init_script is None:
        raise ValueError('Signed Play bundles require an init_script')
    extra = ['--init-script', str(init_script)] if init_script is not None else []
    assemble = [f'assemble{apk_variant[:1].upper()}{apk_variant[1:]}'] if apk_variant else []
    return [wrapper, f'bundle{variant[:1].upper()}{variant[1:]}', *assemble, '--max-workers=2', '--no-daemon',
            f'-Pandroid.injected.version.code={build_number}', f'-Pandroid.injected.version.name={resolved_version}', *extra]


def bundle_env(environ, signed=True, *, keystore=None, variant='release', version=None, build_number=None):
    """Expose POSIX-safe Play variables so the POSIX gradle wrapper preserves every secret and version input."""
    env = {**environ, 'STUDIO_PLAY_VARIANT': variant}
    if version is not None:
        env['STUDIO_PLAY_VERSION_NAME'] = str(version)
    if build_number is not None:
        env['STUDIO_PLAY_VERSION_CODE'] = str(build_number)
    if not signed:
        return dict(environ) if version is None and build_number is None and variant == 'release' else env
    missing = [name for name in SIGNING_ENV_VARS if not environ.get(name)]
    if keystore is None and not environ.get('ANDROID_UPLOAD_KEYSTORE_PATH'):
        missing = ['ANDROID_UPLOAD_KEYSTORE_PATH', *missing]
    if missing:
        raise ValueError(f'Play signing requires {", ".join(missing)}')
    if keystore is not None:
        env['ANDROID_UPLOAD_KEYSTORE_PATH'] = str(keystore)
    return env


APK_SIGNING_BLOCK_MAGIC = b'APK Sig Block 42'


def find_apk(root, variant):
    """Return the one APK AGP wrote for a variant: plainRelease becomes *-plain-release.apk, or -unsigned.apk."""
    stem = re.sub(r'([A-Z])', lambda match: '-' + match.group(1).lower(), variant)
    apks = sorted(path for pattern in (f'*-{stem}.apk', f'*-{stem}-unsigned.apk')
                  for path in Path(root).glob(f'**/build/outputs/apk/**/{pattern}'))
    if len(apks) != 1:
        raise ValueError(f'Expected exactly one {variant} APK, found {len(apks)}')
    return apks[0]


def verify_signed_apk(apk_path, *, verify_tool=True, env=None):
    """Reject an APK without an APK Signature Scheme block, and run apksigner when the SDK provides it."""
    path = Path(apk_path)
    if not zipfile.is_zipfile(path):
        raise ValueError(f'Release APK is not a valid archive: {path}')
    if path.name.endswith('-unsigned.apk') or APK_SIGNING_BLOCK_MAGIC not in path.read_bytes():
        raise ValueError(f'Release APK is unsigned (no APK signing block): {path}')
    tool = shutil.which('apksigner', path=(env or os.environ).get('PATH')) if verify_tool else None
    if tool:
        result = subprocess.run([tool, 'verify', str(path)], capture_output=True, text=True, env=env, check=False)
        if result.returncode != 0:
            raise ValueError(f'apksigner rejected the release APK: {path}')


def protobuf_fields(buf):
    """Yield (field number, value) for each field of an encoded protocol buffer message."""
    index, length = 0, len(buf)
    while index < length:
        tag = shift = 0
        while True:
            byte = buf[index]
            index += 1
            tag |= (byte & 0x7F) << shift
            if not (byte & 0x80):
                break
            shift += 7
        field_number, wire_type = tag >> 3, tag & 7
        if wire_type == 0:
            value = shift = 0
            while True:
                byte = buf[index]
                index += 1
                value |= (byte & 0x7F) << shift
                if not (byte & 0x80):
                    break
                shift += 7
            yield field_number, value
        elif wire_type == 1:
            yield field_number, buf[index:index + 8]
            index += 8
        elif wire_type == 2:
            size = shift = 0
            while True:
                byte = buf[index]
                index += 1
                size |= (byte & 0x7F) << shift
                if not (byte & 0x80):
                    break
                shift += 7
            yield field_number, buf[index:index + size]
            index += size
        elif wire_type == 5:
            yield field_number, buf[index:index + 4]
            index += 4
        else:
            break


def read_bundle_manifest_versions(bundle_path):
    """Extract AndroidManifest <manifest> versionCode and versionName from a proto AAB archive."""
    path = Path(bundle_path)
    try:
        with zipfile.ZipFile(path) as archive:
            raw = archive.read('base/manifest/AndroidManifest.xml')
    except (OSError, zipfile.BadZipFile, KeyError) as error:
        raise ValueError(f'Release bundle lacks base/manifest/AndroidManifest.xml: {path}') from error
    root = next((val for fn, val in protobuf_fields(raw) if fn == 1 and isinstance(val, bytes)), None)
    if root is None:
        raise ValueError(f'Invalid compiled manifest in bundle: {path}')
    versions = {}
    for fn, val in protobuf_fields(root):
        if fn == 4 and isinstance(val, bytes):
            attrs = {k: v.decode('utf-8', 'replace') for k, v in protobuf_fields(val) if isinstance(v, bytes)}
            if attrs.get(1) == ANDROID_NS and attrs.get(2) in {'versionCode', 'versionName'}:
                versions[attrs[2]] = attrs.get(3, '')
    return {
        'version_code': int(versions['versionCode']) if 'versionCode' in versions and versions['versionCode'].isdigit() else None,
        'version_name': versions.get('versionName'),
    }


def verify_bundle_versions(bundle_path, *, expected_version_code=None, expected_version_name=None):
    """Verify the built AAB manifest carries the intended versionCode and versionName."""
    if expected_version_code is None and expected_version_name is None:
        return
    actual = read_bundle_manifest_versions(bundle_path)
    if expected_version_code is not None and actual['version_code'] != int(expected_version_code):
        raise ValueError(
            f'Release bundle versionCode is {actual["version_code"]}, expected {expected_version_code}: {bundle_path}'
        )
    if expected_version_name is not None and actual['version_name'] != str(expected_version_name):
        raise ValueError(
            f'Release bundle versionName is {actual["version_name"]!r}, expected {expected_version_name!r}: {bundle_path}'
        )


def inspect_bundle_metadata(bundle_path):
    """Report R8 mapping and native debug symbol metadata embedded in an AAB archive."""
    path = Path(bundle_path)
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError(f'Release bundle is not a valid archive: {path}') from error
    native_libs = sorted(
        name for name in names if name.startswith('base/lib/') and name.endswith('.so')
    )
    return {
        'proguard_map': 'BUNDLE-METADATA/com.android.tools.build.obfuscation/proguard.map' in names,
        'native_libs': native_libs,
        'native_debug_symbols': any(
            name.startswith('BUNDLE-METADATA/com.android.tools.build.debugsymbols/') for name in names
        ),
    }


def verify_signed_bundle(bundle_path, *, verify_tool=True, env=None, expected_version_code=None, expected_version_name=None):
    """Reject release bundles that lack JAR signature entries, fail jarsigner, or carry wrong versions."""
    path = Path(bundle_path)
    try:
        with zipfile.ZipFile(path) as archive:
            names = {name.upper() for name in archive.namelist()}
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError(f'Release bundle is not a valid archive: {path}') from error
    has_sf = any(name.startswith('META-INF/') and name.endswith('.SF') for name in names)
    has_block = any(name.startswith('META-INF/') and name.endswith(('.RSA', '.DSA', '.EC')) for name in names)
    if not (has_sf and has_block):
        raise ValueError(f'Release bundle is unsigned (missing META-INF signature files): {path}')
    if verify_tool:
        search_path = (env or os.environ).get('PATH')
        jarsigner = shutil.which('jarsigner', path=search_path) or shutil.which('jarsigner')
        if jarsigner:
            result = subprocess.run([jarsigner, '-verify', str(path)], capture_output=True, text=True, env=env)
            if result.returncode != 0 or 'jar verified' not in result.stdout.lower():
                detail = (result.stderr or result.stdout).strip() or f'exit {result.returncode}'
                raise ValueError(f'jarsigner verification failed for {path}: {detail}')
    verify_bundle_versions(path, expected_version_code=expected_version_code, expected_version_name=expected_version_name)


def default_local_keystore(product):
    """Return the standard local upload keystore location created by bootstrap-play-product.sh."""
    state_home = os.environ.get('XDG_STATE_HOME')
    base = Path(state_home) if state_home else Path.home() / '.local' / 'state'
    return base / 'hypertext-studio' / 'signing' / product / 'upload.jks'


def _select_play_component(config, component_id=None):
    candidates = [item for item in config.components if item.get('distribution') == 'play']
    if component_id is not None:
        match = next((item for item in candidates if item['id'] == component_id), None)
        if match is None:
            raise ValueError(f'Play component not found: {component_id}')
        return match
    if len(candidates) != 1:
        raise ValueError('Specify --component when zero or multiple Play components are declared')
    return candidates[0]


def build_local_bundle(config, *, component_id=None, version=None, output=None, keystore=None, alias=None, client=None):
    """Build and verify a locally signed release bundle using the studio keystore and product inputs.
    The bundle takes the next version code Play will accept, the same rule candidates follow."""
    from . import lifecycle, toolchains, versioning

    component = _select_play_component(config, component_id)
    ks_raw = keystore or os.environ.get('ANDROID_UPLOAD_KEYSTORE_PATH') or default_local_keystore(config.product)
    ks_path = Path(ks_raw).expanduser().resolve()
    if not ks_path.is_file():
        raise ValueError(f'Play upload keystore not found: {ks_path}')

    store_pass = os.environ.get('ANDROID_UPLOAD_KEYSTORE_PASSWORD')
    if not store_pass:
        password_file = ks_path.with_name('upload-keystore.password')
        if not password_file.is_file():
            raise ValueError(f'Set ANDROID_UPLOAD_KEYSTORE_PASSWORD or provide {password_file}')
        store_pass = password_file.read_text(encoding='utf-8').strip()
        if not store_pass:
            raise ValueError(f'Upload keystore password file is empty: {password_file}')

    key_alias = alias or os.environ.get('ANDROID_UPLOAD_KEY_ALIAS') or 'upload'
    key_pass = os.environ.get('ANDROID_UPLOAD_KEY_PASSWORD') or store_pass
    resolved_version = versioning.validate_semver(
        version if version is not None else versioning.version_from_git(config.root),
        allow_prerelease=False,
        label='Play release version',
    )
    code = candidate_version_codes([component], client=client)[component['id']]
    cwd = config.root / component['path']
    wrapper = lifecycle.gradle_wrapper(config.root, cwd)
    variant = bundle_directory(component)

    with lifecycle.inputs(component), signing_init_script() as init_script:
        env = bundle_env(
            {
                **toolchains.environment(),
                'ANDROID_UPLOAD_KEYSTORE_PASSWORD': store_pass,
                'ANDROID_UPLOAD_KEY_ALIAS': key_alias,
                'ANDROID_UPLOAD_KEY_PASSWORD': key_pass,
            },
            signed=True,
            keystore=ks_path,
            variant=variant,
            version=resolved_version,
            build_number=code,
        )
        subprocess.run(
            bundle_command(resolved_version, code, ks_path, wrapper, variant, init_script=init_script),
            cwd=cwd,
            check=True,
            env=env,
        )

    bundles = sorted(cwd.glob(f'**/build/outputs/bundle/{variant}/*.aab'))
    if len(bundles) != 1:
        raise ValueError('A Play build must produce exactly one release bundle')
    built = bundles[0]
    verify_signed_bundle(built, env=env, expected_version_code=code, expected_version_name=resolved_version)
    metadata = inspect_bundle_metadata(built)
    result_path = built
    if output is not None:
        result_path = Path(output).expanduser().resolve()
        result_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(built, result_path)
    return {
        'component': component['id'],
        'path': str(result_path),
        'version': resolved_version,
        'version_code': code,
        'variant': variant,
        'signed': True,
        'keystore': str(ks_path),
        'proguard_map': metadata['proguard_map'],
        'native_libs': metadata['native_libs'],
        'native_debug_symbols': metadata['native_debug_symbols'],
    }


class Client:
    def __init__(self, token=None):
        self.token = token or access_token('androidpublisher')

    def request(self, method, path, data=None, upload=None):
        url = API + ('/upload' if upload else '') + path + ('?uploadType=media' if upload else '')
        body = upload if upload is not None else (json.dumps(data).encode() if data is not None else None)
        headers = {'Authorization': f'Bearer {self.token}',
                   'Content-Type': 'application/octet-stream' if upload else 'application/json'}
        try:
            with urlopen(Request(url, data=body, method=method, headers=headers), timeout=600) as response:
                content = response.read()
        except HTTPError as error:
            raise PlayError(method, path, error.code, _google_reason(error.read())) from None
        return json.loads(content) if content else {}

    def download(self, path):
        """Return the bytes of a file Play serves, such as an APK it generated."""
        request = Request(f'{API}{path}?alt=media', headers={'Authorization': f'Bearer {self.token}'})
        try:
            with urlopen(request, timeout=600) as response:
                return response.read()
        except HTTPError as error:
            raise PlayError('GET', path, error.code, _google_reason(error.read())) from None


class PlayError(RuntimeError):
    """A refused Play Developer API call, carrying Google's own reason so a log says what to fix."""

    def __init__(self, method, path, status, reason):
        self.status = status
        self.reason = reason
        super().__init__(f'Play API {method} {path} returned HTTP {status}: {reason}')


def _google_reason(body):
    """Return the message and reason codes from a Google API error body; never the request."""
    try:
        error = json.loads(body).get('error', {})
    except (ValueError, AttributeError):
        return 'no error details in the response'
    reasons = sorted({item.get('reason') for item in error.get('errors', []) if item.get('reason')})
    message = str(error.get('message') or error.get('status') or 'no message')[:500]
    return message + (f' ({", ".join(reasons)})' if reasons else '')


def _edit(component, client, change):
    base = f'/androidpublisher/v3/applications/{component["application_id"]}'
    edit = client.request('POST', f'{base}/edits', {})['id']
    result = change(f'{base}/edits/{edit}')
    client.request('POST', f'{base}/edits/{edit}:commit')
    return result


def _release(edit, client, name, code, *, status='completed', user_fraction=None, release_name=None, release_notes=None):
    if status not in STATUSES:
        raise ValueError(f'Unsupported Play release status: {status}')
    release = {'versionCodes': [str(code)], 'status': status}
    if user_fraction is not None:
        fraction = float(user_fraction)
        if not 0 < fraction <= 1:
            raise ValueError('Play user fraction must be between 0 and 1')
        if status in {'inProgress', 'halted'} and fraction < 1:
            release['userFraction'] = fraction
        elif status == 'inProgress':
            raise ValueError('In-progress Play rollout requires user_fraction below 1')
    elif status == 'inProgress':
        raise ValueError('In-progress Play rollout requires user_fraction below 1')
    if release_name:
        release['name'] = str(release_name)
    if release_notes:
        release['releaseNotes'] = [{'language': 'en-US', 'text': str(release_notes)[:500]}]
    client.request('PUT', f'{edit}/tracks/{name}', {'track': name, 'releases': [release]})
    result = {'state': 'pending' if status == 'inProgress' else 'completed', 'track': name, 'version_code': int(code), 'status': status}
    if 'userFraction' in release:
        result['user_fraction'] = release['userFraction']
    return result


def upload_internal_app_sharing(component, bundle, *, client=None):
    """Upload a bundle to Google Play Internal App Sharing and return its direct downloadUrl."""
    client = client or Client()
    path = f'/androidpublisher/v3/applications/internalappsharing/{component["application_id"]}/artifacts/bundle'
    response = client.request('POST', path, upload=Path(bundle).read_bytes())
    url = response.get('downloadUrl') if isinstance(response, dict) else None
    return url if isinstance(url, str) and url.startswith('https://') else None


def upload(component, bundle, code, *, client=None):
    """Hand Play the candidate bundle without giving it to anyone, so it can be checked first."""
    client = client or Client()

    def change(edit):
        uploaded = client.request('POST', f'{edit}/bundles', upload=bundle.read_bytes())
        if int(uploaded.get('versionCode', -1)) != int(code):
            raise ValueError('Play recorded a different version code than the candidate bundle carries')
    _edit(component, client, change)


def release_internal(component, code, *, client=None):
    """Give an uploaded version code to internal testers."""
    client = client or Client()
    return _edit(component, client, lambda edit: _release(edit, client, track('internal', component), code))


def tracks(component, *, client=None):
    """Read current Play track state in an ephemeral edit without mutating tracks."""
    client = client or Client()
    base = f'/androidpublisher/v3/applications/{component["application_id"]}'
    edit = client.request('POST', f'{base}/edits', {})['id']
    try:
        response = client.request('GET', f'{base}/edits/{edit}/tracks')
    finally:
        client.request('DELETE', f'{base}/edits/{edit}')
    summary = []
    for item in response.get('tracks', []):
        releases = []
        for entry in item.get('releases', []):
            record = {
                'name': entry.get('name'),
                'status': entry.get('status'),
                'version_codes': [int(code) for code in entry.get('versionCodes', [])],
            }
            if 'userFraction' in entry:
                record['user_fraction'] = entry['userFraction']
            releases.append(record)
        summary.append({'track': item.get('track'), 'releases': releases})
    return {'application_id': component['application_id'], 'tracks': summary}


def promote(component, code, *, target_track='production', user_fraction=None, status='completed',
            release_notes=None, release_name=None, client=None):
    """Assign the already uploaded, reviewed version code to alpha, beta, or production. Nothing is rebuilt or uploaded."""
    if target_track not in PROMOTE_TRACKS:
        raise ValueError(f'Play promotion target must be one of {", ".join(PROMOTE_TRACKS)}')
    client = client or Client()
    return _edit(component, client, lambda edit: _release(
        edit, client, track(target_track, component), code,
        status=status, user_fraction=user_fraction, release_name=release_name, release_notes=release_notes,
    ))
