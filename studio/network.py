"""HTTPS for the engine: one trust store and one identity for every request it makes."""
import functools
import http.client
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = 'Hypertext-Studio-Engine/1 (+https://github.com/TheHypertextStudio/release-engineering)'
# Certificate bundles the operating system keeps current, in the order distributions install them.
SYSTEM_BUNDLES = ('/etc/ssl/cert.pem', '/etc/ssl/certs/ca-certificates.crt', '/etc/pki/tls/certs/ca-bundle.crt',
                  '/etc/ssl/ca-bundle.pem')
# How long one connection or one stalled read may take. Left alone, Linux waits over two minutes.
STALL_SECONDS = 30
# A workflow keeps retrying a download for this long, because the Studio's network has dropped new
# connections for up to five minutes at a time.
CI_RETRY_SECONDS = 360
MAX_WAIT_SECONDS = 60
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024


def _bundles():
    try:
        import certifi
    except ImportError:
        pass
    else:
        yield certifi.where()
    yield from SYSTEM_BUNDLES


@functools.cache
def context():
    """The default trust store, or the system's when this Python ships none.

    python.org's macOS build has no CA certificates until its "Install Certificates"
    script runs, so every HTTPS request from a fresh install would fail verification.
    """
    trusted = ssl.create_default_context()
    if trusted.cert_store_stats()['x509_ca']:
        return trusted
    for path in _bundles():
        try:
            trusted.load_verify_locations(cafile=path)
        except (OSError, ssl.SSLError):
            continue
        return trusted
    return trusted


def urlopen(request, *, timeout, **options):
    if isinstance(request, str):
        request = urllib.request.Request(request)
    # Some hosts, api.adoptium.net among them, refuse Python's default user agent with HTTP 403.
    if not request.has_header('User-agent'):
        request.add_header('User-Agent', USER_AGENT)
    return urllib.request.urlopen(request, timeout=timeout, context=context(), **options)


def _transient(error):
    """True when the same request can succeed later: the network failed, or the server said to come back."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code in {408, 429} or error.code >= 500
    if isinstance(error, urllib.error.URLError):
        return not isinstance(error.reason, ssl.SSLCertVerificationError)
    # A connection that drops or stalls partway through the body raises these without a URLError around them.
    return isinstance(error, (OSError, http.client.IncompleteRead))


def _read(url):
    with urlopen(url, timeout=STALL_SECONDS) as response:
        data = response.read(MAX_DOWNLOAD_BYTES)
        # A sized read returns what arrived when the connection drops early, without an error.
        expected = int(response.headers.get('Content-Length') or 0)
    if len(data) < min(expected, MAX_DOWNLOAD_BYTES):
        raise http.client.IncompleteRead(data, expected - len(data))
    return data


def download(url):
    """The bytes at this URL. A workflow retries a failed connection; a person's machine fails at once,
    because the pre-commit formatter also downloads its tools and must not hold up an offline commit."""
    in_workflow = os.environ.get('GITHUB_ACTIONS') == 'true'
    deadline = time.monotonic() + (CI_RETRY_SECONDS if in_workflow else 0)
    wait = 5
    while True:
        try:
            return _read(url)
        except (OSError, http.client.IncompleteRead) as error:
            if not _transient(error) or time.monotonic() + wait > deadline:
                raise
            print(f'Download failed, retrying in {wait} seconds: {url}: {error}', file=sys.stderr, flush=True)
        time.sleep(wait)
        wait = min(wait * 2, MAX_WAIT_SECONDS)
