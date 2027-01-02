import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from studio.ci import create, delivered, verify_hosted, verify_run, promotion_order
from studio.candidate import CandidateError
from studio.config import Config
from studio.lifecycle import run as lifecycle_run

class CITests(unittest.TestCase):
    def setUp(self):
        self.manifest = dict(repository='Studio/app', source_sha='a'*40, workflow_run_id=12, workflow_run_attempt=2, tooling_revision='b'*40)
        self.run = dict(id=12, run_attempt=2, head_sha='a'*40, head_branch='main', event='push', conclusion='success', repository={'full_name':'Studio/app'}, path='.github/workflows/studio.yml')
    def test_requires_successful_default_branch_candidate_workflow(self):
        verify_run(self.manifest, self.run, 'main')
        for changed in ({'head_sha':'c'*40}, {'head_branch':'feature'}, {'event':'pull_request'}, {'conclusion':'failure'}, {'path':'.github/workflows/other.yml'}, {'run_attempt':3}):
            with self.subTest(changed=changed), self.assertRaises(CandidateError):
                verify_run(self.manifest, {**self.run, **changed}, 'main')
    def hosted(self, *, built='failure', latest=None, jobs=None):
        """Verify the candidate of attempt 2 against a fake run with a later attempt 3."""
        base = 'repos/Studio/app'
        job = dict(name='studio / Candidate', conclusion='success', started_at='05:10', completed_at='06:12', runner_id=7, runner_name='Mac 7')
        jobs = {2: [job], 3: [{**job, 'id': 99}], **(jobs or {})}
        routes = {base: {'default_branch': 'main'}, f'{base}/actions/runs/12': {**self.run, 'run_attempt': 3, **(latest or {})},
                  f'{base}/actions/runs/12/attempts/2': {**self.run, 'conclusion': built},
                  **{f'{base}/actions/runs/12/attempts/{number}/jobs?per_page=100': {'jobs': value} for number, value in jobs.items()}}
        with patch('studio.ci.api', side_effect=routes.__getitem__):
            verify_hosted(SimpleNamespace(data=self.manifest))
    def test_a_rerun_that_passes_the_dropped_jobs_vouches_for_the_same_candidate(self):
        self.hosted()
        self.hosted(built='success', latest={'conclusion': 'failure'})
    def test_a_rerun_never_vouches_for_a_candidate_it_did_not_carry_over(self):
        rebuilt = dict(name='studio / Candidate', conclusion='success', started_at='08:05', completed_at='09:00', runner_id=8, runner_name='Mac 8')
        for changed in ({'latest': {'conclusion': 'failure'}}, {'latest': {'conclusion': None}}, {'latest': {'run_attempt': 2}},
                        {'latest': {'head_sha': 'c'*40}}, {'latest': {'event': 'pull_request'}},
                        {'jobs': {3: [rebuilt]}}, {'jobs': {3: []}}, {'jobs': {2: [], 3: []}},
                        {'jobs': {2: [{**rebuilt, 'conclusion': 'failure'}], 3: [rebuilt]}}):
            with self.subTest(changed=changed), self.assertRaises(CandidateError):
                self.hosted(**changed)
    def test_dependencies_promote_before_clients_and_site(self):
        components=[{'id':'site','kind':'static-site'}, {'id':'app','kind':'macos'}, {'id':'api','kind':'cloud-run'}, {'id':'db','kind':'cloudflare-worker'}]
        self.assertEqual([c['id'] for c in promotion_order(components)], ['api','db','app','site'])
    def test_a_held_component_builds_but_is_never_delivered(self):
        components=[{'id':'phone','kind':'gradle','distribution':'play','hold':True},{'id':'site','kind':'static-site','distribution':'workers'},{'id':'kit','kind':'swiftpm'}]
        self.assertEqual([c['id'] for c in delivered(components)], ['site'])

    def test_candidate_skips_non_packaged_privileged_component_checks(self):
        class StopAfterCheck(Exception):
            pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = Config(root, {
                'schema': 1,
                'product': 'app',
                'repository': 'Studio/app',
                'components': [
                    {'id': 'app', 'kind': 'macos', 'path': '.', 'distribution': 'direct'},
                    {'id': 'tooling', 'kind': 'scripts', 'path': 'scripts', 'platform': 'macos', 'privileged': True},
                    {'id': 'priv_web', 'kind': 'static-site', 'path': 'web', 'distribution': 'workers', 'privileged': True},
                ],
                'release': {},
            })
            seen = []

            def fake_run(_config, action, **kwargs):
                seen.append((action, kwargs))
                raise StopAfterCheck()

            env = {
                'GITHUB_EVENT_NAME': 'push',
                'GITHUB_REF': 'refs/heads/main',
                'GITHUB_REPOSITORY': 'Studio/app',
                'GITHUB_SHA': 'a' * 40,
            }
            with patch.dict(os.environ, env, clear=False), \
                 patch('studio.ci.api', return_value={'default_branch': 'main'}), \
                 patch('studio.ci._engine_revision', return_value='b' * 40), \
                 patch('studio.ci.execute', side_effect=['a' * 40, '']), \
                 patch('studio.ci.run', side_effect=fake_run):
                with self.assertRaises(StopAfterCheck):
                    create(config, root / 'out', 'b' * 40)
            self.assertEqual(seen, [('check', {'exclude': {'tooling'}})])

    def test_lifecycle_run_excludes_components_without_failing_when_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scripts').mkdir()
            config = Config(root, {
                'schema': 1,
                'product': 'app',
                'repository': 'Studio/app',
                'components': [
                    {'id': 'tooling', 'kind': 'scripts', 'path': 'scripts', 'platform': 'macos', 'privileged': True},
                ],
                'release': {},
            })
            commands = []
            with patch('studio.lifecycle._component_commands', side_effect=lambda *args: commands.append(args[1]['id']) or []):
                self.assertEqual(lifecycle_run(config, 'check', gate=False, exclude={'tooling'}), [])
            self.assertEqual(commands, [])
