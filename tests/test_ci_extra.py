import json
import unittest
from unittest import mock

from studio import ci, store
from studio.versioning import next_version


class GitHub:
    """Fake GitHub routes: build tags, release records and the tag a candidate creates."""

    def __init__(self, tags=(), releases=()):
        self.tags = [{'ref': f'refs/tags/build/{name}'} for name in tags]
        self.releases = list(releases)
        self.created = []

    def __call__(self, route, *, method=None, payload=None):
        if method == 'POST':
            self.created.append((route, payload))
            return {}
        page = int(route.rsplit('page=', 1)[1])
        items = self.tags if '/matching-refs/' in route else self.releases
        return items[(page - 1) * 100:page * 100]


def record(tag, number):
    return {'tag_name': tag, 'body': json.dumps({'build_number': number})}


class Config(dict):
    def __init__(self, components):
        super().__init__(repository='Studio/app')
        self.components = list(components)


MAC = {'id': 'mac', 'kind': 'macos', 'distribution': 'direct'}
STORE = {'id': 'ios', 'kind': 'ios', 'distribution': 'app-store', 'app_store_id': '123'}


class AppStore:
    def __init__(self, pages):
        self.pages = pages
        self.paths = []

    def request(self, method, path, data=None):
        self.paths.append(path)
        return self.pages[len(self.paths) - 1]


class PolicyTests(unittest.TestCase):
    def test_every_push_has_a_candidate_version(self):
        self.assertEqual(next_version('1.2.3',['chore(dx): Adopt the shared lifecycle']), '1.2.4')


class BuildNumberTests(unittest.TestCase):
    def claim(self, github, *components, store_client=None):
        with mock.patch.object(ci, 'api', github):
            return ci.claim_build_number(Config(components), 'a' * 40, store_client=store_client)

    def test_the_first_candidate_takes_build_one_and_tags_it(self):
        github = GitHub()
        self.assertEqual(self.claim(github, MAC), 1)
        self.assertEqual(github.created, [('repos/Studio/app/git/refs', {'ref': 'refs/tags/build/1', 'sha': 'a' * 40})])

    def test_claim_with_version_creates_annotated_tag(self):
        created = []

        def api(route, method=None, payload=None):
            if method == 'POST':
                created.append((route, payload))
                if route.endswith('/git/tags'):
                    return {'sha': 'b' * 40}
                return {}
            return []

        with mock.patch.object(ci, 'api', api):
            number = ci.claim_build_number(Config((MAC,)), 'a' * 40, version='0.1.0')
        self.assertEqual(number, 1)
        self.assertEqual(
            created,
            [
                ('repos/Studio/app/git/tags', {'tag': 'build/1', 'message': 'studio-version: 0.1.0\n', 'object': 'a' * 40, 'type': 'commit'}),
                ('repos/Studio/app/git/refs', {'ref': 'refs/tags/build/1', 'sha': 'b' * 40}),
            ],
        )

    def test_the_next_candidate_takes_one_above_every_claimed_build(self):
        self.assertEqual(self.claim(GitHub(tags=['3', '12', '7']), MAC), 13)

    def test_older_promotion_and_production_records_keep_numbers_rising(self):
        github = GitHub(tags=['4'], releases=[record('production-1-1', 58001), record('promotion-2-1', 60001),
                                               record('component-ready-3-1', 90001)])
        self.assertEqual(self.claim(github, MAC), 60002)

    def test_unreadable_records_and_tags_are_ignored(self):
        github = GitHub(tags=['next'], releases=[{'tag_name': 'production-1-1', 'body': 'not json'},
                                                  {'tag_name': 'production-2-1', 'body': json.dumps({'build_number': '9'})}])
        self.assertEqual(self.claim(github, MAC), 1)

    def test_every_page_of_tags_counts(self):
        self.assertEqual(self.claim(GitHub(tags=[str(n) for n in range(1, 251)]), MAC), 251)

    def test_a_rerun_after_a_claim_takes_the_next_number(self):
        github = GitHub(tags=['5'])
        first = self.claim(github, MAC)
        github.tags.append({'ref': f'refs/tags/build/{first}'})
        self.assertEqual((first, self.claim(github, MAC)), (6, 7))

    def test_app_store_builds_count_across_pages(self):
        client = AppStore([
            {'data': [{'attributes': {'version': '41'}}, {'attributes': {'version': 'beta'}}],
             'links': {'next': 'https://api.appstoreconnect.apple.com/v1/builds?cursor=2'}},
            {'data': [{'attributes': {'version': '300001'}}], 'links': {}},
        ])
        self.assertEqual(self.claim(GitHub(tags=['2']), STORE, store_client=client), 300002)
        self.assertIn('filter%5Bapp%5D=123', client.paths[0])
        self.assertEqual(client.paths[1], '/v1/builds?cursor=2')

    def test_a_held_store_app_is_not_asked(self):
        client = AppStore([])
        self.assertEqual(self.claim(GitHub(), {**STORE, 'hold': True}, store_client=client), 1)
        self.assertEqual(client.paths, [])

    def test_a_refused_store_read_stops_the_candidate(self):
        client = mock.Mock()
        client.request.side_effect = store.StoreError('App Store Connect request failed (HTTP 401)')
        github = GitHub()
        with self.assertRaises(store.StoreError):
            self.claim(github, STORE, store_client=client)
        self.assertEqual(github.created, [])
