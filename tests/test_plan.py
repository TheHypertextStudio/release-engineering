import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from studio.config import load_config
from studio import toolchains
from studio.plan import _play_apps, outputs, plan, private

PRODUCT = '''schema: 1
product: logdate
repository: TheHypertextStudio/logdate-mobile
owner_repository: TheHypertextStudio/logdate-mobile
components:
  - id: android
    kind: gradle
    path: .
    distribution: play
    application_id: app.logdate
    emulator:
      api_levels: [34, 36]
  - id: server
    kind: cloud-run
    path: server
    distribution: cloud-run
    health_url: https://cloud.logdate.app/health
  - id: protocol
    kind: pnpm
    path: packages/protocol
release: {}
'''


class PlanTests(unittest.TestCase):
    def setUp(self):
        # On a push the plan asks GitHub for an earlier pass, and this suite itself runs on pushes.
        event = patch.dict(os.environ, {'GITHUB_EVENT_NAME': 'pull_request'})
        event.start()
        self.addCleanup(event.stop)

    def load(self, text=PRODUCT):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'studio.yaml'
        path.write_text(text)
        return load_config(path)

    def test_lanes_follow_component_kinds(self):
        result = plan(self.load())
        self.assertEqual([lane['component'] for lane in result['lanes']], ['android', 'server', 'protocol'])
        android = result['lanes'][0]
        self.assertEqual((android['kind'], android['java'], android['node'], android['apple']), ('gradle', True, False, False))
        # The server has no package.json, so its lane needs neither Node nor its linters.
        self.assertEqual((result['lanes'][1]['node'], result['lanes'][1]['java']), (False, False))

    def test_a_node_cloud_run_service_gets_node(self):
        config = self.load()
        (config.root / 'server').mkdir()
        (config.root / 'server' / 'package.json').write_text('{}')
        self.assertTrue(plan(config)['lanes'][1]['node'])

    def test_an_xcode_project_that_runs_gradle_gets_java(self):
        for project in ('project: App.xcodeproj', 'workspace: App.xcworkspace'):
            text = PRODUCT.split('  - id: android')[0] + f'  - id: phone\n    kind: ios\n    path: ios\n    {project}\n    scheme: App\nrelease: {{}}\n'
            config = self.load(text)
            with self.subTest(project=project):
                self.assertFalse(plan(config)['lanes'][0]['java'])
                folder = config.root / 'ios/App.xcodeproj'
                folder.mkdir(parents=True)
                (folder / 'project.pbxproj').write_text('shellScript = "cd ..; ./gradlew :app:embedAndSignAppleFrameworkForXcode";')
                self.assertTrue(plan(config)['lanes'][0]['java'])
                self.assertTrue(plan(config)['java_lanes'])
                needed = toolchains.required_tools(toolchains.needed_by(config.components, config.root))
                # The Kotlin sources belong to a Gradle component, which lints them in its own lane.
                self.assertEqual(needed, toolchains.required_tools({'ios'}) | {'java', 'android-sdk'})

    def test_ios_lanes_run_on_the_apple_image(self):
        ios = PRODUCT.split('  - id: android')[0] + '  - id: phone\n    kind: ios\n    path: .\n    project: App.xcodeproj\n    scheme: App\nrelease: {}\n'
        result = plan(self.load(ios))
        self.assertEqual(result['lanes'][0]['kind'], 'ios')
        self.assertTrue(result['lanes'][0]['apple'])
        self.assertTrue(result['apple'])

    def test_private_repositories_run_on_the_studio_pools(self):
        pools = toolchains.load()['runners']
        result = plan(self.load(), is_private=True)
        android, server, protocol = result['lanes']
        # The pinned Android Gradle Plugin fetches Google's Linux aapt2, so Android stays off the Mac pool.
        self.assertEqual([lane['runner'] for lane in (android, server, protocol)], [pools['linux']] * 3)
        self.assertEqual(result['linux_runner'], pools['linux'])
        self.assertEqual(result['emulator_runner'], pools['linux_x64'])
        self.assertEqual(result['candidate_runner'], pools['linux'])
        self.assertEqual(result['promote_runner'], pools['linux'])

    def test_only_an_app_store_upload_needs_a_mac_to_promote(self):
        config = self.load()
        app = {'id': 'app', 'kind': 'macos', 'path': '.', 'project': 'App.xcodeproj', 'scheme': 'App',
               'app_store_id': '1'}
        for is_private in (True, False):
            for distribution, machine in (('direct', 'linux_runner'), ('app-store', 'mac_runner')):
                with patch.object(type(config), 'components', [{**app, 'distribution': distribution}]):
                    result = plan(config, is_private=is_private)
                self.assertEqual(result['promote_runner'], result[machine], distribution)
                self.assertEqual(result['candidate_runner'], result['mac_runner'])

    def test_only_a_job_whose_output_depends_on_the_processor_names_one(self):
        # An idle X64 machine takes any job that leaves the processor out.
        pools = toolchains.load()['runners']
        self.assertFalse({'ARM64', 'X64'} & set(pools['linux']['labels']))
        self.assertIn('ARM64', pools['linux_arm64']['labels'])
        self.assertIn('X64', pools['linux_x64']['labels'])
        # Any x64 machine started for this job would also fit the jobs above if it asked for Linux.
        self.assertFalse(set(pools['linux']['labels']) <= set(pools['linux_x64']['labels']))

    def test_public_repositories_run_on_free_hosted_runners(self):
        result = plan(self.load(), is_private=False)
        self.assertEqual({lane['runner'] for lane in result['lanes']}, {'ubuntu-latest'})
        self.assertEqual((result['linux_runner'], result['emulator_runner'], result['candidate_runner']),
                         ('ubuntu-latest', 'ubuntu-latest', 'ubuntu-latest'))

    def test_apple_lanes_use_the_mac_pool_or_the_hosted_xcode_image(self):
        ios = PRODUCT.split('  - id: android')[0] + '  - id: phone\n    kind: ios\n    path: .\n    project: App.xcodeproj\n    scheme: App\nrelease: {}\n'
        pins = toolchains.load()
        self.assertEqual(plan(self.load(ios), is_private=True)['lanes'][0]['runner'], pins['runners']['macos'])
        self.assertEqual(plan(self.load(ios), is_private=False)['lanes'][0]['runner'], pins['xcode_runner'])
        # The installer writes /Applications, so it stays on the hosted image either way.
        self.assertEqual(plan(self.load(ios), is_private=True)['installer_runner'], pins['xcode_runner'])

    def test_a_public_repository_never_runs_a_mac_lane_on_the_studio_pool(self):
        # One rule: public runs take GitHub-hosted runners, private runs take the pools. The pool
        # is the only capacity a private repository has, so no public lane may queue there.
        mac = PRODUCT.split('  - id: android')[0] + ('  - id: app\n    kind: ios\n    path: .\n'
                                                     '    project: App.xcodeproj\n    scheme: App\n'
                                                     '  - id: kit\n    kind: swiftpm\n    path: Kit\n'
                                                     '  - id: web\n    kind: pnpm\n    path: web\nrelease: {}\n')
        pins = toolchains.load()
        public = plan(self.load(mac), is_private=False)
        self.assertEqual([lane['runner'] for lane in public['lanes']],
                         [pins['xcode_runner'], pins['xcode_runner'], 'ubuntu-latest'])
        # Release jobs keep their hosted machines, and the installer still writes /Applications.
        self.assertEqual((public['candidate_runner'], public['installer_runner']),
                         (pins['xcode_runner'], pins['xcode_runner']))
        private = plan(self.load(mac), is_private=True)
        self.assertEqual([lane['runner'] for lane in private['lanes']],
                         [pins['runners']['macos'], pins['runners']['macos'], pins['runners']['linux']])

    def test_a_privileged_component_keeps_the_hosted_image_that_grants_root(self):
        text = PRODUCT.split('  - id: android')[0] + ('  - id: tooling\n    kind: scripts\n    path: scripts\n'
                                                      '    platform: macos\n    privileged: true\nrelease: {}\n')
        lane = plan(self.load(text), is_private=False)['lanes'][0]
        self.assertEqual(lane['runner'], toolchains.load()['xcode_runner'])

    def test_only_hosted_mac_lanes_without_an_app_project_have_a_spare_mac(self):
        text = PRODUCT.split('  - id: android')[0] + ('  - id: app\n    kind: ios\n    path: .\n'
                                                      '    project: App.xcodeproj\n    scheme: App\n'
                                                      '  - id: kit\n    kind: swiftpm\n    path: Kit\n'
                                                      '  - id: tooling\n    kind: scripts\n    path: scripts\n'
                                                      '    platform: macos\n    privileged: true\n'
                                                      '  - id: web\n    kind: pnpm\n    path: web\nrelease: {}\n')
        spare = toolchains.load()['spare_mac']['runner']
        public = {lane['component']: lane['spare'] for lane in plan(self.load(text), is_private=False)['lanes']}
        self.assertEqual(public, {'app': '', 'kit': spare, 'tooling': spare, 'web': ''})
        # A private product pays for hosted minutes, so only the lane that is hosted anyway has one.
        private = {lane['component']: lane['spare'] for lane in plan(self.load(text), is_private=True)['lanes']}
        self.assertEqual(private, {'app': '', 'kit': '', 'tooling': spare, 'web': ''})

    def test_trusted_public_apple_lanes_and_candidate_fall_back_to_studio_macos(self):
        text = PRODUCT.split('  - id: android')[0] + ('  - id: app\n    kind: ios\n    path: .\n'
                                                      '    project: App.xcodeproj\n    scheme: App\n'
                                                      '  - id: mac\n    kind: macos\n    path: .\n'
                                                      '    distribution: direct\n'
                                                      '    project: Mac.xcodeproj\n    scheme: Mac\n'
                                                      '  - id: mac_ui\n    kind: macos\n    path: .\n'
                                                      '    distribution: direct\n'
                                                      '    project: Mac.xcodeproj\n    scheme: Mac\n'
                                                      '    ui_test_plan: MacUITests\n'
                                                      '  - id: kit\n    kind: swiftpm\n    path: Kit\n'
                                                      '  - id: scripts\n    kind: scripts\n    path: scripts\n'
                                                      '    platform: macos\n'
                                                      '  - id: tooling\n    kind: scripts\n    path: tools\n'
                                                      '    platform: macos\n    privileged: true\n'
                                                      '  - id: web\n    kind: pnpm\n    path: web\nrelease: {}\n')
        pins = toolchains.load()
        pool = pins['runners']['macos']
        spare = pins['spare_mac']['runner']
        trusted_plan = plan(self.load(text), is_private=False, is_trusted=True)
        by_id = {lane['component']: (lane['spare'], lane['spare_mac']) for lane in trusted_plan['lanes']}
        self.assertEqual(by_id, {
            'app': (pool, False),
            'mac': (pool, False),
            'mac_ui': ('', False),
            'kit': (pool, False),
            'scripts': (pool, False),
            'tooling': (spare, True),
            'web': ('', False),
        })
        self.assertEqual(trusted_plan['candidate_spare_runner'], pool)
        packaged_privileged = text.replace(
            '    distribution: direct\n    project: Mac.xcodeproj\n',
            '    distribution: direct\n    privileged: true\n    project: Mac.xcodeproj\n',
            1,
        )
        packaged_privileged_plan = plan(self.load(packaged_privileged), is_private=False, is_trusted=True)
        self.assertEqual(packaged_privileged_plan['candidate_spare_runner'], pins['xcode_runner'])
        unprivileged = text.replace('    privileged: true\n', '')
        unprivileged_plan = plan(self.load(unprivileged), is_private=False, is_trusted=True)
        self.assertEqual(unprivileged_plan['candidate_spare_runner'], pool)
        untrusted_plan = plan(self.load(unprivileged), is_private=False, is_trusted=False)
        self.assertEqual(untrusted_plan['candidate_spare_runner'], pins['xcode_runner'])

    def test_only_a_product_that_uses_google_cloud_signs_in_to_it(self):
        # A product whose credentials live in GitHub secrets never touches Google Cloud, so
        # a Google Cloud outage, billing stop or identity change cannot block its releases.
        self.assertTrue(plan(self.load())['google_cloud'])
        mac = PRODUCT.split('  - id: android')[0] + ('  - id: app\n    kind: macos\n    path: .\n'
                                                     '    distribution: direct\n'
                                                     '    project: App.xcodeproj\n    scheme: App\n')
        self.assertFalse(plan(self.load(mac + 'release: {}\n'))['google_cloud'])
        bound = mac + ("release:\n  credential_bindings:\n    SPARKLE_PRIVATE_KEY: "
                       "projects/p/secrets/sparkle/versions/latest\n")
        self.assertTrue(plan(self.load(bound))['google_cloud'])

    def test_only_an_explicitly_public_repository_counts_as_public(self):
        # A schedule event carries no repository, and an unknown one must not spend hosted minutes.
        self.assertEqual([private(value) for value in ('false', 'False', 'true', '', 'null')],
                         [False, False, True, True, True])

    def test_runner_outputs_are_json_for_fromjson(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'STUDIO_PRIVATE': 'true'}):
            output = Path(directory) / 'output'
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}):
                values = outputs(self.load())
            written = output.read_text()
        self.assertEqual(json.loads(values['linux_runner']), toolchains.load()['runners']['linux'])
        self.assertEqual(json.loads(values['emulator_runner']), toolchains.load()['runners']['linux_x64'])
        self.assertEqual(json.loads(values['installer_runner']), toolchains.load()['xcode_runner'])
        self.assertIn('linux_runner={"group":"studio-linux"', written)

    def test_lanes_an_earlier_run_passed_leave_the_plan_with_a_link_to_that_run(self):
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / 'summary'
            with patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(summary)}), \
                 patch('studio.passed.remaining', return_value=([], 'https://github.com/runs/Seven')):
                values = outputs(self.load())
            self.assertIn('https://github.com/runs/Seven', summary.read_text())
        self.assertEqual((values['lanes'], values['passed_run']), ('[]', 'https://github.com/runs/Seven'))
        # The candidate still needs the toolchains of the lanes that were left out.
        self.assertEqual(values['java_lanes'], 'true')

    def test_emulator_matrix_expands_declared_api_levels(self):
        self.assertEqual(plan(self.load())['emulators'], [
            {'component': 'android', 'api_level': 34, 'variant': '', 'device': '', 'profile': 'pixel_2'},
            {'component': 'android', 'api_level': 36, 'variant': '', 'device': '', 'profile': 'pixel_2'}])

    def test_emulator_profile_sets_the_screen_every_api_level_boots(self):
        text = PRODUCT.replace('      api_levels: [34, 36]\n', '      api_levels: [34]\n      profile: pixel_6\n')
        self.assertEqual(plan(self.load(text))['emulators'], [
            {'component': 'android', 'api_level': 34, 'variant': '', 'device': '', 'profile': 'pixel_6'}])

    def test_device_matrix_runs_each_variant_on_each_level_and_managed_device(self):
        text = PRODUCT.replace('      api_levels: [34, 36]\n', '      api_levels: [34]\n      variants: [plainDebug, gmsDebug]\n      managed_devices: [phoneApi34]\n')
        self.assertEqual(plan(self.load(text))['emulators'], [
            {'component': 'android', 'api_level': 34, 'variant': 'plainDebug', 'device': '', 'profile': 'pixel_2'},
            {'component': 'android', 'api_level': 34, 'variant': 'gmsDebug', 'device': '', 'profile': 'pixel_2'},
            {'component': 'android', 'api_level': '', 'variant': 'plainDebug', 'device': 'phoneApi34', 'profile': ''},
            {'component': 'android', 'api_level': '', 'variant': 'gmsDebug', 'device': 'phoneApi34', 'profile': ''}])
        managed = PRODUCT.replace('      api_levels: [34, 36]\n', '      managed_devices: [phoneApi34]\n')
        self.assertEqual(plan(self.load(managed))['emulators'], [
            {'component': 'android', 'api_level': '', 'variant': 'debug', 'device': 'phoneApi34', 'profile': ''}])

    def test_candidate_health_and_store_flags(self):
        result = plan(self.load())
        self.assertTrue(result['candidate'])
        self.assertTrue(result['health'])
        self.assertFalse(result['apple'])
        self.assertFalse(result['app_store'])
        self.assertFalse(result['health_access'])
        guarded = plan(self.load(PRODUCT.replace('    health_url: https://cloud.logdate.app/health\n', '    health_url: https://cloud.logdate.app/health\n    health_access: cloudflare-access\n')))
        self.assertTrue(guarded['health_access'])
        # CodeQL analyzes the languages it can read without a build.
        self.assertEqual(result['codeql'], ['javascript-typescript'])
        library = plan(self.load(PRODUCT.split('  - id: android')[0] + '  - id: kit\n    kind: swiftpm\n    path: .\nrelease: {}\n'))
        self.assertFalse(library['candidate'])
        self.assertTrue(library['apple'])
        self.assertEqual(library['emulators'], [])
        self.assertEqual(library['codeql'], [])

    def test_a_phone_app_on_play_is_opened_once_on_its_newest_android(self):
        play = {'id': 'app', 'kind': 'gradle', 'distribution': 'play', 'application_id': 'studio.hypertext.app',
                'emulator': {'api_levels': [34, 36], 'variants': ['debug']}}
        config = Mock(components=[play, {**play, 'form_factor': 'wear'}, {**play, 'hold': True}, {**play, 'distribution': 'direct'}])
        self.assertEqual(_play_apps(config), [{'component': 'app', 'application_id': 'studio.hypertext.app',
                                               'profile': 'pixel_2', 'api_level': 36}])

    def test_a_delivered_play_app_gets_the_health_lane(self):
        play_only = PRODUCT.split('  - id: server')[0] + 'release: {}\n'
        self.assertTrue(plan(self.load(play_only))['health'])
        held = play_only.replace('    application_id: app.logdate\n', '    application_id: app.logdate\n    hold: true\n')
        self.assertFalse(plan(self.load(held))['health'])

    def test_github_outputs_are_single_line_json_and_keep_lane_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'out'
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(target)}):
                outputs(self.load())
            values = dict(line.split('=', 1) for line in target.read_text().splitlines())
        self.assertEqual(json.loads(values['lanes'])[0]['component'], 'android')
        self.assertEqual(values['candidate'], 'true')
        # product.yml gates setup-node and setup-java on these flags; a toolchain
        # version under the same key would silently disable both.
        self.assertEqual((values['node_lanes'], values['java_lanes']), ('true', 'true'))
        self.assertNotIn('node', values)
        self.assertNotIn('java', values)
        self.assertEqual(values['emulators'], json.dumps(plan(self.load())['emulators'], separators=(',', ':')))


if __name__ == '__main__':
    unittest.main()


class PlatformTests(unittest.TestCase):
    def load(self, kind, platform_line, facts=''):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / 'component').mkdir()
        (root / 'studio.yaml').write_text(f'''schema: 1
product: tooling
repository: TheHypertextStudio/tooling
owner_repository: TheHypertextStudio/tooling
components:
  - id: tooling
    kind: {kind}
    path: component
{facts}{platform_line}release: {{}}
''')
        return load_config(root / 'studio.yaml')

    def test_node_kinds_and_scripts_run_on_linux_unless_they_declare_macos(self):
        for kind in ('scripts', 'pnpm', 'cloudflare-worker', 'static-site'):
            with self.subTest(kind=kind):
                self.assertFalse(plan(self.load(kind, ''))['lanes'][0]['apple'])
                self.assertFalse(plan(self.load(kind, '    platform: linux\n'))['lanes'][0]['apple'])

    def test_node_kinds_and_scripts_that_need_apple_tools_get_a_mac_lane_with_node(self):
        # Curfew's extension tests run /usr/bin/swift, which only a Mac has.
        for kind in ('scripts', 'pnpm', 'cloudflare-worker', 'static-site'):
            with self.subTest(kind=kind):
                lane = plan(self.load(kind, '    platform: macos\n'))['lanes'][0]
                self.assertTrue(lane['apple'])
                self.assertTrue(lane['node'])

    def test_kinds_that_fix_their_own_runner_cannot_choose_a_platform(self):
        from studio.config import ConfigError
        for kind in ('macos', 'ios', 'swiftpm', 'gradle', 'flatpak', 'dotnet', 'homebrew-tap', 'cloud-run'):
            with self.subTest(kind=kind), self.assertRaises(ConfigError):
                self.load(kind, '    platform: macos\n')
        with self.assertRaises(ConfigError):
            self.load('pnpm', '    platform: windows\n')
