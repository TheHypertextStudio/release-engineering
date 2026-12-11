"""Local Git hooks that ./run setup installs, and the launcher they enter through."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio import hooks, toolchains
from studio.config import load_config
from studio.lifecycle import run
from test_config import MACOS
from test_commits import SCOPES

ROOT = Path(__file__).resolve().parents[1]


def git(root, *args, **kwargs):
    return subprocess.run(['git', *args], cwd=root, capture_output=True, text=True, **kwargs)


class Checkout(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / 'product'
        self.root.mkdir()
        git(self.root, 'init', '--quiet', '--initial-branch=main')
        git(self.root, 'config', 'user.name', 'Dev')
        git(self.root, 'config', 'user.email', 'dev@hypertext.studio')
        git(self.root, 'config', 'commit.gpgsign', 'false')

    def hooks_dir(self):
        return Path(git(self.root, 'rev-parse', '--path-format=absolute', '--git-common-dir').stdout.strip()) / 'hooks'


class InstallTests(Checkout):
    def test_installs_every_hook_through_the_launcher(self):
        with patch.dict(os.environ, {'GITHUB_ACTIONS': ''}):
            installed = hooks.install(self.root)
        self.assertEqual(sorted(installed), ['commit-msg', 'post-commit', 'pre-commit', 'pre-push'])
        for name in installed:
            path = self.hooks_dir() / name
            text = path.read_text()
            self.assertTrue(os.access(path, os.X_OK), name)
            self.assertIn(f'exec ./run hook {name} "$@"', text)
            self.assertNotIn('python', text)

    def test_install_is_idempotent_and_refuses_a_foreign_hook(self):
        with patch.dict(os.environ, {'GITHUB_ACTIONS': ''}):
            hooks.install(self.root)
            hooks.install(self.root)
            (self.hooks_dir() / 'pre-commit').write_text('#!/bin/sh\necho mine\n')
            with self.assertRaisesRegex(ValueError, 'pre-commit'):
                hooks.install(self.root)

    def test_the_retired_committed_hooks_directory_is_unhooked(self):
        git(self.root, 'config', '--local', 'core.hooksPath', '.githooks')
        with patch.dict(os.environ, {'GITHUB_ACTIONS': ''}):
            hooks.install(self.root)
        self.assertEqual(git(self.root, 'config', '--get', 'core.hooksPath').stdout, '')

    def test_worktrees_share_the_hooks_and_run_their_own_launcher(self):
        git(self.root, 'commit', '--quiet', '--allow-empty', '-m', 'seed')
        other = self.root.parent / 'other'
        git(self.root, 'worktree', 'add', '--quiet', str(other))
        with patch.dict(os.environ, {'GITHUB_ACTIONS': ''}):
            hooks.install(other)
        self.assertTrue((self.hooks_dir() / 'pre-commit').is_file())

    def test_setup_installs_the_hooks(self):
        (self.root / 'studio.yaml').write_text(MACOS + SCOPES)
        config = load_config(self.root / 'studio.yaml')
        with patch('studio.hooks.install') as install, patch('studio.toolchains.ensure'), \
                patch('studio.tools.prepare_sparkle'), patch('studio.lifecycle._services', return_value=[]):
            run(config, 'setup', runner=lambda argv, cwd: 0)
        install.assert_called_once_with(config.root)

    def test_outside_a_checkout_or_in_ci_nothing_is_installed(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(hooks.install(Path(folder)), [])
        with patch.dict(os.environ, {'GITHUB_ACTIONS': 'true'}):
            self.assertEqual(hooks.install(self.root), [])


class LauncherTests(unittest.TestCase):
    def test_launcher_requires_the_pinned_python_minor_version(self):
        pinned = '.'.join(toolchains.load()['python'].split('.')[:2])
        self.assertIn(f"want='{pinned}'", (ROOT / 'templates/run').read_text())

    def test_launcher_fails_clearly_when_only_an_older_python_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            shutil.copyfile(ROOT / 'templates/run', folder / 'run')
            (folder / 'run').chmod(0o755)
            (folder / 'bin').mkdir()
            # Both names the launcher tries behave like macOS /usr/bin/python3 3.9, which cannot
            # run the engine. Faking both keeps a real Python in /usr/bin, as on Ubuntu 26.04, out.
            for name in ('python3', 'python3.14'):
                fake = folder / 'bin' / name
                fake.write_text('#!/bin/sh\nexit 1\n')
                fake.chmod(0o755)
            result = subprocess.run(['/bin/sh', str(folder / 'run'), 'format', '--check'], capture_output=True, text=True,
                                    env={'PATH': f'{fake.parent}:/usr/bin:/bin', 'HOME': str(folder)})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Python 3.14 is required', result.stderr)
        self.assertNotIn('Traceback', result.stderr)


@unittest.skipUnless(shutil.which('python3.14'), 'needs the pinned Python on PATH')
class EndToEndTests(Checkout):
    """A real commit through the installed hooks and the launcher."""

    def setUp(self):
        super().setUp()
        spec = importlib.util.spec_from_file_location('build_release', ROOT / 'scripts/build-release.py')
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        engine = self.root.parent / 'studio.pyz'
        build.build(engine)
        shutil.copyfile(ROOT / 'templates/run', self.root / 'run')
        (self.root / 'run').chmod(0o755)
        (self.root / 'studio.yaml').write_text(MACOS + SCOPES)
        # Formatting has its own tests; these commits exercise the hooks alone.
        (self.root / '.gitattributes').write_text('* -format\n')
        self.environment ={**os.environ, 'STUDIO_ENGINE': str(engine), 'GITHUB_ACTIONS': ''}
        self.environment.pop('GIT_INDEX_FILE', None)
        result = subprocess.run(['./run', 'hook', 'install'], cwd=self.root, env=self.environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def commit(self, message):
        git(self.root, 'add', '.')
        return subprocess.run(['git', 'commit', '--quiet', '-m', message], cwd=self.root, env=self.environment,
                              capture_output=True, text=True)

    def test_a_policy_message_commits_and_any_other_is_refused(self):
        refused = self.commit('update stuff')
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('feat(scope)', refused.stderr)
        accepted = self.commit('feat(ui): Show the bedtime countdown')
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_a_non_studio_committer_is_refused_before_the_message(self):
        git(self.root, 'config', 'user.email', 'me@example.com')
        environment = {**self.environment}
        environment.pop('HYPERTEXT_ALLOW_NON_STUDIO_EMAIL', None)
        git(self.root, 'add', '.')
        result = subprocess.run(['git', 'commit', '--quiet', '-m', 'feat(ui): Show the bedtime countdown'],
                                cwd=self.root, env=environment, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('hypertext.studio', result.stderr)


if __name__ == '__main__':
    unittest.main()
