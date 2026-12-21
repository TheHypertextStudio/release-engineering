"""Authenticate updates to the shared Homebrew tap with one org-owned GitHub App.

Instead of minting a personal access token per product repository, the Studio
installs one GitHub App on ``TheHypertextStudio/homebrew-tap`` with
``contents: write``.  ``HOMEBREW_TAP_APP_ID`` and
``HOMEBREW_TAP_APP_PRIVATE_KEY`` live once at the organization level (or in
Secret Manager via ``release.credential_bindings``), and each promotion mints a
short-lived installation token scoped strictly to the tap repository.
"""
import base64
import html
import http.server
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

TAP_REPOSITORY = 'TheHypertextStudio/homebrew-tap'
DEFAULT_ORG = 'TheHypertextStudio'
DEFAULT_APP_NAME = 'hypertext-homebrew-tap'
API_BASE = 'https://api.github.com'
API_VERSION = '2022-11-28'
APP_ID_SECRET = 'HOMEBREW_TAP_APP_ID'
APP_KEY_SECRET = 'HOMEBREW_TAP_APP_PRIVATE_KEY'
LEGACY_TOKEN_SECRET = 'HOMEBREW_TAP_TOKEN'


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _mask(value):
    if os.environ.get('GITHUB_ACTIONS') == 'true' and value:
        masked = value.replace('%', '%25').replace('\n', '%0A').replace('\r', '%0D')
        print(f'::add-mask::{masked}')


def _validate_pem(private_key_pem):
    if not isinstance(private_key_pem, str):
        raise ValueError(f'{APP_KEY_SECRET} must be a PEM-encoded RSA private key')
    pem = private_key_pem.strip()
    if not (
        ('-----BEGIN RSA PRIVATE KEY-----' in pem and '-----END RSA PRIVATE KEY-----' in pem)
        or ('-----BEGIN PRIVATE KEY-----' in pem and '-----END PRIVATE KEY-----' in pem)
    ):
        raise ValueError(f'{APP_KEY_SECRET} must be a PEM-encoded RSA private key')
    return pem + '\n'


def build_app_jwt(app_id, private_key_pem, *, now=None, runner=subprocess.run):
    """Build an RS256 GitHub App JWT signed via openssl with zero extra Python deps."""
    app_id_text = str(app_id).strip() if app_id is not None else ''
    if not re.fullmatch(r'[1-9][0-9]*', app_id_text):
        raise ValueError(f'{APP_ID_SECRET} must be a positive numeric GitHub App ID')
    pem = _validate_pem(private_key_pem)
    issued = int(time.time() if now is None else now)
    header = {'alg': 'RS256', 'typ': 'JWT'}
    payload = {'iat': issued - 60, 'exp': issued + 540, 'iss': app_id_text}
    signing_input = f'{_b64url(json.dumps(header, separators=(",", ":")).encode())}.{_b64url(json.dumps(payload, separators=(",", ":")).encode())}'
    with tempfile.TemporaryDirectory(prefix='studio-homebrew-jwt-') as directory:
        key_path = Path(directory) / 'app.pem'
        descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as target:
            target.write(pem)
        result = runner(
            ['openssl', 'dgst', '-sha256', '-sign', str(key_path)],
            input=signing_input.encode('ascii'),
            capture_output=True,
            check=False,
        )
    if result.returncode != 0 or not result.stdout:
        raise ValueError('Failed to sign GitHub App JWT with openssl')
    return f'{signing_input}.{_b64url(result.stdout)}'


def _api_request(method, url, *, token=None, payload=None):
    headers = {
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': API_VERSION,
        'User-Agent': 'Hypertext-Studio-Release-Engine/1.0',
    }
    if token:
        headers['Authorization'] = f'Bearer {token}'
    body = None
    if payload is not None:
        headers['Content-Type'] = 'application/json'
        body = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read().decode('utf-8')
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as error:
        detail = error.read().decode('utf-8', errors='replace')[:240]
        raise ValueError(f'GitHub API {method} {urllib.parse.urlparse(url).path} failed (HTTP {error.code}): {detail}') from None


def mint_tap_token(app_id, private_key_pem, *, repository=TAP_REPOSITORY, request=_api_request, now=None, runner=subprocess.run):
    """Discover the tap installation and mint a 1-hour contents:write token scoped only to it."""
    if '/' not in repository:
        raise ValueError(f'Expected owner/repo for Homebrew tap, got {repository!r}')
    _, repo_name = repository.split('/', 1)
    jwt = build_app_jwt(app_id, private_key_pem, now=now, runner=runner)
    installation = request('GET', f'{API_BASE}/repos/{repository}/installation', token=jwt)
    installation_id = installation.get('id') if isinstance(installation, dict) else None
    if type(installation_id) is not int or installation_id < 1:
        raise ValueError(f'GitHub App is not installed on {repository}')
    response = request(
        'POST',
        f'{API_BASE}/app/installations/{installation_id}/access_tokens',
        token=jwt,
        payload={'repositories': [repo_name], 'permissions': {'contents': 'write'}},
    )
    token = response.get('token') if isinstance(response, dict) else None
    if not isinstance(token, str) or not token:
        raise ValueError(f'GitHub did not return an installation token for {repository}')
    _mask(token)
    return token


def resolve_tap_token(*, env=None, repository=TAP_REPOSITORY, mint=mint_tap_token):
    """Return an ephemeral GitHub App tap token, or fall back to legacy HOMEBREW_TAP_TOKEN."""
    source = os.environ if env is None else env
    app_id = (source.get(APP_ID_SECRET) or '').strip()
    app_key = (source.get(APP_KEY_SECRET) or '').strip()
    if app_id and app_key:
        return mint(app_id, app_key, repository=repository)
    if app_id and not app_key:
        raise ValueError(f'Homebrew tap App auth requires both {APP_ID_SECRET} and {APP_KEY_SECRET}; {APP_KEY_SECRET} is missing')
    if app_key and not app_id:
        raise ValueError(f'Homebrew tap App auth requires both {APP_ID_SECRET} and {APP_KEY_SECRET}; {APP_ID_SECRET} is missing')
    legacy = (source.get(LEGACY_TOKEN_SECRET) or '').strip()
    if legacy:
        return legacy
    raise ValueError(
        f'Direct distribution requires {APP_ID_SECRET} and {APP_KEY_SECRET} '
        f'(or legacy {LEGACY_TOKEN_SECRET}) to update the Homebrew tap'
    )


def app_manifest(callback_url, *, name=DEFAULT_APP_NAME, org=DEFAULT_ORG):
    """Return the GitHub App Manifest payload for the org-owned tap publisher."""
    return {
        'name': name,
        'url': f'https://github.com/{org}/homebrew-tap',
        'redirect_url': callback_url,
        'public': False,
        'default_permissions': {'contents': 'write'},
        'default_events': [],
    }


def _set_org_secret(name, value, *, org, visibility):
    result = subprocess.run(
        ['gh', 'secret', 'set', name, '--org', org, '--visibility', visibility],
        input=value,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[:240]
        raise ValueError(f'Failed to set org secret {name} on {org}: {detail}')


def bootstrap_tap_app(*, org=DEFAULT_ORG, tap_repository=TAP_REPOSITORY, visibility='all', name=DEFAULT_APP_NAME, timeout_seconds=300):
    """Create, install, upload secrets for, and verify the shared Homebrew tap GitHub App."""
    print(f'Step 1 of 5: Starting local manifest callback to create {name} in {org}.')
    state = {'code': None, 'error': None}
    done = threading.Event()
    manifest_holder = {'json': ''}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == '/callback':
                params = urllib.parse.parse_qs(parsed.query)
                code = (params.get('code') or [''])[0]
                if code:
                    state['code'] = code
                    body = b'<h1>GitHub App created.</h1><p>Return to your terminal to finish setup.</p>'
                else:
                    state['error'] = 'Callback did not include a manifest code.'
                    body = b'<h1>Setup failed.</h1><p>No manifest code received.</p>'
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.end_headers()
                self.wfile.write(body)
                done.set()
                return
            action = html.escape(f'https://github.com/organizations/{org}/settings/apps/new', quote=True)
            manifest_attr = html.escape(manifest_holder['json'], quote=True)
            page = (
                '<!doctype html><html><body>'
                f'<form id="f" action="{action}" method="post">'
                f'<input type="hidden" name="manifest" value="{manifest_attr}">'
                '<button type="submit">Create Homebrew Tap GitHub App</button>'
                '</form><script>document.getElementById("f").submit();</script>'
                '</body></html>'
            ).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(page)

    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    callback_url = f'http://127.0.0.1:{port}/callback'
    manifest_holder['json'] = json.dumps(app_manifest(callback_url, name=name, org=org))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        start_url = f'http://127.0.0.1:{port}/'
        print(f'Open {start_url} if your browser does not launch automatically, then confirm creating {name}.')
        webbrowser.open(start_url)
        if not done.wait(timeout=timeout_seconds):
            raise ValueError('Timed out waiting for GitHub App creation callback')
        if state['error'] or not state['code']:
            raise ValueError(state['error'] or 'GitHub App manifest callback failed')
    finally:
        server.shutdown()
        server.server_close()

    print('Step 2 of 5: Exchanging manifest code for app credentials.')
    created = _api_request('POST', f'{API_BASE}/app-manifests/{urllib.parse.quote(state["code"], safe="")}/conversions')
    app_id = str(created.get('id') or '').strip()
    pem = created.get('pem') or ''
    slug = created.get('slug') or name
    if not app_id or not pem:
        raise ValueError('GitHub did not return app id and private key during manifest conversion')

    install_url = f'https://github.com/apps/{slug}/installations/new'
    print(f'Step 3 of 5: Install {slug} exclusively on {tap_repository} at {install_url}.')
    webbrowser.open(install_url)
    jwt = build_app_jwt(app_id, pem)
    deadline = time.time() + timeout_seconds
    installed = False
    while time.time() < deadline:
        try:
            info = _api_request('GET', f'{API_BASE}/repos/{tap_repository}/installation', token=jwt)
            if isinstance(info, dict) and info.get('id'):
                installed = True
                break
        except ValueError:
            pass
        time.sleep(3)
    if not installed:
        raise ValueError(f'Timed out waiting for {slug} installation on {tap_repository}')

    print(f'Step 4 of 5: Saving {APP_ID_SECRET} and {APP_KEY_SECRET} as {org} organization secrets (visibility: {visibility}).')
    _set_org_secret(APP_ID_SECRET, app_id, org=org, visibility=visibility)
    _set_org_secret(APP_KEY_SECRET, pem, org=org, visibility=visibility)

    print(f'Step 5 of 5: Minting an ephemeral token and verifying read access to {tap_repository}.')
    token = mint_tap_token(app_id, pem, repository=tap_repository)
    casks = _api_request('GET', f'{API_BASE}/repos/{tap_repository}/contents/Casks', token=token)
    count = len(casks) if isinstance(casks, list) else 0
    print(f'Done. {slug} (id {app_id}) is installed on {tap_repository}, org secrets are stored, and {count} cask entries are readable.')
    return {'app_id': app_id, 'slug': slug, 'tap_repository': tap_repository, 'casks': count}
