"""The commit policy: Conventional headers, registered scopes, identity and a linear main."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio import commits
from studio.config import ConfigError, load_config
from test_config import MACOS

SCOPES = '''commit_scopes:
  enforcement: Bedtime enforcement
  ui:
    description: Interface
    technical: true
  legacy:
    description: Old domain
    retired: true
'''
POLICY = commits.policy({'commit_scopes': {
    'enforcement': 'Bedtime enforcement',
    'ui': {'description': 'Interface', 'technical': True},
    'legacy': {'description': 'Old domain', 'retired': True},
}})
TRAILER = '\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\n'


def git(root, *args, **kwargs):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, text=True, **kwargs).stdout.strip()


class RegistryTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'studio.yaml'
            path.write_text(text)
            return load_config(path)

    def test_scopes_are_product_facts_in_studio_yaml(self):
        config = self.load(MACOS + SCOPES)
        self.assertEqual(commits.policy(config.data)['scopes']['enforcement']['description'], 'Bedtime enforcement')
        self.assertFalse(commits.policy(config.data)['scopes']['enforcement']['technical'])

    def test_scope_entries_are_closed(self):
        with self.assertRaisesRegex(ConfigError, 'commit_scopes'):
            self.load(MACOS + 'commit_scopes:\n  app:\n    description: App\n    run: make\n')

    def test_catch_all_scopes_are_rejected(self):
        for name in ('misc', 'other', 'general', 'all'):
            with self.subTest(name=name), self.assertRaisesRegex(ConfigError, name):
                self.load(MACOS + f'commit_scopes:\n  {name}: Everything\n')

    def test_scope_names_are_kebab_case(self):
        with self.assertRaisesRegex(ConfigError, 'Bad_Scope'):
            self.load(MACOS + 'commit_scopes:\n  Bad_Scope: Nope\n')

    def test_identity_profiles(self):
        self.load(MACOS + SCOPES + 'commit_identity:\n  profile: personal\n  allowed_emails: [me@example.com]\n')
        with self.assertRaisesRegex(ConfigError, 'identity'):
            self.load(MACOS + SCOPES + 'commit_identity:\n  profile: personal\n  allowed_emails: ["*@example.com"]\n')

    def test_a_product_without_scopes_cannot_pass_the_policy(self):
        with self.assertRaisesRegex(ValueError, 'commit_scopes'):
            commits.policy(self.load(MACOS).data)

    def test_the_old_registry_file_is_not_read(self):
        self.assertNotIn('commits.json', Path(commits.__file__).read_text())


class MessageTests(unittest.TestCase):
    def valid(self, message):
        return commits.validate_message(message, POLICY)

    def test_conventional_header_with_registered_scope_passes(self):
        row = self.valid('fix(enforcement): Let the gate take clicks before it fades in' + TRAILER)
        self.assertEqual((row['type'], row['scope']), ('fix', 'enforcement'))

    def test_only_feat_fix_and_chore_are_allowed(self):
        for header in ('perf(ui): Faster', 'feat: No scope', 'docs(ui): Words', 'feat(ui):Missing space'):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, 'feat'):
                self.valid(header)

    def test_unregistered_and_retired_scopes_fail(self):
        with self.assertRaisesRegex(ValueError, 'Unregistered scope'):
            self.valid('feat(billing): Charge people')
        with self.assertRaisesRegex(ValueError, 'retired'):
            self.valid('feat(legacy): Revive it')

    def test_vague_descriptions_fail(self):
        with self.assertRaisesRegex(ValueError, 'actual'):
            self.valid('fix(ui): update')

    def test_title_and_body_need_a_blank_line(self):
        with self.assertRaisesRegex(ValueError, 'blank line'):
            self.valid('fix(ui): Show the countdown\nbody')

    def test_chore_needs_a_body(self):
        with self.assertRaisesRegex(ValueError, 'chore'):
            self.valid('chore(ui): Rename the countdown view' + TRAILER)
        self.valid('chore(ui): Rename the countdown view\n\nThe name now matches the screen.' + TRAILER)

    def test_product_scopes_need_product_language(self):
        with self.assertRaisesRegex(ValueError, 'product-facing'):
            self.valid('feat(enforcement): Lock the screen\n\nAdds `LockController.swift`.')
        self.valid('feat(ui): Lock the screen\n\nAdds `LockController.swift`.')

    def test_breaking_changes_explain_themselves(self):
        with self.assertRaisesRegex(ValueError, 'BREAKING'):
            self.valid('feat(ui)!: Drop the old layout')
        self.valid('feat(ui)!: Drop the old layout\n\nBREAKING CHANGE: Saved layouts reset.')

    def test_coauthor_trailers_name_a_person_and_email(self):
        with self.assertRaisesRegex(ValueError, 'Co-authored-by'):
            self.valid('fix(ui): Show the countdown\n\nCo-authored-by: someone')


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        git(self.root, 'init', '--quiet', '--initial-branch=main')
        git(self.root, 'config', 'user.name', 'Dev')
        git(self.root, 'config', 'user.email', 'dev@hypertext.studio')
        git(self.root, 'config', 'commit.gpgsign', 'false')
        self.count = 0
        self.commit('chore(ui): Start the project\n\nThe first commit.')
        self.base = git(self.root, 'rev-parse', 'HEAD')

    def commit(self, message, name=None):
        self.count += 1
        (self.root / (name or f'file-{self.count}.txt')).write_text(message)
        git(self.root, 'add', '.')
        git(self.root, 'commit', '--quiet', '--no-verify', '-F', '-', input=message)
        return git(self.root, 'rev-parse', 'HEAD')


class RangeTests(Repository):
    def test_every_commit_in_the_range_must_pass(self):
        self.commit('feat(ui): Show the countdown')
        head = self.commit('feat(ui): Show the bedtime')
        self.assertEqual(len(commits.check_range(self.root, self.base, head, POLICY)), 2)
        bad = self.commit('wip')
        with self.assertRaisesRegex(ValueError, bad[:12]):
            commits.check_range(self.root, self.base, bad, POLICY)

    def test_merge_commits_cannot_enter_a_linear_main(self):
        git(self.root, 'switch', '--quiet', '-c', 'topic')
        self.commit('feat(ui): Show the countdown')
        git(self.root, 'switch', '--quiet', 'main')
        self.commit('feat(ui): Show the bedtime')
        git(self.root, 'merge', '--quiet', '--no-ff', '--no-edit', 'topic')
        head = git(self.root, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'rebase'):
            commits.check_range(self.root, self.base, head, POLICY)

    def test_ci_range_reads_the_pull_request_merge_queue_or_push_event(self):
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as event:
            json.dump({'pull_request': {'base': {'sha': 'a' * 40}, 'head': {'sha': 'b' * 40}}}, event)
        self.addCleanup(os.unlink, event.name)
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_EVENT_PATH': event.name}):
            self.assertEqual(commits.ci_range(), ('a' * 40, 'b' * 40))
        Path(event.name).write_text(json.dumps({'merge_group': {'base_sha': 'e' * 40, 'head_sha': 'f' * 40}}))
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'merge_group', 'GITHUB_EVENT_PATH': event.name}):
            self.assertEqual(commits.ci_range(), ('e' * 40, 'f' * 40))
        Path(event.name).write_text(json.dumps({'before': 'c' * 40, 'after': 'd' * 40}))
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'push', 'GITHUB_EVENT_PATH': event.name}):
            self.assertEqual(commits.ci_range(), ('c' * 40, 'd' * 40))
        Path(event.name).write_text(json.dumps({'before': '0' * 40, 'after': 'd' * 40}))
        with patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'push', 'GITHUB_EVENT_PATH': event.name}):
            self.assertEqual(commits.ci_range(), ('d' * 40 + '^', 'd' * 40))


class IdentityTests(Repository):
    def test_studio_profile_requires_a_studio_committer(self):
        commits.require_identity(self.root, POLICY)
        git(self.root, 'config', 'user.email', 'me@example.com')
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('HYPERTEXT_ALLOW_NON_STUDIO_EMAIL', None)
            with self.assertRaisesRegex(ValueError, 'hypertext.studio'):
                commits.require_identity(self.root, POLICY)
        with patch.dict(os.environ, {'HYPERTEXT_ALLOW_NON_STUDIO_EMAIL': '1'}):
            commits.require_identity(self.root, POLICY)

    def test_personal_profile_allows_only_listed_emails(self):
        policy = {**POLICY, 'identity': {'profile': 'personal', 'allowed_emails': ['me@example.com']}}
        git(self.root, 'config', 'user.email', 'me@example.com')
        commits.require_identity(self.root, policy)
        git(self.root, 'config', 'user.email', 'dev@hypertext.studio')
        with self.assertRaisesRegex(ValueError, 'approved'):
            commits.require_identity(self.root, policy)


class PushTests(Repository):
    def setUp(self):
        super().setUp()
        self.zero = '0' * 40

    def test_new_branch_commits_are_validated(self):
        git(self.root, 'switch', '--quiet', '-c', 'topic')
        good = self.commit('feat(ui): Show the countdown')
        self.assertEqual(commits.verify_push(self.root, 'origin', f'refs/heads/topic {good} refs/heads/topic {self.zero}\n', POLICY), 2)
        bad = self.commit('feat(billing): Charge people')
        with self.assertRaisesRegex(ValueError, 'Unregistered'):
            commits.verify_push(self.root, 'origin', f'refs/heads/topic {bad} refs/heads/topic {self.zero}\n', POLICY)

    def test_main_cannot_be_rewritten_or_deleted(self):
        published = self.commit('feat(ui): Show the countdown')
        git(self.root, 'reset', '--quiet', '--hard', self.base)
        rewritten = self.commit('feat(ui): Show the bedtime', name='other.txt')
        with self.assertRaisesRegex(ValueError, 'main'):
            commits.verify_push(self.root, 'origin', f'refs/heads/main {rewritten} refs/heads/main {published}\n', POLICY)
        with self.assertRaisesRegex(ValueError, 'main'):
            commits.verify_push(self.root, 'origin', f'(delete) {self.zero} refs/heads/main {published}\n', POLICY)

    def test_rebased_branch_checks_only_commits_no_remote_has(self):
        # A pull request branch cut before main moved, then rebased onto main,
        # must not re-check main's history, which predates today's policy.
        git(self.root, 'switch', '--quiet', '-c', 'topic')
        stale = self.commit('feat(ui): Show the countdown')
        git(self.root, 'update-ref', 'refs/remotes/origin/topic', stale)
        git(self.root, 'switch', '--quiet', 'main')
        self.commit('docs(docs): Explain an old rule')
        main = self.commit('feat(ui): Show the bedtime')
        git(self.root, 'update-ref', 'refs/remotes/origin/main', main)
        git(self.root, 'switch', '--quiet', '-c', 'rebased')
        rebased = self.commit('feat(ui): Show the countdown', name='countdown.txt')
        self.assertEqual(commits.verify_push(self.root, 'origin', f'refs/heads/rebased {rebased} refs/heads/topic {stale}\n', POLICY), 1)
        bad = self.commit('wip')
        with self.assertRaisesRegex(ValueError, bad[:12]):
            commits.verify_push(self.root, 'origin', f'refs/heads/rebased {bad} refs/heads/topic {stale}\n', POLICY)

    def test_fast_forward_of_main_checks_only_new_commits(self):
        head = self.commit('feat(ui): Show the countdown')
        self.assertEqual(commits.verify_push(self.root, 'origin', f'refs/heads/main {head} refs/heads/main {self.base}\n', POLICY), 1)


if __name__ == '__main__':
    unittest.main()
