"""Google Play: build a signed bundle, ship it to internal testing, promote it to production."""
import json
import subprocess
from urllib.request import Request

from .config import FORM_FACTORS
from .network import urlopen

API = 'https://androidpublisher.googleapis.com'


def version_code(build_number, component):
    """Bundles of one application id need distinct version codes. Each form factor takes its own hundred
    above the candidate attempt, which stays below 100."""
    return int(build_number) + 100 * FORM_FACTORS.index(component.get('form_factor', 'phone'))


def track(name, component):
    """Play names form-factor tracks with the form factor as a prefix, such as wear:internal."""
    form_factor = component.get('form_factor', 'phone')
    return name if form_factor == 'phone' else f'{form_factor}:{name}'


def bundle_directory(component):
    """A flavored app names the variant Play ships, such as gmsRelease; AGP writes its bundle under that name."""
    return component.get('release_variant', 'release')


def bundle_command(version, build_number, keystore, wrapper='./gradlew', variant='release'):
    """AGP reads injected signing and version properties, so no product build script holds release policy.
    Without a keystore AGP leaves the bundle unsigned, which only a held component may record."""
    signing = [f'-Pandroid.injected.signing.store.file={keystore}'] if keystore else []
    return [wrapper, f'bundle{variant[:1].upper()}{variant[1:]}', '--max-workers=2', '--no-daemon',
            f'-Pandroid.injected.version.code={build_number}', f'-Pandroid.injected.version.name={version}', *signing]


def bundle_env(environ, signed=True):
    """Gradle maps ORG_GRADLE_PROJECT_ variables to properties, which keeps secrets off the command line."""
    if not signed:
        return dict(environ)
    names = {'ANDROID_UPLOAD_KEYSTORE_PASSWORD': 'android.injected.signing.store.password',
             'ANDROID_UPLOAD_KEY_ALIAS': 'android.injected.signing.key.alias',
             'ANDROID_UPLOAD_KEY_PASSWORD': 'android.injected.signing.key.password'}
    missing = [name for name in names if not environ.get(name)]
    if missing:
        raise ValueError(f'Play signing requires {", ".join(missing)}')
    return {**environ, **{f'ORG_GRADLE_PROJECT_{prop}': environ[name] for name, prop in names.items()}}


class Client:
    def __init__(self, token=None):
        self.token = token or subprocess.run(
            ['gcloud', 'auth', 'print-access-token', '--scopes=https://www.googleapis.com/auth/androidpublisher'],
            capture_output=True, text=True, check=True).stdout.strip()

    def request(self, method, path, data=None, upload=None):
        url = API + ('/upload' if upload else '') + path + ('?uploadType=media' if upload else '')
        body = upload if upload is not None else (json.dumps(data).encode() if data is not None else None)
        headers = {'Authorization': f'Bearer {self.token}',
                   'Content-Type': 'application/octet-stream' if upload else 'application/json'}
        with urlopen(Request(url, data=body, method=method, headers=headers), timeout=600) as response:
            content = response.read()
        return json.loads(content) if content else {}


def _edit(component, client, change):
    base = f'/androidpublisher/v3/applications/{component["application_id"]}'
    edit = client.request('POST', f'{base}/edits', {})['id']
    result = change(f'{base}/edits/{edit}')
    client.request('POST', f'{base}/edits/{edit}:commit')
    return result


def _release(edit, client, name, code):
    client.request('PUT', f'{edit}/tracks/{name}', {'track': name, 'releases': [{'versionCodes': [str(code)], 'status': 'completed'}]})
    return {'state': 'completed', 'track': name, 'version_code': int(code)}


def upload(component, bundle, code, *, client=None):
    client = client or Client()

    def change(edit):
        uploaded = client.request('POST', f'{edit}/bundles', upload=bundle.read_bytes())
        if int(uploaded.get('versionCode', -1)) != int(code):
            raise ValueError('Play recorded a different version code than the candidate bundle carries')
        return _release(edit, client, track('internal', component), code)
    return _edit(component, client, change)


def promote(component, code, *, client=None):
    """Assign the already uploaded, reviewed version code to production. Nothing is rebuilt or uploaded."""
    client = client or Client()
    return _edit(component, client, lambda edit: _release(edit, client, track('production', component), code))
