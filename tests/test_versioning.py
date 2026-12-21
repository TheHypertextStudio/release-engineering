import unittest
from studio.versioning import next_version, validate_semver, version_from_git
from pathlib import Path
import subprocess
import tempfile

class VersioningTests(unittest.TestCase):
    def test_conventional_commit_bumps(self):
        self.assertEqual(next_version('1.2.3', ['fix(ui): Repair selection']), '1.2.4')
        self.assertEqual(next_version('1.2.3', ['feat(ui): Add export']), '1.3.0')
        self.assertEqual(next_version('1.2.3', ['feat(ui)!: Replace export']), '2.0.0')
        self.assertEqual(next_version('1.2.3', ['chore: Change\n\nBREAKING CHANGE: New API']), '2.0.0')

    def test_below_minimum_baseline_advances_to_floor(self):
        self.assertEqual(next_version('0.0.0', ['docs: Initialize']), '0.1.0')
        self.assertEqual(next_version('0.0.27', ['fix(app): Repair gate']), '0.1.0')
        self.assertEqual(next_version('0.0.27', ['feat(app): Add sync']), '0.1.0')
        self.assertEqual(next_version('0.0.27', ['feat(app)!: Replace API']), '1.0.0')

    def test_override_must_advance_version_and_meet_floor(self):
        self.assertEqual(next_version('1.2.3', [], '1.5.0'), '1.5.0')
        with self.assertRaises(ValueError):
            next_version('1.2.3', [], '1.2.3')
        with self.assertRaisesRegex(ValueError, 'at least 0.1.0'):
            next_version('0.0.1', [], '0.0.2')

    def test_maintenance_push_creates_patch_candidate(self):
        self.assertEqual(next_version('1.2.3', ['docs: Explain API']), '1.2.4')

    def test_version_uses_recorded_production_instead_of_an_older_tag(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.run(['git',*args],cwd=directory,check=True,capture_output=True,text=True).stdout.strip()
            git('init'); git('config','user.email','test@example.com'); git('config','user.name','Test')
            path=Path(directory)/'app'; path.write_text('first')
            git('add','app')
            message=Path(directory)/'message'; message.write_text('feat: Add app\n')
            git('commit','--file',str(message)); git('tag','v0.1.0')
            path.write_text('second'); git('add','app'); message.write_text('feat: Add another feature\n'); git('commit','--file',str(message))
            production=git('rev-parse','HEAD')
            path.write_text('third'); git('add','app'); message.write_text('fix: Correct behavior\n'); git('commit','--file',str(message))
            self.assertEqual(version_from_git(directory,previous={'version':'0.2.0','source_sha':production}),'0.2.1')
            self.assertEqual(version_from_git(directory,'0.2.0',previous={'version':'0.2.0','source_sha':production}),'0.2.1')
            with self.assertRaises(ValueError):
                version_from_git(directory,'0.1.0',previous={'version':'0.2.0','source_sha':production})

    def test_version_advances_from_annotated_candidate_tags_and_is_idempotent_on_rerun(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                return subprocess.run(['git', *args], cwd=directory, check=True, capture_output=True, text=True).stdout.strip()
            git('init'); git('config', 'user.email', 'test@example.com'); git('config', 'user.name', 'Test')
            path = Path(directory) / 'app'
            message = Path(directory) / 'message'
            path.write_text('1'); git('add', 'app'); message.write_text('feat: First\n'); git('commit', '--file', str(message))
            first_version = version_from_git(directory)
            self.assertEqual(first_version, '0.1.0')
            git('tag', '-a', 'build/1', '-m', f'studio-version: {first_version}')
            # Rerunning the exact same commit reuses its SemVer.
            self.assertEqual(version_from_git(directory), '0.1.0')

            path.write_text('2'); git('add', 'app'); message.write_text('fix: Repair\n'); git('commit', '--file', str(message))
            second_version = version_from_git(directory)
            self.assertEqual(second_version, '0.1.1')
            git('tag', '-a', 'build/2', '-m', f'studio-version: {second_version}')

            path.write_text('3'); git('add', 'app'); message.write_text('feat: Second\n'); git('commit', '--file', str(message))
            third_version = version_from_git(directory)
            self.assertEqual(third_version, '0.2.0')
            git('tag', '-a', 'build/3', '-m', f'studio-version: {third_version}')

            path.write_text('4'); git('add', 'app'); message.write_text('feat!: Replace\n'); git('commit', '--file', str(message))
            self.assertEqual(version_from_git(directory), '1.0.0')

    def test_validate_semver_enforces_strict_semver_and_floor(self):
        self.assertEqual(validate_semver('0.1.0'), '0.1.0')
        self.assertEqual(validate_semver('0.1.0-dev', allow_prerelease=True), '0.1.0-dev')
        self.assertEqual(validate_semver('1.2.3-beta.1', allow_prerelease=True), '1.2.3-beta.1')
        self.assertEqual(validate_semver('v1.2.3', allow_v_prefix=True), '1.2.3')
        self.assertEqual(validate_semver('0.0.27', allow_below_minimum=True), '0.0.27')
        for invalid in ('0.0.0', '0.0.1', '0.0.27', '1.0', 'v1.2.3', '01.2.3', '1.2.3.4', '0.1.0-beta.1', '1.0.0 Alpha', '', None, 1.0):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_semver(invalid)
