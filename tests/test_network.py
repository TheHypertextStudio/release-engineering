import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import network


class _Response:
    def __init__(self):
        self.request = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, *_):
        return b'bytes'


class NetworkTests(unittest.TestCase):
    def setUp(self):
        network.context.cache_clear()
        self.addCleanup(network.context.cache_clear)

    def test_requests_identify_the_engine_instead_of_python(self):
        # api.adoptium.net answers Python's default user agent with HTTP 403.
        seen = {}

        def fake(request, **options):
            seen['agent'] = request.get_header('User-agent')
            seen['context'] = options.get('context')
            return _Response()

        with patch('urllib.request.urlopen', side_effect=fake):
            with network.urlopen('https://api.adoptium.net/v3/assets', timeout=5) as response:
                self.assertEqual(response.read(), b'bytes')
        self.assertTrue(seen['agent'].startswith('Hypertext-Studio-Engine/'))
        self.assertIsInstance(seen['context'], ssl.SSLContext)

    def test_a_python_without_certificates_trusts_the_system_store(self):
        # python.org's macOS build has no CA bundle until its installer script runs.
        bundle = Path(ssl.get_default_verify_paths().openssl_cafile or '')
        if not bundle.is_file():
            bundle = next((Path(path) for path in network.SYSTEM_BUNDLES if Path(path).is_file()), None)
        if bundle is None:
            self.skipTest('This machine has no system certificate bundle')
        empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with tempfile.TemporaryDirectory() as folder, \
                patch('studio.network.ssl.create_default_context', return_value=empty), \
                patch('studio.network._bundles', return_value=[str(Path(folder) / 'missing.pem'), str(bundle)]):
            context = network.context()
        self.assertGreater(context.cert_store_stats()['x509_ca'], 0)

    def test_every_engine_download_goes_through_the_shared_trust_store(self):
        root = Path(network.__file__).parent
        offenders = [path.name for path in root.glob('*.py') if path.name != 'network.py'
                     and 'from urllib.request import' in path.read_text() and 'urlopen' in path.read_text().split('from urllib.request import', 1)[1].splitlines()[0]]
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
