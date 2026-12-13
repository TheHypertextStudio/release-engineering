import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'scripts' / 'bootstrap-play-product.sh'


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _setup_fixture(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    product_dir = tmp_path / 'example-android'
    product_dir.mkdir()
    (product_dir / 'studio.yaml').write_text(
        'schema: 1\n'
        'product: example-app\n'
        'repository: studio/example-android\n'
        'owner_repository: studio/example-android\n'
        'components:\n'
        '  - id: android\n'
        '    kind: gradle\n'
        '    path: .\n'
        '    distribution: play\n'
        '    application_id: studio.hypertext.example.app\n'
        'release: {}\n'
    )

    log_file = tmp_path / 'calls.log'
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()

    _write_executable(
        bin_dir / 'gcloud',
        '#!/usr/bin/env bash\n'
        'set -euo pipefail\n'
        'echo "gcloud $*" >> "$TEST_CALL_LOG"\n'
        'exit 0\n',
    )
    _write_executable(
        bin_dir / 'terraform',
        '#!/usr/bin/env python3\n'
        'import json, os, sys\n'
        'with open(os.environ["TEST_CALL_LOG"], "a") as log:\n'
        '    log.write("terraform " + " ".join(sys.argv[1:]) + "\\n")\n'
        'if "output" in sys.argv:\n'
        '    print(json.dumps({\n'
        '        "workload_identity_providers": {"value": {"candidate": "wif-staging", "promote": "wif-prod"}},\n'
        '        "service_accounts": {"value": {"candidate": "sa-staging@example.iam", "promote": "sa-prod@example.iam"}},\n'
        '    }))\n',
    )
    _write_executable(
        bin_dir / 'gh',
        '#!/usr/bin/env python3\n'
        'import json, os, sys\n'
        'args = sys.argv[1:]\n'
        'with open(os.environ["TEST_CALL_LOG"], "a") as log:\n'
        '    log.write("gh " + " ".join(args) + "\\n")\n'
        'if args[:1] == ["api"] and "repos/studio/example-android" in args:\n'
        '    print(json.dumps({"id": 12345, "owner": {"id": 67890}, "default_branch": "main"}))\n'
        'elif args[:2] == ["secret", "list"]:\n'
        '    for name in (\n'
        '        "ANDROID_UPLOAD_KEYSTORE_BASE64",\n'
        '        "ANDROID_UPLOAD_KEYSTORE_PASSWORD",\n'
        '        "ANDROID_UPLOAD_KEY_ALIAS",\n'
        '        "ANDROID_UPLOAD_KEY_PASSWORD",\n'
        '    ):\n'
        '        print(name)\n',
    )
    _write_executable(
        bin_dir / 'jq',
        '#!/usr/bin/env python3\n'
        'import json, sys\n'
        'query = sys.argv[-1]\n'
        'data = json.load(sys.stdin)\n'
        'if query == ".id":\n'
        '    print(data["id"])\n'
        'elif query == ".owner.id":\n'
        '    print(data["owner"]["id"])\n'
        'elif query == ".default_branch":\n'
        '    print(data["default_branch"])\n'
        'elif query == ".workload_identity_providers.value.candidate":\n'
        '    print(data["workload_identity_providers"]["value"]["candidate"])\n'
        'elif query == ".service_accounts.value.candidate":\n'
        '    print(data["service_accounts"]["value"]["candidate"])\n'
        'elif query == ".workload_identity_providers.value.promote":\n'
        '    print(data["workload_identity_providers"]["value"]["promote"])\n'
        'elif query == ".service_accounts.value.promote":\n'
        '    print(data["service_accounts"]["value"]["promote"])\n',
    )

    env = os.environ.copy()
    env['PATH'] = f'{bin_dir}:{os.environ.get("PATH", "")}'
    env['XDG_STATE_HOME'] = str(tmp_path / 'state')
    env['TEST_CALL_LOG'] = str(log_file)
    return product_dir, log_file, env


class BootstrapPlayProductTest(unittest.TestCase):
    def test_defaults_to_shared_release_project_and_skips_paid_apis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            product_dir, log_file, env = _setup_fixture(tmp_path)

            result = subprocess.run(
                [str(SCRIPT), '--product-dir', str(product_dir)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )

            self.assertEqual(result.returncode, 0, msg=f'stdout={result.stdout}\nstderr={result.stderr}')
            self.assertIn('studio.hypertext.example.app', result.stdout)
            calls = log_file.read_text()
            self.assertIn('gh api repos/studio/example-android', calls)
            self.assertIn('gcloud config set project hypertext-studio-releases', calls)
            self.assertIn('gcloud auth application-default set-quota-project hypertext-studio-releases', calls)
            self.assertIn('gh variable set STUDIO_STAGING_WIF_PROVIDER --repo studio/example-android', calls)
            self.assertNotIn('storage.googleapis.com', calls)
            self.assertNotIn('secretmanager.googleapis.com', calls)

            tf_main = (tmp_path / 'state' / 'hypertext-studio' / 'bootstrap' / 'example-app' / 'main.tf').read_text()
            self.assertIn('project_id          = "hypertext-studio-releases"', tf_main)
            self.assertIn('distribution_bucket = ""', tf_main)
            self.assertIn('product             = "example-app"', tf_main)

    def test_accepts_explicit_gcp_project_and_distribution_bucket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            product_dir, log_file, env = _setup_fixture(tmp_path)

            result = subprocess.run(
                [
                    str(SCRIPT),
                    '--product-dir',
                    str(product_dir),
                    '--gcp-project',
                    'studio-example-release',
                    '--distribution-bucket',
                    'studio-example-releases',
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )

            self.assertEqual(result.returncode, 0, msg=f'stdout={result.stdout}\nstderr={result.stderr}')
            calls = log_file.read_text()
            self.assertIn('gcloud config set project studio-example-release', calls)
            self.assertIn('gcloud services enable storage.googleapis.com --project=studio-example-release', calls)
            self.assertIn('gcloud storage buckets describe gs://studio-example-releases', calls)

            tf_main = (tmp_path / 'state' / 'hypertext-studio' / 'bootstrap' / 'example-app' / 'main.tf').read_text()
            self.assertIn('project_id          = "studio-example-release"', tf_main)
            self.assertIn('distribution_bucket = "studio-example-releases"', tf_main)


if __name__ == '__main__':
    unittest.main()
