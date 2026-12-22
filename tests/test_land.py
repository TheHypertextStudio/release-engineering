"""./run land puts a branch on main through its one pull request, by rebase."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from studio import land


def git(root, *args):
    result = subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True)
    if result.returncode:
        raise AssertionError(result.stderr)
    return result.stdout.strip()


class FakeGitHub:
    """Stands in for gh; records every call and answers from `state`."""

    def __init__(self, open_pull=None, required_checks=False, check_sequences=None):
        self.calls = []
        self.open_pull = open_pull
        self.required_checks = required_checks
        self.check_sequences = list(check_sequences) if check_sequences is not None else [
            [{'name': 'ci', 'bucket': 'pass'}]
        ]
        self.check_index = 0

    def __call__(self, *arguments):
        self.calls.append(arguments)
        if arguments[:2] == ('pr', 'list'):
            return str(self.open_pull) if self.open_pull else ''
        if arguments[:2] == ('pr', 'create'):
            self.open_pull = 9
            return 'https://github.com/owner/product/pull/9'
        if arguments[:2] == ('pr', 'view'):
            number = arguments[2]
            return f'https://github.com/owner/product/pull/{number}'
        if arguments[:2] == ('pr', 'checks'):
            payload = self.check_sequences[min(self.check_index, len(self.check_sequences) - 1)]
            self.check_index += 1
            return json.dumps(payload)
        if arguments[0] == 'api':
            return 'true' if self.required_checks else 'false'
        return ''

    def verbs(self):
        return [' '.join(call[:2]) for call in self.calls]


class Checkout(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.remote = base / 'remote.git'
        git(base, 'init', '--quiet', '--bare', '--initial-branch=main', str(self.remote))
        self.root = base / 'product'
        git(base, 'clone', '--quiet', str(self.remote), str(self.root))
        for key, value in (('user.name', 'Dev'), ('user.email', 'dev@hypertext.studio'), ('commit.gpgsign', 'false')):
            git(self.root, 'config', key, value)
        self.commit('a.txt', 'chore(dx): Start the product')
        git(self.root, 'push', '--quiet', 'origin', 'main')
        git(self.root, 'checkout', '--quiet', '-b', 'feature')

    def commit(self, name, subject):
        (self.root / name).write_text(subject)
        git(self.root, 'add', name)
        git(self.root, 'commit', '--quiet', '-m', subject)

    def advance_main(self, name):
        git(self.root, 'checkout', '--quiet', 'main')
        self.commit(name, f'chore(dx): Move main with {name}')
        git(self.root, 'push', '--quiet', 'origin', 'main')
        git(self.root, 'checkout', '--quiet', 'feature')

    def description(self, text='## TL;DR\n\nWhy this exists.\n'):
        path = self.root.parent / 'description.md'
        path.write_text(text)
        return path

    def land(self, github, policy=lambda root, base, head: None, body_file=None):
        return land.land(self.root, github=github, check_commits=policy, body_file=body_file)


class LandTests(Checkout):
    def test_rebases_onto_the_moved_main_and_pushes_only_the_branch(self):
        self.commit('b.txt', 'feat(ui): Add b')
        self.advance_main('c.txt')
        github = FakeGitHub(open_pull=7)
        self.land(github)
        self.assertEqual(git(self.root, 'rev-list', '--merges', 'origin/main..HEAD'), '')
        self.assertEqual(git(self.root, 'merge-base', 'HEAD', 'origin/main'), git(self.root, 'rev-parse', 'origin/main'))
        self.assertEqual(git(self.remote, 'rev-parse', 'feature'), git(self.root, 'rev-parse', 'HEAD'))
        self.assertNotEqual(git(self.remote, 'rev-parse', 'main'), git(self.root, 'rev-parse', 'HEAD'))

    def test_reuses_the_open_pull_request_instead_of_creating_one(self):
        self.commit('b.txt', 'feat(ui): Add b')
        github = FakeGitHub(open_pull=7)
        self.land(github)
        self.assertNotIn('pr create', github.verbs())
        self.assertIn(('pr', 'merge', '7', '--rebase'), github.calls)

    def test_creates_the_pull_request_once_when_none_is_open(self):
        self.commit('b.txt', 'feat(ui): Add b')
        github = FakeGitHub()
        body = self.description()
        self.assertEqual(str(self.land(github, body_file=body)), '9')
        created = [call for call in github.calls if call[:2] == ('pr', 'create')]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0][-2:], ('--body-file', str(body)))

    def test_refuses_to_open_a_pull_request_nobody_described_before_pushing(self):
        self.commit('b.txt', 'feat(ui): Add b')
        github = FakeGitHub()
        with self.assertRaisesRegex(ValueError, '--body-file'):
            self.land(github)
        self.assertNotIn('pr create', github.verbs())
        self.assertEqual(subprocess.run(['git', '-C', str(self.remote), 'rev-parse', '--verify', 'feature'],
                                        capture_output=True).returncode, 128)

    def test_refuses_an_empty_description(self):
        self.commit('b.txt', 'feat(ui): Add b')
        github = FakeGitHub()
        with self.assertRaisesRegex(ValueError, 'no pull request description'):
            self.land(github, body_file=self.description('\n'))
        self.assertEqual(github.calls, [])

    def test_gives_an_open_pull_request_the_new_description(self):
        self.commit('b.txt', 'feat(ui): Add b')
        github = FakeGitHub(open_pull=7)
        body = self.description()
        self.land(github, body_file=body)
        self.assertIn(('pr', 'edit', '7', '--body-file', str(body)), github.calls)
        self.assertNotIn('pr create', github.verbs())

    def test_merges_with_auto_only_where_main_requires_checks(self):
        self.commit('b.txt', 'feat(ui): Add b')
        guarded = FakeGitHub(open_pull=7, required_checks=True)
        self.land(guarded)
        self.assertIn(('pr', 'merge', '7', '--rebase', '--auto'), guarded.calls)
        self.assertNotIn('pr checks', guarded.verbs())

    def test_waits_for_checks_before_merging_where_main_requires_none(self):
        self.commit('b.txt', 'feat(ui): Add b')
        open_ruleset = FakeGitHub(
            open_pull=7,
            check_sequences=[
                [{'name': 'ci', 'bucket': 'pending'}],
                [{'name': 'ci', 'bucket': 'pass'}],
            ],
        )
        self.land(open_ruleset)
        verbs = open_ruleset.verbs()
        self.assertLess(verbs.index('event listen'), verbs.index('pr merge'))
        self.assertLess(verbs.index('pr checks'), verbs.index('pr merge'))
        self.assertNotIn('--auto', open_ruleset.calls[-1])
        for call in open_ruleset.calls:
            self.assertNotIn('--watch', call)

    def test_stops_without_merging_when_checks_fail(self):
        self.commit('b.txt', 'feat(ui): Add b')
        failing = FakeGitHub(
            open_pull=7,
            check_sequences=[[{'name': 'ci', 'bucket': 'fail'}]],
        )
        with self.assertRaisesRegex(ValueError, 'failed'):
            self.land(failing)
        self.assertNotIn('pr merge', failing.verbs())
        self.assertNotIn('event listen', failing.verbs())

    def test_refuses_to_land_main(self):
        git(self.root, 'checkout', '--quiet', 'main')
        with self.assertRaisesRegex(ValueError, 'main'):
            self.land(FakeGitHub())

    def test_refuses_a_dirty_tree(self):
        (self.root / 'a.txt').write_text('edited')
        with self.assertRaisesRegex(ValueError, 'uncommitted'):
            self.land(FakeGitHub())

    def test_stops_on_a_rebase_conflict_and_leaves_no_rebase_running(self):
        self.commit('a.txt', 'feat(ui): Rewrite a')
        git(self.root, 'checkout', '--quiet', 'main')
        self.commit('a.txt', 'chore(dx): Rewrite a on main')
        git(self.root, 'push', '--quiet', 'origin', 'main')
        git(self.root, 'checkout', '--quiet', 'feature')
        github = FakeGitHub()
        with self.assertRaisesRegex(ValueError, 'conflict'):
            self.land(github)
        self.assertFalse((Path(git(self.root, 'rev-parse', '--git-path', 'rebase-merge'))).exists())
        self.assertEqual(github.calls, [])

    def test_a_commit_policy_failure_stops_before_any_push(self):
        self.commit('b.txt', 'feat(ui): Add b')

        def reject(root, base, head):
            raise ValueError('bad message')

        with self.assertRaisesRegex(ValueError, 'bad message'):
            self.land(FakeGitHub(), policy=reject)
        self.assertEqual(subprocess.run(['git', '-C', str(self.remote), 'rev-parse', '--verify', 'feature'],
                                        capture_output=True).returncode, 128)


if __name__ == '__main__':
    unittest.main()
