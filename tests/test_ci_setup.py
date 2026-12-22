import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from studio.candidate import CandidateError, write_candidate
from studio.ci_setup import setup
from studio.config import load_config
from studio import toolchains


DECLARATION = '''schema: 1
product: example
repository: studio/example
owner_repository: studio/example
components:
  - id: app
    kind: swiftpm
    path: .
    build:
      configuration: release
release: {}
'''


class CISetupTests(unittest.TestCase):
    def prepare(self, root, product_root='landing'):
        product = root / 'landing'
        product.mkdir()
        (product / 'studio.yaml').write_text(DECLARATION)
        config = load_config(product / 'studio.yaml')
        candidate = root / 'candidate'
        candidate.mkdir()
        (candidate / 'studio.yaml').write_text(DECLARATION)
        payload = b'candidate artifact'
        (candidate / 'app.zip').write_bytes(payload)
        data = {
            'schema': 1, 'id': '12-1', 'product': 'example', 'repository': 'studio/example',
            'product_root': product_root,
            'source_sha': 'a' * 40, 'tooling_revision': 'b' * 40,
            'workflow_run_id': 12, 'workflow_run_attempt': 1, 'version': '1.0.1',
            'build_number': 12, 'toolchains': toolchains.load(),
            'artifacts': [{'component': 'app', 'channel': 'direct', 'path': 'app.zip',
                           'sha256': hashlib.sha256(payload).hexdigest(), 'size': len(payload)}],
            'checks': {'build': 'passed'}, 'prerequisites': {'tooling-revision': 'passed'},
            'compatibility': {},
        }
        write_candidate(candidate / 'candidate.json', data)
        return product, candidate

    def git(self, folder, *arguments):
        identity = ['-c', 'user.name=Test', '-c', 'user.email=test@example.com', '-c', 'commit.gpgsign=false']
        return subprocess.run(['git', *identity, *arguments], cwd=folder, check=True, text=True, capture_output=True).stdout.strip()

    def commit_pins(self, engine, pins):
        (engine / 'studio').mkdir(exist_ok=True)
        (engine / 'studio/toolchains.json').write_text(json.dumps(pins))
        self.git(engine, 'add', 'studio/toolchains.json')
        self.git(engine, 'commit', '--allow-empty', '-m', 'Pins')
        return self.git(engine, 'rev-parse', 'HEAD')

    def promotion(self, root, *, engine_pins=None, stray=False):
        """A candidate whose engine is checked out, and the revision of a newer live engine with other pins."""
        product, candidate = self.prepare(root)
        engine = root / 'engine'
        engine.mkdir()
        self.git(engine, 'init', '-b', 'main')
        built_with = {**toolchains.load(), 'node': '22.0.0'}
        base = self.commit_pins(engine, {'node': '20.0.0'})
        if stray:
            self.git(engine, 'switch', '-c', 'stray')
        revision = self.commit_pins(engine, engine_pins or built_with)
        if stray:
            self.git(engine, 'switch', '-C', 'main', base)
        live = self.commit_pins(engine, toolchains.load())
        self.git(engine, 'switch', '--detach', revision)
        self.git(product, 'init', '-b', 'main')
        self.git(product, 'add', '.')
        self.git(product, 'commit', '-m', 'Source')
        data = json.loads((candidate / 'candidate.json').read_text())
        data.update(toolchains=built_with, tooling_revision=revision, source_sha=self.git(product, 'rev-parse', 'HEAD'))
        for name in ('candidate.json', 'candidate.json.sha256'):
            (candidate / name).unlink()
        write_candidate(candidate / 'candidate.json', data)
        return product, candidate, engine, live

    def validate(self, product, candidate, engine, live):
        with patch.dict(os.environ, {'STUDIO_ENGINE_ROOT': str(engine)}, clear=False), \
             patch('studio.ci_setup.repository_relative_root', return_value='landing'):
            return setup(product, candidate_directory=candidate, validate_only=True, live_engine=live)

    def test_a_candidate_from_an_older_live_engine_can_be_promoted_after_the_pins_change(self):
        with tempfile.TemporaryDirectory() as temporary:
            product, *rest = self.promotion(Path(temporary))
            self.assertEqual(self.validate(product, *rest).root, product.resolve())

    def test_a_candidate_from_an_engine_that_was_never_live_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(CandidateError, 'live engine history'):
                self.validate(*self.promotion(Path(temporary), stray=True))

    def test_a_candidate_whose_pins_differ_from_its_own_engine_is_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(CandidateError, 'toolchain'):
                self.validate(*self.promotion(Path(temporary), engine_pins=toolchains.load()))

    def test_validation_before_credentials_needs_the_live_engine(self):
        with tempfile.TemporaryDirectory() as temporary:
            product, candidate, engine, _ = self.promotion(Path(temporary))
            for missing in (None, ''):
                with self.assertRaisesRegex(CandidateError, 'live engine revision'):
                    self.validate(product, candidate, engine, missing)

    def test_mismatched_root_fails_before_engine_or_provider_commands(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            product, candidate = self.prepare(root, product_root='.')
            with patch('studio.ci_setup.repository_relative_root', return_value='landing'), \
                 patch('studio.ci_setup.execute') as execute:
                with self.assertRaisesRegex(CandidateError, 'product root'):
                    setup(product, candidate_directory=candidate, validate_only=True, live_engine='d' * 40)
            execute.assert_not_called()

    def test_validate_only_emits_exact_node_without_installing_tools_or_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            product, _ = self.prepare(root)
            output = root / 'output'
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(output), 'NODE_AUTH_TOKEN': 'fake-token', 'RUNNER_TEMP': str(root)}, clear=True), \
                 patch('studio.ci_setup.execute') as execute:
                setup(product, validate_only=True)
            self.assertIn('node=24.20.0\n', output.read_text())
            self.assertFalse((root / 'studio-npmrc').exists())
            execute.assert_not_called()

    def test_promotion_must_run_the_engine_revision_that_built_the_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            product, candidate = self.prepare(root)
            with patch.dict(os.environ, {'STUDIO_ENGINE_ROOT': str(root)}, clear=False), \
                 patch('studio.ci_setup.repository_relative_root', return_value='landing'), \
                 patch('studio.ci_setup.execute', side_effect=['a' * 40, 'c' * 40]):
                with self.assertRaisesRegex(CandidateError, 'tooling revision'):
                    setup(product, candidate_directory=candidate, validate_only=True, live_engine='d' * 40)


if __name__ == '__main__':
    unittest.main()
