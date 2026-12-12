import re
import unittest
from pathlib import Path

from studio.credentials import STANDARD_SECRETS

ROOT = Path(__file__).resolve().parents[1]


class StandardSecretTests(unittest.TestCase):
    def test_the_pipeline_reads_only_the_standard_secret_names(self):
        workflow = (ROOT / '.github/workflows/product.yml').read_text()
        used = set(re.findall(r'secrets\.([A-Z0-9_]+)', workflow))
        self.assertLessEqual(used, set(STANDARD_SECRETS))
        # Each step binds a secret to an environment variable of the same name,
        # so the engine and the GitHub settings page use one vocabulary.
        for variable, secret in re.findall(r'^\s+([A-Z0-9_]+): \$\{\{ secrets\.([A-Z0-9_]+) \}\}', workflow, re.M):
            self.assertEqual(variable, secret)
        # The credentials step alone reads the whole context, to stage the Worker secrets a product declares.
        whole = re.findall(r'^\s+([A-Z0-9_]+): \$\{\{ toJSON\(secrets\) \}\}', workflow, re.M)
        self.assertEqual(whole, ['STUDIO_ENVIRONMENT_SECRETS', 'STUDIO_ENVIRONMENT_SECRETS'])
        self.assertEqual(workflow.count('toJSON(secrets)'), 2)

    def test_every_standard_secret_is_documented(self):
        documented = (ROOT / 'docs/standard.md').read_text()
        for name in STANDARD_SECRETS:
            self.assertIn(f'`{name}`', documented)


if __name__ == '__main__':
    unittest.main()
