"""Google Play: build a signed bundle, ship it to internal testing, promote it to production."""
import json
import subprocess
from urllib.request import Request

from .network import urlopen

API = 'https://androidpublisher.googleapis.com'


def bundle_command(version, build_number, keystore):
    """AGP reads injected signing and version properties, so no product build script holds release policy."""
    return ['./gradlew', 'bundleRelease', '--max-workers=2', '--no-daemon',
            f'-Pandroid.injected.version.code={build_number}', f'-Pandroid.injected.version.name={version}',
            f'-Pandroid.injected.signing.store.file={keystore}']


def bundle_env(environ):
    """Gradle maps ORG_GRADLE_PROJECT_ variables to properties, which keeps secrets off the command line."""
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


def upload(component, bundle, build_number, *, client=None):
    client = client or Client()

    def change(edit):
        uploaded = client.request('POST', f'{edit}/bundles', upload=bundle.read_bytes())
        if int(uploaded.get('versionCode', -1)) != int(build_number):
            raise ValueError('Play recorded a different version code than the candidate build number')
        client.request('PUT', f'{edit}/tracks/internal', {'track': 'internal', 'releases': [{'versionCodes': [str(build_number)], 'status': 'completed'}]})
        return {'state': 'completed', 'track': 'internal', 'version_code': int(build_number)}
    return _edit(component, client, change)


def promote(component, build_number, *, client=None):
    """Assign the already uploaded, reviewed version code to production. Nothing is rebuilt or uploaded."""
    client = client or Client()

    def change(edit):
        client.request('PUT', f'{edit}/tracks/production', {'track': 'production', 'releases': [{'versionCodes': [str(build_number)], 'status': 'completed'}]})
        return {'state': 'completed', 'track': 'production', 'version_code': int(build_number)}
    return _edit(component, client, change)
