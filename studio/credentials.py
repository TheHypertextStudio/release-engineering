"""Bind product-scoped secret resources to ephemeral CI credentials."""
import base64
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile

from .config import load_config
from .providers import execute


# The only secret names the pipeline reads. Each is a GitHub repository or
# environment secret with the same name, or a release.credential_bindings entry.
STANDARD_SECRETS = (
    'APPLE_CERTIFICATE', 'APPLE_CERTIFICATE_PASSWORD', 'APPLE_PROVISIONING_PROFILES',
    'APPLE_API_PRIVATE_KEY', 'APPLE_API_KEY_ID', 'APPLE_API_ISSUER', 'SPARKLE_PRIVATE_KEY',
    'ANDROID_UPLOAD_KEYSTORE_BASE64', 'ANDROID_UPLOAD_KEYSTORE_PASSWORD', 'ANDROID_UPLOAD_KEY_ALIAS',
    'ANDROID_UPLOAD_KEY_PASSWORD', 'GOOGLE_SERVICES_JSON_BASE64', 'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID',
    'STUDIO_DISPATCH_TOKEN', 'HOMEBREW_TAP_APP_ID', 'HOMEBREW_TAP_APP_PRIVATE_KEY', 'HOMEBREW_TAP_TOKEN',
    'CLOUDFLARE_ACCESS_CLIENT_ID', 'CLOUDFLARE_ACCESS_CLIENT_SECRET',
    'TURBO_REMOTE_CACHE_SIGNATURE_KEY',
)
ANDROID_SIGNING = ('ANDROID_UPLOAD_KEYSTORE_BASE64', 'ANDROID_UPLOAD_KEYSTORE_PASSWORD',
                   'ANDROID_UPLOAD_KEY_ALIAS', 'ANDROID_UPLOAD_KEY_PASSWORD')


def _write_upload_keystore():
    directory = Path(os.environ.get('RUNNER_TEMP',tempfile.gettempdir())) / 'studio-signing'
    directory.mkdir(mode=0o700,exist_ok=True)
    keystore = directory / 'upload.jks'
    keystore.write_bytes(base64.b64decode(os.environ['ANDROID_UPLOAD_KEYSTORE_BASE64'],validate=True))
    keystore.chmod(0o600)
    return keystore


def write_google_services(config):
    """Write the environment's Firebase config wherever a Gradle component declares google_services."""
    components = [item for item in config.data.get('components', []) if item.get('google_services')]
    if not components:
        return
    encoded = os.environ.get('GOOGLE_SERVICES_JSON_BASE64')
    if not encoded:
        raise ValueError('A component declares google_services, but the GOOGLE_SERVICES_JSON_BASE64 secret is empty')
    try:
        content = base64.b64decode(encoded, validate=True)
        packages = {client['client_info']['android_client_info']['package_name'] for client in json.loads(content)['client']}
    except (ValueError, KeyError, TypeError):
        # The message names no content, because the file holds the product's Firebase keys.
        raise ValueError('GOOGLE_SERVICES_JSON_BASE64 is not a base64 google-services.json') from None
    for component in components:
        if component['application_id'] not in packages:
            raise ValueError(f'GOOGLE_SERVICES_JSON_BASE64 has no Android client for {component["application_id"]}')
    for component in components:
        target = Path(config.root) / component.get('path', '.') / component['google_services']
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o600)


def signing_directory(runner_temp=None):
    return Path(runner_temp or os.environ.get('RUNNER_TEMP', tempfile.gettempdir())) / 'studio-signing'


def worker_secrets_path(component, runner_temp=None):
    """The per-job file that holds one Worker's declared secrets; cleanup removes it with the signing directory."""
    return signing_directory(runner_temp) / 'worker-secrets' / f'{component}.json'


def stage_worker_secrets(config, environment):
    """Write each Worker's declared environment secrets to a private file that its deployment uploads.

    The workflow hands this step the job's whole secrets context, so the engine takes the
    variable out of its own environment before any child process could inherit it.
    """
    available = json.loads(os.environ.pop('STUDIO_ENVIRONMENT_SECRETS', '') or '{}')
    for component in config.components:
        names = component.get('deploy', {}).get('secret_names', {}).get(environment)
        if not names:
            continue
        missing = [name for name in names if not isinstance(available.get(name), str) or not available[name]]
        if missing:
            raise ValueError(f'{component["id"]} needs the {environment} environment secrets: {", ".join(missing)}')
        values = {name: available[name] for name in names}
        for value in values.values():
            print('::add-mask::' + value.replace('%', '%25').replace(chr(10), '%0A').replace(chr(13), '%0D'))
        path = worker_secrets_path(component['id'])
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w') as target:
            json.dump(values, target)


def prepare(config, *, signing=None, environment=None):
    if environment is not None:
        stage_worker_secrets(config, environment)
    if signing is None: signing=os.environ.get('GITHUB_EVENT_NAME') not in {'workflow_dispatch','schedule'}
    bindings = config['release'].get('credential_bindings',{})
    if any(name.startswith('VERCEL_') for name in bindings):
        raise ValueError('Retired hosting credential binding: use the native Workers frontend deployment')
    signing_variables = {'APPLE_CERTIFICATE','APPLE_CERTIFICATE_PASSWORD',
                         'SPARKLE_PRIVATE_KEY','APPLE_PROVISIONING_PROFILES', *ANDROID_SIGNING}
    fallback_variables = signing_variables | {'APPLE_API_PRIVATE_KEY','APPLE_API_KEY_ID',
        'APPLE_API_ISSUER','CLOUDFLARE_API_TOKEN','CLOUDFLARE_ACCOUNT_ID',
        'HOMEBREW_TAP_APP_ID','HOMEBREW_TAP_APP_PRIVATE_KEY','HOMEBREW_TAP_TOKEN'}
    selected = {name: os.environ[name] for name in fallback_variables if os.environ.get(name)}
    for variable, resource in bindings.items():
        if not signing and variable in signing_variables:
            continue
        segments = resource.split('/')
        # A declared binding is authoritative. An access failure must not fall
        # back to a stale repository secret for a different product.
        selected[variable] = execute(['gcloud','secrets','versions','access',segments[-1],
                                     '--secret',segments[3],'--project',segments[1]],capture=True)
    for variable, value in sorted(selected.items()):
        if not signing and variable in signing_variables:
            continue
        if not isinstance(value, str) or not value:
            raise ValueError(f'Declared credential is empty: {variable}')
        # Mask before publishing either a fetched binding or repository fallback
        # to later workflow steps. Step-level secrets must not override this.
        masked = value.replace('%', '%25').replace(chr(10), '%0A').replace(chr(13), '%0D')
        print(f'::add-mask::{masked}')
        os.environ[variable] = value
        if os.environ.get('GITHUB_ENV'):
            delimiter = 'STUDIO_' + os.urandom(16).hex()
            with open(os.environ['GITHUB_ENV'],'a') as target:
                target.write(f'{variable}<<{delimiter}\n{value}\n{delimiter}\n')
    if signing and os.environ.get('ANDROID_UPLOAD_KEYSTORE_BASE64'):
        _write_upload_keystore()
    write_google_services(config)
    certificate = os.environ.get('APPLE_CERTIFICATE') if signing else None
    if not certificate:
        return
    password = os.environ.get('APPLE_CERTIFICATE_PASSWORD')
    if not password:
        raise ValueError('Signing certificate requires its import password')
    directory = Path(os.environ.get('RUNNER_TEMP',tempfile.gettempdir())) / 'studio-signing'
    directory.mkdir(mode=0o700,exist_ok=True)
    install_profiles(config, directory)
    keychain = directory / 'signing.keychain-db'
    p12 = directory / 'certificate.p12'
    p12.write_bytes(base64.b64decode(certificate,validate=True)); p12.chmod(0o600)
    keychain_password = os.urandom(32).hex()
    print(f'::add-mask::{keychain_password}')
    def security(*args):
        try:
            subprocess.run(['security',*args],check=True,capture_output=True,text=True)
        except (OSError,subprocess.CalledProcessError):
            raise RuntimeError('Ephemeral signing credential preparation failed') from None
    security('create-keychain','-p',keychain_password,str(keychain))
    security('set-keychain-settings','-lut','21600',str(keychain))
    security('unlock-keychain','-p',keychain_password,str(keychain))
    try:
        security('import',str(p12),'-k',str(keychain),'-P',password,'-T','/usr/bin/codesign','-T','/usr/bin/productbuild')
        security('set-key-partition-list','-S','apple-tool:,apple:,codesign:','-s','-k',keychain_password,str(keychain))
        existing = execute(['security','list-keychains','-d','user'],capture=True)
        import shlex
        security('list-keychains','-d','user','-s',str(keychain),*shlex.split(existing))
    finally:
        p12.unlink(missing_ok=True)
    api_key = os.environ.get('APPLE_API_PRIVATE_KEY')
    if api_key:
        key_path = directory / f'AuthKey_{os.environ["APPLE_API_KEY_ID"]}.p8'
        key_path.write_text(api_key); key_path.chmod(0o600)
        with open(os.environ['GITHUB_ENV'],'a') as target:
            target.write(f'APPLE_API_KEY_PATH={key_path}\n')


def install_profiles(config, directory):
    expected={}
    for component in config.components:
        if component.get('distribution')=='direct':
            for bundle,specifier in component.get('direct_provisioning_profiles',{}).items():
                expected.setdefault(bundle,set()).add(specifier)
        if component.get('distribution')=='app-store':
            for bundle,specifier in component.get('store_provisioning_profiles',{}).items():
                expected.setdefault(bundle,set()).add(specifier)
    if not expected:
        return
    raw=os.environ.get('APPLE_PROVISIONING_PROFILES')
    if not raw:
        raise ValueError('Declared Developer ID profiles require their credential binding')
    payload=json.loads(raw)
    if not isinstance(payload,list) or not payload:
        raise ValueError('Provisioning credential must contain a nonempty list of profiles')
    destination=Path.home()/'Library/Developer/Xcode/UserData/Provisioning Profiles'
    destination.mkdir(parents=True,exist_ok=True)
    installed=[]; found=set()
    record=directory/'installed-profiles.json'
    for encoded in payload:
        data=base64.b64decode(encoded,validate=True)
        temporary=directory/'profile.provisionprofile'
        temporary.write_bytes(data); temporary.chmod(0o600)
        try:
            decoded=subprocess.run(['security','cms','-D','-i',str(temporary)],check=True,capture_output=True).stdout
            profile=plistlib.loads(decoded)
        finally:
            temporary.unlink(missing_ok=True)
        team=config['release']['macos']['team_id']
        identity=profile.get('Entitlements',{}).get('com.apple.application-identifier','')
        bundle=identity.removeprefix(team+'.')
        if team not in profile.get('TeamIdentifier',[]) or bundle not in expected or profile.get('Name') not in expected[bundle]:
            raise ValueError('Provisioning profile does not match its product, team and declared name')
        identifier=profile.get('UUID','')
        if not re.fullmatch(r'[0-9A-Fa-f-]{36}',identifier):
            raise ValueError('Provisioning profile UUID is invalid')
        path=destination/(identifier+'.provisionprofile')
        if path.exists():
            if path.read_bytes()!=data:
                raise ValueError('An installed provisioning profile has conflicting bytes')
        else:
            path.write_bytes(data); path.chmod(0o600); installed.append(str(path))
            record.write_text(json.dumps(installed)); record.chmod(0o600)
        found.add((bundle,profile['Name']))
    if found != {(bundle,name) for bundle,names in expected.items() for name in names}:
        raise ValueError('The credential is missing a declared provisioning profile')


def cleanup():
    directory = Path(os.environ.get('RUNNER_TEMP',tempfile.gettempdir())) / 'studio-signing'
    keychain = directory / 'signing.keychain-db'
    if keychain.exists():
        subprocess.run(['security','delete-keychain',str(keychain)],check=True,capture_output=True)
    record=directory/'installed-profiles.json'
    if record.exists():
        expected=Path.home()/'Library/Developer/Xcode/UserData/Provisioning Profiles'
        for name in json.loads(record.read_text()):
            path=Path(name)
            if path.parent != expected or path.suffix != '.provisionprofile':
                raise ValueError('Invalid ephemeral provisioning profile cleanup path')
            path.unlink(missing_ok=True)
    import shutil
    shutil.rmtree(directory,ignore_errors=False) if directory.exists() else None

if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',nargs='?',choices=['prepare','cleanup'],default='prepare')
    parser.add_argument('--root',type=Path,default=Path.cwd())
    parser.add_argument('--signing',action='store_true',default=None)
    parser.add_argument('--environment',choices=['staging','production'])
    args=parser.parse_args()
    cleanup() if args.mode == 'cleanup' else prepare(load_config(args.root / 'studio.yaml'),signing=args.signing,environment=args.environment)
