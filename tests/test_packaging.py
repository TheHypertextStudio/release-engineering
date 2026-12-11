import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "templates/run"


class PackagingTests(unittest.TestCase):
    def offline_env(self, root):
        """Shadow curl and gh so the launcher cannot reach the network."""
        tools = root / "offline-bin"
        tools.mkdir()
        for name in ("curl", "gh"):
            (tools / name).write_text("#!/bin/sh\nexit 1\n")
            (tools / name).chmod(0o755)
        (tools / "python3").symlink_to(sys.executable)
        return {**os.environ, "PATH": f"{tools}:/usr/bin:/bin", "XDG_CACHE_HOME": str(root / "cache")}

    def product(self, root):
        launcher = root / "product with spaces/run"
        launcher.parent.mkdir()
        shutil.copyfile(LAUNCHER, launcher)
        launcher.chmod(0o755)
        return launcher

    def test_launcher_has_no_per_product_bytes(self):
        text = LAUNCHER.read_text()
        self.assertIn("releases/download/$channel", text)
        self.assertIn("channel='v1'", text)
        self.assertNotRegex(text, r"[0-9a-f]{64}")

    def test_launcher_rejects_a_cached_engine_that_differs_from_its_checksum(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            launcher = self.product(root)
            cache = root / "cache/hypertext-studio/release-engineering/v1"
            cache.mkdir(parents=True)
            (cache / "studio.pyz").write_text("malicious code")
            (cache / "SHA256SUMS").write_text("a" * 64 + "  studio.pyz\n")
            result = subprocess.run([str(launcher), "doctor"], cwd=root, env=self.offline_env(root), text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing or corrupt", result.stderr)

    def test_launcher_runs_a_verified_cached_engine_with_anchored_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            launcher = self.product(root)
            cache = root / "cache/hypertext-studio/release-engineering/v1"
            cache.mkdir(parents=True)
            engine = cache / "studio.pyz"
            with zipfile.ZipFile(engine, "w") as archive:
                archive.writestr("__main__.py", "import json,sys; print(json.dumps(sys.argv[1:]))")
            (cache / "SHA256SUMS").write_text(hashlib.sha256(engine.read_bytes()).hexdigest() + "  studio.pyz\n")
            result = subprocess.run([str(launcher), "release", "inspect", "--candidate", "a value"], cwd=root, env=self.offline_env(root), text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout), ["--root", str(launcher.parent), "release", "inspect", "--candidate", "a value"])

    def test_ci_runs_the_engine_it_resolved_instead_of_the_moving_tag(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            launcher = self.product(root)
            engine = root / "resolved.pyz"
            with zipfile.ZipFile(engine, "w") as archive:
                archive.writestr("__main__.py", "import json,sys; print(json.dumps(sys.argv[1:]))")
            env = {**self.offline_env(root), "STUDIO_ENGINE": str(engine)}
            result = subprocess.run([str(launcher), "check"], cwd=root, env=env, text=True, capture_output=True, check=True)
            self.assertEqual(json.loads(result.stdout), ["--root", str(launcher.parent), "check"])

    def test_release_archive_carries_the_toolchain_pin_and_shared_configs(self):
        with tempfile.TemporaryDirectory() as folder:
            output = pathlib.Path(folder) / "studio.pyz"
            subprocess.run([sys.executable, str(ROOT / "scripts/build-release.py"), "--output", str(output)], check=True, capture_output=True)
            names = zipfile.ZipFile(output).namelist()
        for name in ("studio/toolchains.json", "studio/lint/swiftlint.yml", "studio/templates/run", "studio/templates/studio.yml"):
            self.assertIn(name, names)


if __name__ == "__main__":
    unittest.main()
