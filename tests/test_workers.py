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
        # The real reader needs the installed Cloudflare CLI; its own test covers it.
        self.settings = {}
        reader = patch('studio.workers._text_bindings', lambda config, environment: self.settings.get(environment, {}))
        reader.start()
        self.addCleanup(reader.stop)

    def test_the_worker_configuration_is_found_by_its_native_name(self):
        self.assertEqual(workers.config_path(self.root, self.license), self.root / 'web/worker/cloudflare.config.ts')
        self.assertEqual(workers.config_path(self.root, self.website), self.root / 'landing/hosting/cloudflare.config.ts')
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{}')
        self.assertEqual(workers.flavor(workers.config_path(self.root, self.license)), 'wrangler')

    def test_a_worker_without_a_build_script_builds_from_its_configuration(self):
        steps = workers.build_steps(self.root, self.license, 'staging')
        self.assertEqual(steps, [(['env', 'STUDIO_ENVIRONMENT=staging', '/tools/cf', 'build', '--mode', 'staging'],
                                  self.root / 'web/worker')])

    def test_a_site_builds_its_assets_before_the_worker_output(self):
        steps = workers.build_steps(self.root, self.website, 'production')
        self.assertEqual(steps, [(['env', 'STUDIO_ENVIRONMENT=production', 'pnpm', 'run', 'build'], self.root / 'landing'),
                                 (['env', 'STUDIO_ENVIRONMENT=production', '/tools/cf', 'build', '--mode', 'production'],
                                  self.root / 'landing/hosting')])

    def test_wrangler_configurations_build_a_bundle_per_environment(self):
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.toml').write_text('name = "license"\n')
        (command, cwd), = workers.build_steps(self.root, self.license, 'production')
        with patch.dict('os.environ', {'STUDIO_VERSION': '1.4.0', 'STUDIO_BUILD': '12'}):
            self.assertEqual(workers._build_facts(), ['--define', 'STUDIO_VERSION:"1.4.0"', '--define', 'STUDIO_BUILD:"12"'])
        self.assertEqual(command, ['env', 'STUDIO_ENVIRONMENT=production', '/tools/wrangler', 'deploy', '--dry-run',
                                   '--config', 'wrangler.toml', '--outdir', '.studio/worker/production', '--env', 'production'])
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

    def test_a_worker_with_code_carries_its_assets_and_ships_them_with_its_bundle(self):
        # OpenNext builds a Next.js app into a Worker script with a static assets directory beside it.
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text(
            '{"main": "worker.ts", "assets": {"directory": ".open-next/assets", "binding": "ASSETS"},'
            ' "env": {"production": {"name": "web-production"}}}')
        (self.root / 'web/worker/.open-next/assets/_next').mkdir(parents=True)
        (self.root / 'web/worker/.open-next/assets/_next/app.js').write_text('app')
        workers.stage_assets(self.root, self.license, 'production')
        output = workers.output_directory(self.root, self.license, 'production')
        self.assertEqual((output / 'assets/_next/app.js').read_text(), 'app')
        (output / 'worker.js').write_text('export default {}')
        calls = []
        with patch('studio.workers.probe'):
            workers.deploy(self.license, output, 'production', 'wrangler', source_sha='a' * 40,
                           config=self.root / 'web/worker/wrangler.jsonc', runner=lambda command, **kwargs: calls.append(command))
        self.assertEqual(calls, [['/tools/wrangler', 'deploy', 'worker.js', '--no-bundle', '--config',
                                  str(self.root / 'web/worker/wrangler.jsonc'), '--env', 'production', '--assets', 'assets',
                                  '--var', 'STUDIO_SOURCE_SHA:' + 'a' * 40]])

    def test_each_environment_builds_with_its_own_public_vars(self):
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/package.json').write_text(json.dumps({'scripts': {'build': 'next build'}}))
        (self.root / 'web/worker/wrangler.jsonc').write_text(json.dumps({
            'main': 'worker.ts', 'vars': {'APP_URL': 'https://top.example'},
            'env': {'staging': {'vars': {'APP_URL': 'https://staging.example', 'LIMITS': {'max': 2},
                                         'STUDIO_SOURCE_SHA': 'x', 'NODE_OPTIONS': '--inspect'}},
                    'production': {'vars': {'APP_URL': 'https://example.app'}}}}))
        (build, _), (bundle, _) = workers.build_steps(self.root, self.license, 'staging')
        self.assertEqual(build, ['env', 'APP_URL=https://staging.example', 'STUDIO_ENVIRONMENT=staging', 'pnpm', 'run', 'build'])
        self.assertEqual(bundle[:3], ['env', 'APP_URL=https://staging.example', 'STUDIO_ENVIRONMENT=staging'])
        (build, _), _ = workers.build_steps(self.root, self.license, 'production')
        self.assertEqual(build[:3], ['env', 'APP_URL=https://example.app', 'STUDIO_ENVIRONMENT=production'])

    def test_a_cf_build_sees_its_workers_plain_text_settings(self):
        self.settings = {'staging': {'APP_URL': 'https://staging.example', 'NODE_OPTIONS': '--inspect'},
                         'production': {'APP_URL': 'https://example.app'}}
        (build, _), (output, _) = workers.build_steps(self.root, self.website, 'staging')
        self.assertEqual(build, ['env', 'APP_URL=https://staging.example', 'STUDIO_ENVIRONMENT=staging', 'pnpm', 'run', 'build'])
        self.assertEqual(output[:3], ['env', 'APP_URL=https://staging.example', 'STUDIO_ENVIRONMENT=staging'])
        (build, _), _ = workers.build_steps(self.root, self.website, 'production')
        self.assertEqual(build[:3], ['env', 'APP_URL=https://example.app', 'STUDIO_ENVIRONMENT=production'])

    def _write_containers(self, environment, *containers):
        output = self.root / 'web/worker/.cloudflare/output/v1'
        (output / 'workers/default').mkdir(parents=True, exist_ok=True)
        (output / 'config.json').write_text(json.dumps({'settings': {'accountId': 'account-1'}}))
        (output / 'workers/default/worker.config.json').write_text(json.dumps({'name': f'api-{environment}'}))
        paths = []
        for container in containers:
            paths.append(output / 'containers' / container['name'] / 'container.config.json')
            paths[-1].parent.mkdir(parents=True, exist_ok=True)
            paths[-1].write_text(json.dumps(container))
        return paths

    def test_the_candidate_pushes_the_images_cf_built_and_names_them_in_its_output(self):
        single, several = self._write_containers(
            'staging', {'name': 'server', 'maxInstances': 2, 'image': {'localReference': 'cloudflare-build/1/server:2'}},
            {'name': 'tasks', 'schedulingPolicy': 'durable-object',
             'images': {'small': {'localReference': 'cloudflare-build/1/tasks-small:2'}, 'large': {'reference': 'registry.example/large:1'}}})
        calls = []
        workers.push_built_images(self.root, self.license, 'staging', 'a' * 40, runner=lambda command, **kwargs: calls.append(
            (command, kwargs.get('env', {}).get('CLOUDFLARE_ACCOUNT_ID'))))
        server, small = 'api-staging-server:' + 'a' * 40, 'api-staging-tasks-small:' + 'a' * 40
        self.assertEqual(calls, [
            (['docker', 'tag', 'cloudflare-build/1/server:2', server], None),
            (['/tools/cf', 'containers', 'push', '--mode', 'staging', '--tag', server], 'account-1'),
            (['docker', 'tag', 'cloudflare-build/1/tasks-small:2', small], None),
            (['/tools/cf', 'containers', 'push', '--mode', 'staging', '--tag', small], 'account-1')])
        self.assertEqual(json.loads(single.read_text()), {
            'name': 'server', 'maxInstances': 2, 'image': {'reference': 'registry.cloudflare.com/account-1/' + server}})
        self.assertEqual(json.loads(several.read_text())['images'], {
            'small': {'reference': 'registry.cloudflare.com/account-1/' + small}, 'large': {'reference': 'registry.example/large:1'}})
        # Every image now sits in a registry, so nothing is left to push.
        workers.push_built_images(self.root, self.license, 'staging', 'b' * 40, runner=None)

    def test_a_cf_candidate_packs_the_pushed_images_not_the_local_ones(self):
        import zipfile
        from studio import ci
        output = self.root / 'candidate'
        (output / 'license').mkdir(parents=True)
        def execute(command, cwd=None, **keywords):
            if 'build' in command:
                environment = command[command.index('--mode') + 1]
                self._write_containers(environment, {'name': 'server', 'image': {'localReference': f'local:{environment}'}})
        with patch('studio.ci.execute', execute):
            entries = ci._worker_candidate(self.config, self.license, output / 'license', output, 'a' * 40)
        for entry, environment in zip(entries, workers.ENVIRONMENTS):
            with zipfile.ZipFile(output / entry['path']) as archive:
                name, = (name for name in archive.namelist() if name.endswith('container.config.json'))
                self.assertEqual(json.loads(archive.read(name))['image'],
                                 {'reference': f'registry.cloudflare.com/account-1/api-{environment}-server:' + 'a' * 40})

    def test_the_candidate_pushes_each_environments_container_image_and_pins_it(self):
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/cloudflare').mkdir()
        (self.root / 'web/worker/cloudflare/Dockerfile').write_text('FROM node:24-alpine\n')
        container = {'class_name': 'ApiContainer', 'image': './cloudflare/Dockerfile', 'image_build_context': './dist',
                     'max_instances': 2}
        (self.root / 'web/worker/wrangler.jsonc').write_text(json.dumps({
            'account_id': 'account-1', 'main': 'worker.mjs',
            'env': {'staging': {'name': 'api-staging', 'containers': [container]},
                    'production': {'name': 'api-production', 'containers': [container]}}}))
        calls = []
        images = {environment: workers.container_images(self.root, self.license, environment, 'a' * 40,
                                                        runner=lambda command, **kwargs: calls.append((command, kwargs.get('env', {}).get('CLOUDFLARE_ACCOUNT_ID'))))
                  for environment in ('staging', 'production')}
        tag = 'api-staging-apicontainer:' + 'a' * 40
        self.assertEqual(calls[:2], [
            (['docker', 'build', '--platform', 'linux/amd64', '--file', str(self.root / 'web/worker/cloudflare/Dockerfile'),
              '--tag', tag, str(self.root / 'web/worker/dist')], None),
            (['/tools/wrangler', 'containers', 'push', tag], 'account-1')])
        self.assertEqual(images['staging'], {'ApiContainer': 'registry.cloudflare.com/account-1/' + tag})
        reviewed = self.root / 'reviewed.jsonc'
        reviewed.write_text((self.root / 'web/worker/wrangler.jsonc').read_text())
        workers.pin_images(reviewed, images)
        pinned = workers.settings(reviewed)['env']
        self.assertEqual(pinned['production']['containers'],
                         [{'class_name': 'ApiContainer', 'image': 'registry.cloudflare.com/account-1/api-production-apicontainer:' + 'a' * 40,
                           'max_instances': 2}])
        # An image already in the registry ships as it is.
        (self.root / 'web/worker/wrangler.jsonc').write_text(json.dumps({
            'account_id': 'account-1', 'env': {'staging': {'containers': [{'class_name': 'ApiContainer', 'image': pinned['production']['containers'][0]['image']}]}}}))
        self.assertEqual(workers.container_images(self.root, self.license, 'staging', 'b' * 40, runner=None), {})

    def test_a_worker_that_ships_nowhere_bundles_its_configuration_as_written(self):
        # Without a distribution no engine deploy reads a staging or production environment,
        # so the lane only proves the Worker bundles.
        (self.root / 'web/worker/cloudflare.config.ts').unlink()
        (self.root / 'web/worker/wrangler.jsonc').write_text('{"name": "portal"}')
        portal = {key: value for key, value in self.license.items() if key != 'distribution'}
        (command, _), = workers.build_steps(self.root, portal, 'staging')
        self.assertEqual(command, ['env', 'STUDIO_ENVIRONMENT=staging', '/tools/wrangler', 'deploy', '--dry-run',
                                   '--config', 'wrangler.jsonc', '--outdir', '.studio/worker/staging'])

    def test_the_lane_build_needs_no_product_build_script(self):
        calls = []
        run(self.config, 'build', component='license', runner=lambda argv, cwd: calls.append((argv, cwd)) or 0)
        self.assertEqual(calls, [(['env', 'STUDIO_ENVIRONMENT=staging', '/tools/cf', 'build', '--mode', 'staging'],
                                  self.root / 'web/worker')])

    def test_prebuilt_output_deploys_without_rebuilding_and_probes_production(self):
        with tempfile.TemporaryDirectory() as directory:
            staged = Path(directory)
            (staged / '.cloudflare/output/v1/workers/default/bundle').mkdir(parents=True)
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
            assets = staged / '.cloudflare/output/v1/workers/default/assets'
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


DATABASE = 'e183e66c-dcd1-4219-ab05-f78b9e952ef3'


@patch('studio.workers.tool_path', tool)
class WorkerReleaseTests(unittest.TestCase):
    """Secrets, D1 migrations and maintenance around a prebuilt Worker deployment."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temporary = Path(directory.name)
        self.staged = self.temporary / 'staged'
        output = self.staged / '.cloudflare/output/v1'
        (output / 'workers/default/bundle').mkdir(parents=True)
        (output / 'config.json').write_text(json.dumps({'producer': {'name': 'wrangler', 'version': '4.173.1'},
                                                     'settings': {'accountId': 'account-1'},
                                                     'buildContext': {'mode': 'production'}}))
        self.worker = {'name': 'sync', 'env': {
            'MIGRATION_MAINTENANCE': {'type': 'text', 'value': 'false'},
            'DB': {'type': 'd1', 'name': 'sync-db', 'id': DATABASE}}}
        self.write_worker()
        self.migrations = self.temporary / 'migrations'
        self.migrations.mkdir()
        (self.migrations / '0001_init.sql').write_text('CREATE TABLE t (id INTEGER);')
        self.component = {'id': 'coordinator', 'kind': 'cloudflare-worker', 'path': '.', 'distribution': 'workers',
                          'health_url': 'https://sync.example.app/health',
                          'migrations': {'type': 'd1', 'binding': 'DB', 'directory': 'drizzle', 'maintenance': 'MIGRATION_MAINTENANCE'}}
        self.calls = []
        self.pending = [{'Name': '0001_init.sql'}]
        self.database_name = 'sync-db'

    def write_worker(self):
        (self.staged / '.cloudflare/output/v1/workers/default/worker.config.json').write_text(json.dumps(self.worker))

    def runner(self, command, cwd=None, capture=False, env=None):
        maintenance = None
        if command[1] == 'deploy':
            worker = json.loads((Path(cwd) / '.cloudflare/output/v1/workers/default/worker.config.json').read_text())
            maintenance = worker['env']['MIGRATION_MAINTENANCE']['value']
        self.calls.append((command, (env or {}).get('CLOUDFLARE_ACCOUNT_ID'), maintenance))
        if command[1:3] == ['d1', 'get']:
            return json.dumps({'uuid': DATABASE, 'name': self.database_name})
        if command[1:4] == ['d1', 'migrations', 'list']:
            return json.dumps(self.pending)
        return '' if capture else None

    def deploy(self, environment='production', component=None):
        with patch('studio.workers.probe'):
            return workers.deploy(component or self.component, self.staged, environment, 'cf', source_sha='a' * 40,
                                  migrations=self.migrations, runner=self.runner)

    def test_pending_migrations_apply_inside_a_maintenance_window(self):
        self.deploy()
        steps = [(command[1:4], account, maintenance) for command, account, maintenance in self.calls]
        self.assertEqual(steps, [
            (['d1', 'get', DATABASE], 'account-1', None),
            (['d1', 'migrations', 'list'], 'account-1', None),
            (['deploy', '--prebuilt', '--mode'], None, 'true'),
            (['d1', 'migrations', 'apply'], 'account-1', None),
            # The reviewed output itself ships last, so production always ends outside maintenance.
            (['deploy', '--prebuilt', '--mode'], None, 'false')])
        self.assertEqual(self.calls[3][0], ['/tools/cf', 'd1', 'migrations', 'apply', DATABASE, '--dir', str(self.migrations)])
        self.assertEqual(json.loads((self.staged / '.cloudflare/output/v1/workers/default/worker.config.json').read_text()), self.worker)

    def test_a_database_with_nothing_pending_deploys_once_without_maintenance(self):
        self.pending = []
        self.deploy()
        self.assertEqual([command[1] for command, _, _ in self.calls], ['d1', 'd1', 'deploy'])
        self.assertEqual(self.calls[-1][2], 'false')

    def test_migrations_without_maintenance_still_apply_before_the_deployment(self):
        component = {**self.component, 'migrations': {key: value for key, value in self.component['migrations'].items() if key != 'maintenance'}}
        self.deploy(component=component)
        self.assertEqual([command[1:3] for command, _, _ in self.calls],
                         [['d1', 'get'], ['d1', 'migrations'], ['d1', 'migrations'], ['deploy', '--prebuilt']])

    def test_a_database_that_is_not_the_bound_one_stops_before_any_change(self):
        self.database_name = 'someone-else'
        with self.assertRaisesRegex(ValueError, 'sync-db'):
            self.deploy()
        self.assertEqual([command[1:3] for command, _, _ in self.calls], [['d1', 'get']])

    def test_the_reviewed_output_must_bind_maintenance_off_and_the_database(self):
        self.worker['env']['MIGRATION_MAINTENANCE']['value'] = 'true'
        self.write_worker()
        with self.assertRaisesRegex(ValueError, 'MIGRATION_MAINTENANCE'):
            self.deploy()
        self.worker['env']['MIGRATION_MAINTENANCE']['value'] = 'false'
        del self.worker['env']['DB']['id']
        self.write_worker()
        with self.assertRaisesRegex(ValueError, 'DB'):
            self.deploy()
        self.assertEqual(self.calls, [])

    def test_migrations_need_the_cloudflare_cli_output(self):
        with self.assertRaisesRegex(ValueError, 'cloudflare.config.ts'):
            workers.deploy(self.component, self.staged, 'production', 'wrangler', source_sha='a' * 40,
                           config=self.staged / 'wrangler.jsonc', migrations=self.migrations, runner=self.runner)

    def test_declared_secrets_upload_with_every_deployment(self):
        from studio.credentials import worker_secrets_path
        component = {**self.component, 'deploy': {'secret_names': {'production': ['STRIPE_SECRET_KEY']}}}
        with patch.dict('os.environ', {'RUNNER_TEMP': str(self.temporary)}):
            with self.assertRaisesRegex(ValueError, 'secrets'):
                self.deploy(component=component)
            secrets = worker_secrets_path('coordinator')
            secrets.parent.mkdir(parents=True)
            secrets.write_text(json.dumps({'STRIPE_SECRET_KEY': 'sk'}))
            self.deploy(component=component)
            deploys = [command for command, _, _ in self.calls if command[1] == 'deploy']
            self.assertTrue(all(command[-2:] == ['--secrets-file', str(secrets)] for command in deploys))
            # Staging declares no secrets, so it uploads none.
            self.calls.clear()
            self.deploy('staging', component=component)
            self.assertNotIn('--secrets-file', [part for command, _, _ in self.calls for part in command])

    def test_the_candidate_carries_the_reviewed_migrations(self):
        import zipfile
        from studio import ci
        from studio.config import Config
        root = self.temporary / 'product'
        (root / 'drizzle').mkdir(parents=True)
        (root / 'drizzle/0001_init.sql').write_text('CREATE TABLE t (id INTEGER);')
        (root / 'cloudflare.config.ts').write_text('export default {}\n')
        output = self.temporary / 'candidate'
        (output / 'coordinator').mkdir(parents=True)

        def build(command, cwd=None, **keywords):
            target = Path(cwd) / '.cloudflare/output/v1'
            target.mkdir(parents=True, exist_ok=True)
            (target / 'config.json').write_text('{}')
        with patch('studio.ci.execute', build), patch('studio.workers._text_bindings', return_value={}):
            entries = ci._worker_candidate(Config(root, {}), self.component, output / 'coordinator', output, 'a' * 40)
        migrations, = [entry for entry in entries if entry['channel'] == 'migrations']
        with zipfile.ZipFile(output / migrations['path']) as archive:
            self.assertEqual(archive.namelist(), ['0001_init.sql'])


@patch('studio.workers.tool_path', tool)
class PostgresMigrationTests(unittest.TestCase):
    """A Worker backed by Postgres runs its reviewed migrator with its own secrets before it ships."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temporary = Path(directory.name)
        self.staged = self.temporary / 'staged'
        self.staged.mkdir()
        (self.staged / 'worker.mjs').write_text('export default {}')
        self.config = self.temporary / 'wrangler.jsonc'
        self.config.write_text('{}')
        self.migrations = self.temporary / 'migrations'
        self.migrations.mkdir()
        (self.migrations / 'migrate.mjs').write_text('')
        self.component = {'id': 'api', 'kind': 'cloudflare-worker', 'path': 'apps/api', 'distribution': 'workers',
                          'migrations': {'type': 'postgres', 'directory': 'dist/migrations'},
                          'deploy': {'secret_names': {'staging': ['DATABASE_URL'], 'production': ['DATABASE_URL']}}}
        self.calls = []

    def runner(self, command, cwd=None, capture=False, env=None):
        self.calls.append((command, cwd, (env or {}).get('DATABASE_URL')))

    def deploy(self):
        from studio.credentials import worker_secrets_path
        with patch.dict('os.environ', {'RUNNER_TEMP': str(self.temporary)}):
            secrets = worker_secrets_path('api')
            secrets.parent.mkdir(parents=True, exist_ok=True)
            secrets.write_text(json.dumps({'DATABASE_URL': 'postgres://staging'}))
            return workers.deploy(self.component, self.staged, 'staging', 'wrangler', source_sha='a' * 40,
                                  config=self.config, migrations=self.migrations, runner=self.runner), secrets

    def test_the_migrator_runs_with_the_workers_secrets_before_the_deployment(self):
        _, secrets = self.deploy()
        (migrate, cwd, database), (deploy, _, _) = self.calls
        self.assertEqual((migrate, cwd, database), (['node', 'migrate.mjs'], self.migrations, 'postgres://staging'))
        self.assertEqual(deploy[:3], ['/tools/wrangler', 'deploy', 'worker.mjs'])
        self.assertEqual(deploy[-2:], ['--secrets-file', str(secrets)])

    def test_a_candidate_without_its_migrator_ships_nothing(self):
        (self.migrations / 'migrate.mjs').unlink()
        with self.assertRaisesRegex(ValueError, 'migrate.mjs'):
            self.deploy()
        self.assertEqual(self.calls, [])

    def test_postgres_migrations_must_name_the_secrets_that_reach_the_database(self):
        from studio.config import ConfigError, _worker_migrations
        _worker_migrations(self.temporary, 'api', self.component)
        for change in ({'deploy': {'secret_names': {'production': ['DATABASE_URL']}}},
                       {'migrations': {'type': 'postgres', 'directory': 'dist', 'binding': 'DB'}}):
            with self.subTest(change=change), self.assertRaises(ConfigError):
                _worker_migrations(self.temporary, 'api', {**self.component, **change})


class WorkerPromotionTests(unittest.TestCase):
    def test_the_update_host_ships_the_feed_only_to_production(self):
        from studio.ci import pack_tree, promote_component
        from studio.config import Config
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            built = root / 'built/.cloudflare/output/v1/workers/default/assets'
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
                assets = Path(staged) / '.cloudflare/output/v1/workers/default/assets'
                seen[environment] = sorted(path.name for path in assets.iterdir())
                return {'state': 'completed'}

            with patch('studio.ci.workers.deploy', deploy):
                promote_component(config, Candidate, website, 'staging')
                promote_component(config, Candidate, website, 'production')
            self.assertEqual(seen, {'staging': ['index.html'], 'production': ['appcast.xml', 'index.html']})

    def test_promotion_hands_the_candidates_migrations_to_the_deployment(self):
        from studio.ci import pack_tree, promote_component
        from studio.config import Config
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'built/.cloudflare/output/v1').mkdir(parents=True)
            (root / 'built/.cloudflare/output/v1/config.json').write_text('{}')
            (root / 'drizzle').mkdir()
            (root / 'drizzle/0001_init.sql').write_text('CREATE TABLE t (id INTEGER);')
            (root / 'candidate/coordinator').mkdir(parents=True)
            pack_tree(root / 'built/.cloudflare/output', root / 'candidate/coordinator/production.zip')
            pack_tree(root / 'drizzle', root / 'candidate/coordinator/migrations.zip')
            artifacts = [{'component': 'coordinator', 'channel': 'production', 'path': 'coordinator/production.zip',
                          'flavor': 'cf', 'source_sha': 'a' * 40},
                         {'component': 'coordinator', 'channel': 'migrations', 'path': 'coordinator/migrations.zip'}]

            class Candidate:
                path = root / 'candidate/candidate.json'
                data = {'artifacts': artifacts}

            coordinator = {'id': 'coordinator', 'kind': 'cloudflare-worker', 'path': '.', 'distribution': 'workers',
                           'migrations': {'type': 'd1', 'binding': 'DB', 'directory': 'drizzle'}}
            seen = {}

            def deploy(component, staged, environment, kind, *, migrations=None, **kwargs):
                seen['migrations'] = sorted(path.name for path in Path(migrations).iterdir())
                return {'state': 'completed'}

            with patch('studio.ci.workers.deploy', deploy):
                promote_component(Config(root, {'product': 'sync', 'components': [], 'release': {}}), Candidate, coordinator, 'production')
            self.assertEqual(seen, {'migrations': ['0001_init.sql']})

if __name__ == '__main__':
    unittest.main()
