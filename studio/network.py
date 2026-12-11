"""HTTPS for the engine: one trust store and one identity for every request it makes."""
import functools
import ssl
import urllib.request

USER_AGENT = 'Hypertext-Studio-Engine/1 (+https://github.com/TheHypertextStudio/release-engineering)'
# Certificate bundles the operating system keeps current, in the order distributions install them.
SYSTEM_BUNDLES = ('/etc/ssl/cert.pem', '/etc/ssl/certs/ca-certificates.crt', '/etc/pki/tls/certs/ca-bundle.crt',
                  '/etc/ssl/ca-bundle.pem')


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
