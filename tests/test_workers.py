import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import workers
from studio.config import load_config
from studio.lifecycle import run

PRODUCT = '''schema: 1
product: curfew
repository: TheHypertextStudio/curfew
owner_repository: TheHypertextStudio/curfew
components:
  - id: license
    kind: cloudflare-worker
    path: web/worker
    distribution: workers
    health_url: https://license.example.app/health
  - id: website
    kind: static-site
    path: landing
    distribution: workers
    deploy:
      config: hosting/cloudflare.config.ts
release: {}
'''


def tool(name):
    return f'/tools/{name}'


@patch('studio.workers.tool_path', tool)
class WorkerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        (self.root / 'web/worker').mkdir(parents=True)
        (self.root / 'web/worker/cloudflare.config.ts').write_text('export default {}\n')
        (self.root / 'web/worker/package.json').write_text(json.dumps({'scripts': {'test': 'vitest run'}}))
        (self.root / 'landing/hosting').mkdir(parents=True)
        (self.root / 'landing/hosting/cloudflare.config.ts').write_text('export default {}\n')
        (self.root / 'landing/hosting/wrangler.config.ts').write_text('export default {}\n')
        (self.root / 'landing/package.json').write_text(json.dumps({'scripts': {'build': 'astro build'}}))
        (self.root / 'studio.yaml').write_text(PRODUCT)
        self.config = load_config(self.root / 'studio.yaml')
        self.license, self.website = self.config.components

    def test_the_worker_configuration_is_found_by_its_native_name(self):
        self.assertEqual(workers.config_path(self.root, self.license), self.root / 'web/worker/cloudflare.config.ts')
        self.assertEqual(workers.config_path(self.root, self.website), self.root / 'landing/hosting/cloudflare.config.ts')
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{}')
        self.assertEqual(workers.flavor(workers.config_path(self.root, self.license)), 'wrangler')

    def test_a_worker_without_a_build_script_builds_from_its_configuration(self):
        steps = workers.build_steps(self.root, self.license, 'staging')
        self.assertEqual(steps, [(['/tools/cf', 'build', '--mode', 'staging'], self.root / 'web/worker')])

    def test_a_site_builds_its_assets_before_the_worker_output(self):
        steps = workers.build_steps(self.root, self.website, 'production')
        self.assertEqual(steps, [(['pnpm', 'run', 'build'], self.root / 'landing'),
                                 (['/tools/cf', 'build', '--mode', 'production'], self.root / 'landing/hosting')])

    def test_wrangler_configurations_build_a_bundle_per_environment(self):
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.toml').write_text('name = "license"\n')
        (command, cwd), = workers.build_steps(self.root, self.license, 'production')
        self.assertEqual(command, ['/tools/wrangler', 'deploy', '--dry-run', '--config', 'wrangler.toml',
                                   '--outdir', '.studio/worker/production', '--env', 'production'])
        self.assertEqual(workers.output_directory(self.root, self.license, 'production'), self.root / 'web/worker/.studio/worker/production')

    def test_wrangler_settings_read_jsonc_without_mistaking_urls_for_comments(self):
        config = self.root / 'web/worker/wrangler.jsonc'
        config.write_text('{\n  // The site ships only static files.\n  "name": "site", /* inline */\n'
                          '  "vars": {"ORIGIN": "https://example.app/*"},\n  "assets": {"directory": "./dist",},\n}\n')
        self.assertEqual(workers.settings(config), {'name': 'site', 'vars': {'ORIGIN': 'https://example.app/*'},
                                                    'assets': {'directory': './dist'}})
        toml = self.root / 'web/worker/wrangler.toml'
        toml.write_text('name = "site"\nmain = "src/index.ts"\n[assets]\ndirectory = "public"\n')
        self.assertEqual(workers.settings(toml)['assets'], {'directory': 'public'})
        self.assertEqual(workers.settings(self.root / 'landing/hosting/wrangler.config.ts'), {})

    def test_an_assets_only_worker_carries_its_assets_and_deploys_them(self):
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{"name": "site", "assets": {"directory": "./dist"}}')
        (self.root / 'web/worker/dist/docs').mkdir(parents=True)
        (self.root / 'web/worker/dist/index.html').write_text('<h1>hi</h1>')
        (self.root / 'web/worker/dist/docs/a.html').write_text('a')
        workers.stage_assets(self.root, self.license, 'production')
        output = workers.output_directory(self.root, self.license, 'production')
        self.assertEqual((output / 'assets/index.html').read_text(), '<h1>hi</h1>')
        self.assertTrue((output / 'assets/docs/a.html').is_file())
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            (staged / 'assets').mkdir()
            config = staged / 'wrangler.jsonc'
            config.write_text('{}')
            calls = []
            with patch('studio.workers.probe'):
                workers.deploy(self.license, staged, 'production', 'wrangler', source_sha='a' * 40, config=config,
                               runner=lambda command, **kwargs: calls.append(command))
        self.assertEqual(calls, [['/tools/wrangler', 'deploy', '--config', str(config), '--env', 'production', '--assets', 'assets']])

    def test_the_candidate_packs_an_assets_only_workers_files(self):
        import zipfile
        from studio import ci
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{"name": "site", "assets": {"directory": "./dist"}}')
        (self.root / 'web/worker/dist').mkdir()
        (self.root / 'web/worker/dist/index.html').write_text('<h1>hi</h1>')
        output = self.root / 'candidate'
        (output / 'license').mkdir(parents=True)
        def build(command, cwd=None, **keywords):
            workers.output_directory(self.root, self.license, command[command.index('--env') + 1]).mkdir(parents=True, exist_ok=True)
        with patch('studio.ci.execute', build):
            entries = ci._worker_candidate(self.config, self.license, output / 'license', output, 'a' * 40)
        with zipfile.ZipFile(output / entries[-1]['path']) as archive:
            self.assertIn('assets/index.html', archive.namelist())

    def test_a_worker_with_code_stages_no_assets_copy(self):
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{"main": "src/index.ts", "assets": {"directory": "./dist"}}')
        (self.root / 'web/worker/dist').mkdir()
        workers.stage_assets(self.root, self.license, 'production')
        self.assertFalse((workers.output_directory(self.root, self.license, 'production') / 'assets').exists())

    def test_a_worker_that_ships_nowhere_bundles_its_configuration_as_written(self):
        # Without a distribution no engine deploy reads a staging or production environment,
        # so the lane only proves the Worker bundles.
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{"name": "portal"}')
        portal = {key: value for key, value in self.license.items() if key != 'distribution'}
        (command, _), = workers.build_steps(self.root, portal, 'staging')
        self.assertEqual(command, ['/tools/wrangler', 'deploy', '--dry-run', '--config', 'wrangler.jsonc',
                                   '--outdir', '.studio/worker/staging'])

    def test_the_lane_build_needs_no_product_build_script(self):
        calls = []
        run(self.config, 'build', component='license', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
        self.assertEqual(calls, [(['/tools/cf', 'build', '--mode', 'staging'], self.root / 'web/worker')])

    def test_prebuilt_output_deploys_without_rebuilding_and_probes_production(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            (staged / '.cloudflare/output/v0/workers/default/bundle').mkdir(parents=True)
            calls = []
            with patch('studio.workers.probe') as probe:
                result = workers.deploy(self.license, staged, 'production', 'cf', source_sha='a' * 40,
                                        runner=lambda command, **kwargs: calls.append((command, kwargs.get('cwd'))))
            self.assertEqual(calls, [(['/tools/cf', 'deploy', '--prebuilt', '--mode', 'production', '--provision=false',
                                       '--message', 'source ' + 'a' * 40], staged)])
            probe.assert_called_once_with('https://license.example.app/health')
            self.assertEqual(result['state'], 'completed')
            with patch('studio.workers.probe') as probe:
                workers.deploy(self.license, staged, 'staging', 'cf', source_sha='a' * 40, runner=lambda *a, **k: None)
            probe.assert_not_called()

    def test_update_files_join_the_hosts_static_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            assets = staged / '.cloudflare/output/v0/workers/default/assets'
            assets.mkdir(parents=True)
            feed = staged / 'appcast.xml'
            feed.write_text('<rss/>')
            workers.add_assets(staged, {'appcast.xml': feed})
            self.assertEqual((assets / 'appcast.xml').read_text(), '<rss/>')
            with self.assertRaisesRegex(ValueError, 'inside'):
                workers.add_assets(staged, {'../escape.xml': feed})
            (assets.parent / 'assets').rename(assets.parent / 'gone')
            with self.assertRaisesRegex(ValueError, 'static assets'):
                workers.add_assets(staged, {'appcast.xml': feed})


class WorkerPromotionTests(unittest.TestCase):
    def test_the_update_host_ships_the_feed_only_to_production(self):
        from studio.ci import pack_tree, promote_component
        from studio.config import Config
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            built = root / 'built/.cloudflare/output/v0/workers/default/assets'
            built.mkdir(parents=True)
            (built / 'index.html').write_text('site')
            (root / 'candidate/website').mkdir(parents=True)
            (root / 'candidate/app/direct').mkdir(parents=True)
            (root / 'candidate/app/direct/appcast.xml').write_text('<rss/>')
            artifacts = [{'component': 'app', 'channel': 'direct', 'path': 'app/direct/appcast.xml'}]
            for environment in ('staging', 'production'):
                pack_tree(root / 'built/.cloudflare/output', root / f'candidate/website/{environment}.zip')
                artifacts.append({'component': 'website', 'channel': environment, 'path': f'website/{environment}.zip',
                                  'flavor': 'cf', 'source_sha': 'a' * 40})

            class Candidate:
                path = root / 'candidate/candidate.json'
                data = {'artifacts': artifacts}

            config = Config(root, {'product': 'curfew', 'components': [], 'release': {'macos': {'sparkle': {
                'feed_url': 'https://thecurfew.app/appcast.xml', 'host': 'website'}}}})
            website = {'id': 'website', 'kind': 'static-site', 'path': 'landing', 'distribution': 'workers'}
            seen = {}

            def deploy(component, staged, environment, kind, **kwargs):
                assets = Path(staged) / '.cloudflare/output/v0/workers/default/assets'
                seen[environment] = sorted(path.name for path in assets.iterdir())
                return {'state': 'completed'}

            with patch('studio.ci.workers.deploy', deploy):
                promote_component(config, Candidate, website, 'staging')
                promote_component(config, Candidate, website, 'production')
            self.assertEqual(seen, {'staging': ['index.html'], 'production': ['appcast.xml', 'index.html']})

if __name__ == '__main__':
    unittest.main()
