import importlib.util
import pathlib
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("checkout_setup", ROOT / "scripts/setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class Recorder:
    def __init__(self, failing=None):
        self.calls = []
        self.failing = failing

    def __call__(self, argv, cwd=None):
        self.calls.append(argv)
        return SimpleNamespace(returncode=1 if argv[0] == self.failing else 0)


class SetupTests(unittest.TestCase):
    def test_every_checkout_gets_the_same_environment(self):
        runner, lines = Recorder(), []
        self.assertEqual(setup.run(ROOT, runner=runner, out=lines.append), 0)
        self.assertEqual(len(runner.calls), 3)
        self.assertIn(["swift", "package", "resolve"], runner.calls)

    def test_setup_runs_no_copied_formatter_or_hook_installer(self):
        runner = Recorder()
        setup.run(ROOT, runner=runner, out=lambda line: None)
        text = " ".join(" ".join(call) for call in runner.calls)
        self.assertNotIn(".hypertext", text)
        self.assertFalse((ROOT / ".hypertext").exists())

    def test_failed_step_stops_setup(self):
        runner, lines = Recorder(failing="swift"), []
        self.assertEqual(setup.run(ROOT, runner=runner, out=lines.append), 1)
        self.assertIn("Failed: Swift package dependencies", lines)


if __name__ == "__main__":
    unittest.main()
