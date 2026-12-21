import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

from studio import config, summary


def _make_config(components, *, repository='TheHypertextStudio/demo', product='demo', release=None):
    return SimpleNamespace(
        product=product,
        components=components,
        data={'repository': repository, 'release': release or {}},
        __getitem__=lambda self, key: {'repository': repository, 'release': release or {}}[key],
    )


class _Cfg:
    def __init__(self, components, *, repository='TheHypertextStudio/demo', product='demo', release=None):
        self.product = product
        self.components = components
        self._data = {'repository': repository, 'release': release or {}}

    def __getitem__(self, key):
        return self._data[key]


def _write_studio(root, components):
    data = {
        'schema': 1,
        'product': 'demo',
        'repository': 'TheHypertextStudio/demo',
        'owner_repository': 'TheHypertextStudio/demo',
        'commit_scopes': {'app': 'App code'},
        'commit_identity': {'profile': 'personal', 'allowed_emails': ['dev@example.com']},
        'components': components,
        'release': {'required_checks': [components[0]['id']]},
    }
    (Path(root) / 'studio.yaml').write_text(yaml.safe_dump(data), encoding='utf-8')


class ConfigUrlValidationTests(unittest.TestCase):
    def test_accepts_valid_play_internal_testing_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_studio(tmp, [{
                'id': 'app',
                'kind': 'gradle',
                'path': '.',
                'distribution': 'play',
                'application_id': 'studio.hypertext.apps.demo',
                'internal_testing_url': 'https://play.google.com/apps/internaltest/4700000000000000000',
            }])
            loaded = config.load_config(Path(tmp) / 'studio.yaml')
            self.assertEqual(
                loaded.components[0]['internal_testing_url'],
                'https://play.google.com/apps/internaltest/4700000000000000000',
            )

    def test_rejects_invalid_internal_testing_url_and_wrong_distribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_studio(tmp, [{
                'id': 'app',
                'kind': 'gradle',
                'path': '.',
                'distribution': 'play',
                'application_id': 'studio.hypertext.apps.demo',
                'internal_testing_url': 'https://example.com/bad',
            }])
            with self.assertRaises(config.ConfigError):
                config.load_config(Path(tmp) / 'studio.yaml')

            _write_studio(tmp, [{
                'id': 'web',
                'kind': 'cloudflare-worker',
                'path': '.',
                'distribution': 'workers',
                'internal_testing_url': 'https://play.google.com/apps/internaltest/12345',
            }])
            with self.assertRaises(config.ConfigError):
                config.load_config(Path(tmp) / 'studio.yaml')

    def test_accepts_valid_testflight_url_and_rejects_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_studio(tmp, [{
                'id': 'ios',
                'kind': 'ios',
                'path': '.',
                'distribution': 'app-store',
                'project': 'Demo.xcodeproj',
                'scheme': 'Demo',
                'app_store_id': '1234567890',
                'testflight_url': 'https://testflight.apple.com/join/AbCdEfGh',
            }])
            loaded = config.load_config(Path(tmp) / 'studio.yaml')
            self.assertEqual(loaded.components[0]['testflight_url'], 'https://testflight.apple.com/join/AbCdEfGh')

            _write_studio(tmp, [{
                'id': 'ios',
                'kind': 'ios',
                'path': '.',
                'distribution': 'app-store',
                'project': 'Demo.xcodeproj',
                'scheme': 'Demo',
                'testflight_url': 'https://apps.apple.com/app/id1234567890',
            }])
            with self.assertRaises(config.ConfigError):
                config.load_config(Path(tmp) / 'studio.yaml')


class SummaryRenderingTests(unittest.TestCase):
    def _candidate(self, *, cid='123-1', version='0.1.0', build_number=42):
        return SimpleNamespace(
            digest='a' * 64,
            data={'id': cid, 'version': version, 'build_number': build_number, 'repository': 'TheHypertextStudio/demo'},
        )

    def test_play_candidate_with_and_without_internal_testing_url(self):
        cand = self._candidate()
        with_url = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.apps.docket',
            'internal_testing_url': 'https://play.google.com/apps/internaltest/470123',
            'sideload_variant': 'plainRelease',
        }])
        md = summary.render_summary(with_url, stage='candidate', candidate=cand)
        self.assertIn('https://play.google.com/apps/internaltest/470123', md)
        self.assertIn('https://play.google.com/apps/testing/studio.hypertext.apps.docket', md)
        self.assertIn('https://github.com/TheHypertextStudio/demo/releases/tag/component-ready-123-1', md)
        self.assertNotIn(summary.INTERNAL_TESTING_NOTE, md)

        without_url = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.apps.docket',
        }])
        md2 = summary.render_summary(without_url, stage='candidate', candidate=cand)
        self.assertIn('https://play.google.com/apps/testing/studio.hypertext.apps.docket', md2)
        self.assertIn(summary.INTERNAL_TESTING_NOTE, md2)

    def test_play_hold_and_tracks_and_promote(self):
        cand = self._candidate()
        held = _Cfg([{'id': 'app', 'distribution': 'play', 'application_id': 'studio.hypertext.curfew', 'hold': True}])
        md_held = summary.render_summary(held, stage='candidate', candidate=cand)
        self.assertIn('held from Play', md_held)
        self.assertNotIn('play.google.com', md_held)

        live = _Cfg([{'id': 'app', 'distribution': 'play', 'application_id': 'studio.hypertext.apps.docket'}])
        md_alpha = summary.render_summary(live, stage='promote', candidate=cand, play_track='alpha', result={'state': 'completed'})
        self.assertIn('https://play.google.com/apps/testing/studio.hypertext.apps.docket', md_alpha)
        md_prod = summary.render_summary(live, stage='promote', candidate=cand, play_track='production', result={'state': 'completed'})
        self.assertIn('https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket', md_prod)
        md_tracks = summary.render_summary(
            live,
            stage='tracks',
            tracks={'components': {'app': {'tracks': [{'track': 'internal', 'releases': [{'versionCodes': ['58001']}]}]}}},
        )
        self.assertIn('internal: 58001', md_tracks)
        self.assertIn(summary.INTERNAL_TESTING_NOTE, md_tracks)

    def test_app_store_direct_worker_and_packages(self):
        cand = self._candidate()
        cfg = _Cfg(
            [
                {
                    'id': 'ios',
                    'distribution': 'app-store',
                    'app_store_id': '987654321',
                    'testflight_url': 'https://testflight.apple.com/join/ZzYyXxWw',
                },
                {'id': 'mac', 'distribution': 'direct'},
                {'id': 'api', 'distribution': 'workers', 'health_url': 'https://api.example.com/health'},
                {'id': 'ts', 'distribution': 'npm'},
                {'id': 'kt', 'distribution': 'maven'},
            ],
            release={'macos': {'sparkle': {'feed_url': 'https://example.com/appcast.xml'}}},
        )
        md_cand = summary.render_summary(cfg, stage='candidate', candidate=cand)
        self.assertIn('https://testflight.apple.com/join/ZzYyXxWw', md_cand)
        self.assertIn('https://appstoreconnect.apple.com/apps/987654321/testflight', md_cand)
        self.assertIn('https://github.com/TheHypertextStudio/demo/releases/tag/component-ready-123-1', md_cand)
        self.assertIn('https://api.example.com/health', md_cand)
        self.assertIn('https://github.com/orgs/TheHypertextStudio/packages?repo_name=demo', md_cand)

        md_prod = summary.render_summary(cfg, stage='promote', candidate=cand, result={'state': 'completed'})
        self.assertIn('https://apps.apple.com/app/id987654321', md_prod)
        self.assertIn('https://github.com/TheHypertextStudio/demo/releases/tag/v0.1.0', md_prod)
        self.assertIn('https://example.com/appcast.xml', md_prod)

    def test_append_step_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'summary.md'
            with mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(target)}, clear=False):
                self.assertTrue(summary.append_step_summary('## Hello\n'))
            self.assertEqual(target.read_text(encoding='utf-8'), '## Hello\n')
        with mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': ''}, clear=False):
            self.assertFalse(summary.append_step_summary('## Ignored\n'))

    def test_write_review_includes_install_links_when_config_provided(self):
        from studio import ci
        cand = SimpleNamespace(
            digest='b' * 64,
            data={
                'id': '99-1',
                'version': '0.2.0',
                'build_number': 7,
                'source_sha': 'c' * 40,
                'repository': 'TheHypertextStudio/demo',
            },
        )
        cfg = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.apps.docket',
            'internal_testing_url': 'https://play.google.com/apps/internaltest/470999',
        }])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ci, 'api', return_value=[]):
            ci.write_review(cand, tmp, config=cfg)
            text = (Path(tmp) / 'review.md').read_text(encoding='utf-8')
        self.assertIn('### Install and testing links', text)
        self.assertIn('https://play.google.com/apps/internaltest/470999', text)
        self.assertIn('https://play.google.com/apps/testing/studio.hypertext.apps.docket', text)


if __name__ == '__main__':
    unittest.main()
