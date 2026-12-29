"""Tests for the pre-push 500-line authored source and test file limit."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from studio import source_limits

ZERO = '0' * 40


def git(root, *args):
    result = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f'git {args} failed: {result.stderr}')
    return result.stdout.strip()


class SourceLimitsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / 'repo'
        self.remote = Path(folder.name).resolve() / 'remote.git'
        self.root.mkdir()
        git(self.root, 'init', '--quiet', '--initial-branch=main')
        git(self.root, 'config', 'user.name', 'Dev')
        git(self.root, 'config', 'user.email', 'dev@hypertext.studio')
        git(self.root, 'config', 'commit.gpgsign', 'false')
        git(self.root.parent, 'init', '--bare', '--quiet', str(self.remote))
        git(self.root, 'remote', 'add', 'origin', str(self.remote))

    def _commit_file(self, relative_path, lines, message='feat(ui): Add file'):
        target = self.root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(''.join(f'val x{i} = {i}\n' for i in range(lines)))
        git(self.root, 'add', '.')
        git(self.root, 'commit', '--quiet', '-m', message)
        return git(self.root, 'rev-parse', 'HEAD')

    def test_file_at_limit_passes(self):
        head = self._commit_file('src/Ok.kt', 500)
        updates = f'refs/heads/main {head} refs/heads/main {ZERO}\n'
        self.assertEqual(source_limits.verify_push(self.root, 'origin', updates), 0)

    def test_file_over_limit_fails_with_name_and_count(self):
        head = self._commit_file('src/TooLong.kt', 501)
        updates = f'refs/heads/main {head} refs/heads/main {ZERO}\n'
        with self.assertRaisesRegex(ValueError, r'src/TooLong\.kt \(501 lines\)'):
            source_limits.verify_push(self.root, 'origin', updates)

    def test_generated_and_attributed_files_are_skipped(self):
        (self.root / '.gitattributes').write_text('src/Attr.kt linguist-generated\n')
        self._commit_file('src/generated/Gen.kt', 620)
        head = self._commit_file('src/Attr.kt', 620)
        updates = f'refs/heads/main {head} refs/heads/main {ZERO}\n'
        self.assertEqual(source_limits.verify_push(self.root, 'origin', updates), 0)

    def test_non_source_files_and_deletions_pass(self):
        head = self._commit_file('docs/long.md', 700)
        updates = f'refs/heads/main {head} refs/heads/main {ZERO}\n'
        self.assertEqual(source_limits.verify_push(self.root, 'origin', updates), 0)
        delete_updates = f'(delete) {ZERO} refs/heads/feature {head}\n'
        self.assertEqual(source_limits.verify_push(self.root, 'origin', delete_updates), 0)

    def test_counts_pushed_blob_not_dirty_working_tree(self):
        head = self._commit_file('src/Checked.swift', 501)
        (self.root / 'src/Checked.swift').write_text('let shrunk = true\n')
        updates = f'refs/heads/main {head} refs/heads/main {ZERO}\n'
        with self.assertRaisesRegex(ValueError, r'src/Checked\.swift \(501 lines\)'):
            source_limits.verify_push(self.root, 'origin', updates)


if __name__ == '__main__':
    unittest.main()
