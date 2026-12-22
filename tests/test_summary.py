import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

from studio import ci, config, play, store, summary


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


class AutopopulationTests(unittest.TestCase):
    def test_testflight_public_link_prefers_enabled_external_group(self):
        fake_client = mock.Mock()
        fake_client.request.return_value = {
            'data': [
                {'attributes': {'isInternalGroup': True, 'publicLinkEnabled': True, 'publicLink': 'https://testflight.apple.com/join/Internal1'}},
                {'attributes': {'isInternalGroup': False, 'publicLinkEnabled': False, 'publicLink': 'https://testflight.apple.com/join/Disabled1'}},
                {'attributes': {'isInternalGroup': False, 'publicLinkEnabled': True, 'publicLink': 'https://testflight.apple.com/join/External1'}},
            ]
        }
        link = store.testflight_public_link({'app_store_id': '1234567890'}, client=fake_client)
        self.assertEqual(link, 'https://testflight.apple.com/join/External1')
        fake_client.request.assert_called_once_with('GET', '/v1/apps/1234567890/betaGroups?limit=200')

    def test_testflight_public_link_returns_none_on_error(self):
        fake_client = mock.Mock()
        fake_client.request.side_effect = RuntimeError('boom')
        self.assertIsNone(store.testflight_public_link({'app_store_id': '1234567890'}, client=fake_client))
        self.assertIsNone(store.testflight_public_link({}, client=fake_client))

    def test_play_internal_app_sharing_returns_download_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / 'app.aab'
            bundle.write_bytes(b'bundle-bytes')
            fake_client = mock.Mock()
            fake_client.request.return_value = {'downloadUrl': 'https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket&ah=abc'}
            url = play.upload_internal_app_sharing(
                {'application_id': 'studio.hypertext.apps.docket'},
                bundle,
                client=fake_client,
            )
            self.assertEqual(url, 'https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket&ah=abc')
            fake_client.request.assert_called_once_with(
                'POST',
                '/androidpublisher/v3/applications/internalappsharing/studio.hypertext.apps.docket/artifacts/bundle',
                upload=b'bundle-bytes',
            )


class SummaryRenderingTests(unittest.TestCase):
    def _candidate(self, *, cid='123-1', version='0.1.0', build_number=42, artifacts=None, path=None):
        return SimpleNamespace(
            digest='a' * 64,
            path=path,
            data={
                'id': cid,
                'version': version,
                'build_number': build_number,
                'repository': 'TheHypertextStudio/demo',
                'artifacts': artifacts or [],
            },
        )

    def test_play_candidate_autopopulated_sharing_and_direct_apk_table(self):
        cand = self._candidate(
            artifacts=[{'component': 'app', 'channel': 'sideload', 'path': 'app/app-0.1.0.apk'}],
        )
        cfg = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.apps.docket',
            'sideload_variant': 'plainRelease',
        }])
        md = summary.render_summary(
            cfg,
            stage='candidate',
            candidate=cand,
            discovered_links={
                'app': {'internal_app_sharing_url': 'https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket&ah=xyz'},
            },
        )
        self.assertIn('| Component | Link | Channel |', md)
        self.assertIn('[Download build](https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket&ah=xyz)', md)
        self.assertIn('[Download APK](https://github.com/TheHypertextStudio/demo/releases/download/component-ready-123-1/app-0.1.0.apk)', md)
        self.assertNotIn(summary.INTERNAL_TESTING_NOTE, md)

    def test_play_candidate_shows_optional_note_only_when_no_direct_link(self):
        cand = self._candidate()
        cfg = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.apps.docket',
        }])
        md = summary.render_summary(cfg, stage='candidate', candidate=cand)
        self.assertIn('https://play.google.com/apps/testing/studio.hypertext.apps.docket', md)
        self.assertIn(summary.INTERNAL_TESTING_NOTE, md)

    def test_play_hold_and_tracks_snake_case_and_promote(self):
        cand = self._candidate(
            artifacts=[{'component': 'app', 'channel': 'sideload', 'path': 'app/app-0.1.0.apk'}],
        )
        held = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.curfew',
            'sideload_variant': 'plainRelease',
            'hold': True,
        }])
        md_held = summary.render_summary(held, stage='candidate', candidate=cand)
        self.assertIn('Download APK', md_held)
        self.assertIn('held from Play', md_held)
        self.assertNotIn('play.google.com', md_held)

        live = _Cfg([{'id': 'app', 'distribution': 'play', 'application_id': 'studio.hypertext.apps.docket'}])
        md_alpha = summary.render_summary(live, stage='promote', candidate=cand, play_track='alpha', result={'state': 'completed'})
        self.assertIn('[Join closed testing](https://play.google.com/apps/testing/studio.hypertext.apps.docket)', md_alpha)
        md_prod = summary.render_summary(live, stage='promote', candidate=cand, play_track='production', result={'state': 'completed'})
        self.assertIn('[Open on Google Play](https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket)', md_prod)
        md_tracks = summary.render_summary(
            live,
            stage='tracks',
            tracks={'components': {'app': {'tracks': [{'track': 'internal', 'releases': [{'version_codes': [58001]}]}]}}},
        )
        self.assertIn('internal: 58001', md_tracks)
        self.assertIn(summary.INTERNAL_TESTING_NOTE, md_tracks)
        self.assertNotIn('play.google.com/apps/testing/', md_tracks)
        self.assertNotIn('play.google.com/store/apps/details', md_tracks)

        md_tracks_prod = summary.render_summary(
            live,
            stage='tracks',
            tracks={'components': {'app': {'tracks': [
                {'track': 'alpha', 'releases': [{'version_codes': [58001]}]},
                {'track': 'production', 'releases': [{'version_codes': [57001]}]},
            ]}}},
        )
        self.assertIn('[Join closed testing](https://play.google.com/apps/testing/studio.hypertext.apps.docket)', md_tracks_prod)
        self.assertIn('[Open on Google Play](https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket)', md_tracks_prod)
        self.assertNotIn(summary.INTERNAL_TESTING_NOTE, md_tracks_prod)

    def test_app_store_autopopulated_direct_worker_and_packages(self):
        cand = self._candidate()
        cfg = _Cfg(
            [
                {'id': 'ios', 'distribution': 'app-store', 'app_store_id': '987654321'},
                {'id': 'mac', 'distribution': 'direct'},
                {'id': 'api', 'distribution': 'workers', 'health_url': 'https://api.example.com/health'},
                {'id': 'ts', 'distribution': 'npm'},
                {'id': 'kt', 'distribution': 'maven'},
            ],
            release={'macos': {'sparkle': {'feed_url': 'https://example.com/appcast.xml'}}},
        )
        md_cand = summary.render_summary(
            cfg,
            stage='candidate',
            candidate=cand,
            discovered_links={'ios': {'testflight_url': 'https://testflight.apple.com/join/AutoLink1'}},
        )
        self.assertIn('[Join TestFlight](https://testflight.apple.com/join/AutoLink1)', md_cand)
        self.assertNotIn('appstoreconnect.apple.com', md_cand)
        self.assertIn('[Download candidate](https://github.com/TheHypertextStudio/demo/releases/tag/component-ready-123-1)', md_cand)
        self.assertIn('[Check service](https://api.example.com/health)', md_cand)
        self.assertIn('[Browse packages](https://github.com/orgs/TheHypertextStudio/packages?repo_name=demo)', md_cand)

        md_prod = summary.render_summary(cfg, stage='promote', candidate=cand, result={'state': 'completed'})
        self.assertIn('[Open on App Store](https://apps.apple.com/app/id987654321)', md_prod)
        self.assertIn('[Download release](https://github.com/TheHypertextStudio/demo/releases/tag/v0.1.0)', md_prod)
        self.assertIn('[Open update feed](https://example.com/appcast.xml)', md_prod)

    def test_discovered_links_round_trip_and_step_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary.save_discovered_links(tmp, {'app': {'internal_app_sharing_url': 'https://play.google.com/store/apps/details?id=a&ah=1'}})
            loaded = summary.load_discovered_links(tmp)
            self.assertEqual(loaded['app']['internal_app_sharing_url'], 'https://play.google.com/store/apps/details?id=a&ah=1')

            target = Path(tmp) / 'summary.md'
            with mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(target)}, clear=False):
                self.assertTrue(summary.append_step_summary('## Hello\n'))
            self.assertEqual(target.read_text(encoding='utf-8'), '## Hello\n')
        with mock.patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': ''}, clear=False):
            self.assertFalse(summary.append_step_summary('## Ignored\n'))

    def test_write_review_includes_discovered_links(self):
        cand = SimpleNamespace(
            digest='b' * 64,
            path=None,
            data={
                'id': '99-1',
                'version': '0.2.0',
                'build_number': 7,
                'source_sha': 'c' * 40,
                'repository': 'TheHypertextStudio/demo',
                'artifacts': [],
            },
        )
        cfg = _Cfg([{
            'id': 'app',
            'distribution': 'play',
            'application_id': 'studio.hypertext.apps.docket',
        }])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ci, 'api', return_value=[]):
            ci.write_review(
                cand,
                tmp,
                config=cfg,
                discovered_links={'app': {'internal_app_sharing_url': 'https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket&ah=9'}},
            )
            text = (Path(tmp) / 'review.md').read_text(encoding='utf-8')
        self.assertIn('### Install and test', text)
        self.assertIn('[Download build](https://play.google.com/store/apps/details?id=studio.hypertext.apps.docket&ah=9)', text)

    def test_the_production_record_stays_off_the_public_releases_page_and_still_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = SimpleNamespace(digest='b' * 64, path=Path(tmp) / 'candidate.json', data={
                'id': '99-1', 'version': '0.2.0', 'build_number': 7, 'source_sha': 'c' * 40,
                'repository': 'TheHypertextStudio/demo', 'artifacts': []})
            config = mock.MagicMock(product='demo')
            config.__getitem__.side_effect = {'repository': 'TheHypertextStudio/demo', 'release': {}}.__getitem__
            journal = SimpleNamespace(path=Path(tmp) / 'journal.json',
                                      data={'operations': {'app:direct': {'state': 'completed'}}})
            with mock.patch.object(ci, 'api', return_value=[]), mock.patch.object(ci, 'execute') as execute:
                record = ci._publish_record(config, candidate, journal)
            self.assertIn('--draft', execute.call_args_list[0].args[0])
            release = {'tag_name': 'production-99-1', 'draft': True, 'published_at': None, 'body': json.dumps(record),
                       'created_at': '2026-12-22T00:00:00Z', 'target_commitish': 'c' * 40}
            following = SimpleNamespace(digest='d' * 64, path=None, data={**candidate.data, 'id': '100-1', 'source_sha': 'e' * 40})
            with mock.patch.object(ci, 'api', return_value=[release]):
                ci.write_review(following, tmp)
            self.assertIn(f"compare/{'c' * 40}...{'e' * 40}", (Path(tmp) / 'review.md').read_text())


if __name__ == '__main__':
    unittest.main()
