import tempfile
import unittest
from pathlib import Path

from studio.config import ConfigError, channels, load_config

CONFIG = '''schema: 1
product: example
repository: studio/example
owner_repository: studio/release-engineering
components:
  - id: app
    kind: swiftpm
    path: .
    build:
      configuration: release
release:
  required_checks: [app]
  required_evidence: [installation]
  version:
    build_offset: 100
'''

MACOS = '''schema: 1
product: curfew
repository: TheHypertextStudio/curfew
owner_repository: TheHypertextStudio/curfew
components:
  - id: app
    kind: macos
    path: .
    project: Curfew.xcodeproj
    scheme: Curfew
    test_plan: Curfew
    bundle_id: studio.hypertext.curfew
    distribution: direct
release:
  required_checks: [app]
'''


class ConfigTests(unittest.TestCase):
    def load(self, content):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'studio.yaml'
            path.write_text(content)
            return load_config(path)

    def test_web_components_declare_their_frameworks(self):
        site = CONFIG.replace('kind: swiftpm', 'kind: static-site').replace('    build:\n      configuration: release\n', '    frameworks: [astro, react]\n')
        self.assertEqual(self.load(site).components[0]['frameworks'], ['astro', 'react'])
        for value in ('[vue]', 'next', '[next, next]', '[]'):
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, 'frameworks'):
                self.load(site.replace('[astro, react]', value))
        with self.assertRaisesRegex(ConfigError, 'frameworks'):
            self.load(CONFIG.replace('    build:\n', '    frameworks: [react]\n    build:\n'))

    def test_generated_paths_are_repository_relative_facts(self):
        config = self.load(CONFIG.replace('release:', 'generated: [src/generated, "public/*.js"]\nrelease:'))
        self.assertEqual(config.data['generated'], ['src/generated', 'public/*.js'])
        for value in ('[/abs/path]', '[../outside]', '["!negated"]', 'src/generated', '[""]', '[1]'):
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, 'generated'):
                self.load(CONFIG.replace('release:', f'generated: {value}\nrelease:'))

    def test_loads_native_contract(self):
        config = self.load(CONFIG)
        self.assertEqual(config.product, 'example')
        self.assertEqual(config.components[0]['kind'], 'swiftpm')

    def test_development_component_must_name_a_declared_component(self):
        declaration = CONFIG.replace('release:', 'development:\n  component: missing\nrelease:')
        with self.assertRaisesRegex(ConfigError, 'development.component'):
            self.load(declaration)

    def test_development_component_must_be_a_string(self):
        for value in ('[app]', 'null', '1'):
            declaration = CONFIG.replace('release:', f'development:\n  component: {value}\nrelease:')
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, 'development.component'):
                self.load(declaration)

    def test_development_must_be_a_strict_mapping(self):
        declarations = (
            CONFIG.replace('release:', 'development: app\nrelease:'),
            CONFIG.replace('release:', 'development:\n  component: app\n  extra: true\nrelease:'),
        )
        for declaration in declarations:
            with self.subTest(declaration=declaration), self.assertRaisesRegex(ConfigError, 'development'):
                self.load(declaration)

    def test_loads_declared_development_component(self):
        declaration = CONFIG.replace('release:', 'development:\n  component: app\nrelease:')
        self.assertEqual(self.load(declaration).data['development']['component'], 'app')

    def test_rejects_release_hooks(self):
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('  required_checks:', '  hooks: ["sh -c deploy"]\n  required_checks:'))

    def test_rejects_secret_values(self):
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('  required_checks:', '  api_token: secret\n  required_checks:'))

    def test_rejects_path_escape(self):
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('path: .', 'path: ../outside'))

    def test_rejects_duplicate_components(self):
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('release:', '  - id: app\n    kind: pnpm\n    path: .\nrelease:'))

    def test_allows_only_resource_references_for_credential_bindings(self):
        binding = '  credential_bindings:\n    API_TOKEN: projects/test/secrets/token/versions/latest\n'
        self.assertEqual(self.load(CONFIG.replace('  required_checks:', binding + '  required_checks:')).data['release']['credential_bindings']['API_TOKEN'], 'projects/test/secrets/token/versions/latest')
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('  required_checks:', binding.replace('projects/test/secrets/token/versions/latest', 'secret-value') + '  required_checks:'))

    def test_duplicate_yaml_keys_fail_closed(self):
        with self.assertRaises(ConfigError):
            self.load(CONFIG + 'product: other\n')

    def test_rejects_product_toolchain_pins(self):
        with self.assertRaisesRegex(ConfigError, 'toolchain'):
            self.load(CONFIG.replace('components:', 'toolchain:\n  node: "22.1.0"\ncomponents:'))

    def test_rejects_component_check_commands(self):
        with self.assertRaisesRegex(ConfigError, 'checks'):
            self.load(CONFIG.replace('    build:', '    checks:\n      - [swift, test]\n    build:'))

    def test_rejects_legacy_file_exceptions(self):
        with self.assertRaisesRegex(ConfigError, 'legacy_files'):
            self.load(CONFIG.replace('  required_checks:', '  legacy_files:\n    release.sh: ' + 'a' * 64 + '\n  required_checks:'))

    def test_rejects_any_command_field_anywhere(self):
        for field in ('argv: [deploy]', 'command: deploy', 'script: deploy', 'dev: [pnpm, dev]', 'tasks: [assemble]'):
            with self.subTest(field=field), self.assertRaises(ConfigError):
                self.load(CONFIG.replace('      configuration: release', '      configuration: release\n      ' + field))
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('    build:', '    dev: [pnpm, run, dev]\n    build:'))

    def test_rejects_unknown_keys_at_every_closed_level(self):
        for declaration in (CONFIG + 'surprise: true\n',
                            CONFIG.replace('    path: .', '    path: .\n    surprise: true'),
                            CONFIG.replace('  required_checks:', '  surprise: true\n  required_checks:')):
            with self.subTest(declaration=declaration), self.assertRaises(ConfigError):
                self.load(declaration)

    def test_release_channels_moved_to_component_distribution(self):
        with self.assertRaisesRegex(ConfigError, 'distribution'):
            self.load(CONFIG.replace('  required_checks:', '  channels: [direct]\n  required_checks:'))

    def test_macos_requires_a_known_distribution(self):
        self.assertEqual(channels(self.load(MACOS)), ['direct'])
        self.assertEqual(channels(self.load(MACOS.replace('distribution: direct', 'distribution: app-store'))), ['app-store'])
        for declaration in (MACOS.replace('    distribution: direct\n', ''), MACOS.replace('distribution: direct', 'distribution: play')):
            with self.subTest(declaration=declaration), self.assertRaisesRegex(ConfigError, 'distribution'):
                self.load(declaration)

    def test_distribution_must_fit_the_component_kind(self):
        cases = {'gradle': ('play', 'npm'), 'pnpm': ('npm', 'play'), 'cloudflare-worker': ('workers', 'direct'),
                 'cloud-run': ('cloud-run', 'workers'), 'static-site': ('workers', 'npm')}
        for kind, (valid, invalid) in cases.items():
            facts = '    application_id: app.example\n' if kind == 'gradle' else ''
            body = CONFIG.replace('kind: swiftpm', f'kind: {kind}').replace('    build:\n      configuration: release\n', facts)
            with self.subTest(kind=kind):
                self.assertEqual(self.load(body.replace('    path: .', f'    path: .\n    distribution: {valid}')).components[0]['distribution'], valid)
                with self.assertRaisesRegex(ConfigError, 'distribution'):
                    self.load(body.replace('    path: .', f'    path: .\n    distribution: {invalid}'))
        with self.assertRaisesRegex(ConfigError, 'distribution'):
            self.load(CONFIG.replace('    path: .', '    path: .\n    distribution: direct'))

    def test_image_arguments_cannot_override_the_toolchain_pin(self):
        service = CONFIG.replace('kind: swiftpm', 'kind: cloud-run').replace('    path: .', '    path: .\n    distribution: cloud-run').replace('    build:\n      configuration: release\n', '    build:\n      arguments:\n        SERVICE: api\n')
        self.assertEqual(self.load(service).components[0]['build']['arguments'], {'SERVICE': 'api'})
        for name in ('NODE_VERSION', 'PNPM_VERSION'):
            with self.subTest(name=name), self.assertRaisesRegex(ConfigError, name):
                self.load(service.replace('SERVICE: api', f'{name}: "22"'))

    def test_macos_requires_scheme_and_one_project_or_workspace(self):
        for declaration in (MACOS.replace('    scheme: Curfew\n', ''), MACOS.replace('    project: Curfew.xcodeproj\n', ''),
                            MACOS.replace('    project: Curfew.xcodeproj\n', '    project: Curfew.xcodeproj\n    workspace: Curfew.xcworkspace\n')):
            with self.subTest(declaration=declaration), self.assertRaises(ConfigError):
                self.load(declaration)

    def test_ios_apps_declare_the_same_xcode_facts_as_mac_apps(self):
        ios = MACOS.replace('kind: macos', 'kind: ios').replace('    distribution: direct\n', '')
        self.assertEqual(self.load(ios).components[0]['kind'], 'ios')
        for declaration in (ios.replace('    scheme: Curfew\n', ''), ios.replace('    project: Curfew.xcodeproj\n', '')):
            with self.subTest(declaration=declaration), self.assertRaises(ConfigError):
                self.load(declaration)
        with self.assertRaisesRegex(ConfigError, 'distribution'):
            self.load(ios.replace('    path: .', '    path: .\n    distribution: direct'))

    def test_apple_build_settings_are_non_secret_facts_per_environment(self):
        settings = '    build_settings:\n      staging:\n        API_ORIGIN: https://staging.example.com\n      production:\n        API_ORIGIN: https://example.com\n'
        declared = MACOS.replace('    distribution: direct\n', '    distribution: direct\n' + settings)
        self.assertEqual(self.load(declared).components[0]['build_settings']['production'], {'API_ORIGIN': 'https://example.com'})
        for invalid in (settings.replace('staging:', 'preview:'), settings.replace('API_ORIGIN: https://example.com', 'api-origin: x'),
                        settings.replace('API_ORIGIN: https://example.com', 'API_ORIGIN: [x]'),
                        settings.replace('API_ORIGIN: https://example.com', 'CLIENT_SECRET: x'),
                        settings.replace('API_ORIGIN: https://example.com', 'DEVELOPMENT_TEAM: OTHER'),
                        settings.replace('API_ORIGIN: https://example.com', 'CODE_SIGN_IDENTITY: x')):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigError):
                self.load(MACOS.replace('    distribution: direct\n', '    distribution: direct\n' + invalid))
        with self.assertRaisesRegex(ConfigError, 'build_settings'):
            self.load(CONFIG.replace('    build:\n', settings + '    build:\n'))

    def test_required_checks_name_declared_components(self):
        with self.assertRaisesRegex(ConfigError, 'required_checks'):
            self.load(CONFIG.replace('required_checks: [app]', 'required_checks: [lint-only]'))

    def test_android_facts_are_validated(self):
        android = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    distribution: play\n    application_id: app.logdate\n    emulator:\n      api_levels: [34, 36]\n')
        config = self.load(android)
        self.assertEqual(config.components[0]['emulator']['api_levels'], [34, 36])
        with self.assertRaises(ConfigError):
            self.load(android.replace('[34, 36]', '[latest]'))
        with self.assertRaises(ConfigError):
            self.load(android.replace('    application_id: app.logdate\n', ''))

    def test_build_inputs_are_named_non_secret_values(self):
        android = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    inputs:\n      DOCKET_API_BASE_URL: https://api.example.com\n      DOCKET_RELEASE_WEBAUTHN_ORIGIN: https://example.com\n')
        self.assertEqual(self.load(android).components[0]['inputs']['DOCKET_API_BASE_URL'], 'https://api.example.com')
        for broken in ('      lower_case: value\n', '      DOCKET_COUNT: 3\n', '      DOCKET_EMPTY: ""\n',
                       '      MAPS_API_KEY: abc\n', '      DOCKET_CLIENT_SECRET: abc\n', '      DOCKET_TOKEN: abc\n',
                       '      GITHUB_TOKEN: abc\n', '      PATH: /tmp\n'):
            with self.subTest(broken=broken), self.assertRaises(ConfigError):
                self.load(android.replace('    inputs:\n', '    inputs:\n' + broken))
        with self.assertRaises(ConfigError):
            self.load(android.replace('    inputs:\n      DOCKET_API_BASE_URL: https://api.example.com\n      DOCKET_RELEASE_WEBAUTHN_ORIGIN: https://example.com\n', '    inputs: []\n'))

    def test_phone_and_wear_share_one_play_application_by_form_factor(self):
        phone = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    distribution: play\n    application_id: app.logdate\n')
        wear = phone.replace('release:\n  required_checks', '  - id: wear\n    kind: gradle\n    path: .\n    distribution: play\n    application_id: app.logdate\n    form_factor: wear\nrelease:\n  required_checks')
        self.assertEqual(self.load(wear).components[1]['form_factor'], 'wear')
        with self.assertRaisesRegex(ConfigError, 'form_factor'):
            self.load(wear.replace('    form_factor: wear\n', ''))
        with self.assertRaisesRegex(ConfigError, 'form_factor'):
            self.load(wear.replace('form_factor: wear', 'form_factor: watch'))
        with self.assertRaises(ConfigError):
            self.load(CONFIG.replace('    build:\n      configuration: release\n', '    form_factor: wear\n'))

    def test_a_delivered_component_can_be_held(self):
        play = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    distribution: play\n    application_id: app.logdate\n    hold: true\n')
        self.assertIs(self.load(play).components[0]['hold'], True)
        with self.assertRaises(ConfigError):
            self.load(play.replace('hold: true', 'hold: "yes"'))
        with self.assertRaisesRegex(ConfigError, 'hold'):
            self.load(CONFIG.replace('    build:\n      configuration: release\n', '    hold: true\n'))

    def test_a_flavored_play_app_names_the_variant_it_ships(self):
        play = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    distribution: play\n    application_id: app.logdate\n    release_variant: gmsRelease\n')
        self.assertEqual(self.load(play).components[0]['release_variant'], 'gmsRelease')
        for invalid in ('gmsDebug', 'GmsRelease', '"gms release"', 'release'):
            with self.assertRaisesRegex(ConfigError, 'release_variant'):
                self.load(play.replace('release_variant: gmsRelease', f'release_variant: {invalid}'))
        with self.assertRaisesRegex(ConfigError, 'release_variant'):
            self.load(CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    release_variant: gmsRelease\n'))

    def test_a_play_app_may_name_a_sideload_variant(self):
        play = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    distribution: play\n    application_id: app.curfew\n    sideload_variant: plainRelease\n')
        self.assertEqual(self.load(play).components[0]['sideload_variant'], 'plainRelease')
        for invalid in ('plain', 'PlainRelease', 'plainDebug'):
            with self.assertRaisesRegex(ConfigError, 'sideload_variant'):
                self.load(play.replace('sideload_variant: plainRelease', f'sideload_variant: {invalid}'))
        with self.assertRaisesRegex(ConfigError, 'sideload_variant'):
            self.load(CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    sideload_variant: plainRelease\n'))

    def test_firebase_config_path_stays_inside_a_gradle_app(self):
        android = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    application_id: app.logdate\n    google_services: src/release/google-services.json\n')
        self.assertEqual(self.load(android).components[0]['google_services'], 'src/release/google-services.json')
        for broken in ('../google-services.json', '/tmp/google-services.json', 'src/release/config.json', ''):
            with self.subTest(broken=broken), self.assertRaises(ConfigError):
                self.load(android.replace('src/release/google-services.json', broken))
        with self.assertRaises(ConfigError):
            self.load(android.replace('    application_id: app.logdate\n', ''))

    def test_emulator_suites_name_variants_and_managed_devices(self):
        android = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    emulator:\n      api_levels: [35]\n      variants: [plainDebug, gmsDebug]\n      managed_devices: [phoneApi34, acceptanceGroup]\n')
        self.assertEqual(self.load(android).components[0]['emulator']['managed_devices'], ['phoneApi34', 'acceptanceGroup'])
        self.load(android.replace('      api_levels: [35]\n', ''))
        for broken in (('[plainDebug, gmsDebug]', '[PlainDebug]'), ('[plainDebug, gmsDebug]', '[]'),
                       ('[phoneApi34, acceptanceGroup]', '[phone-api-34]'), ('      variants', '      flavors')):
            with self.subTest(broken=broken), self.assertRaises(ConfigError):
                self.load(android.replace(*broken))
        with self.assertRaises(ConfigError):
            self.load(android.replace('      api_levels: [35]\n', '').replace('      managed_devices: [phoneApi34, acceptanceGroup]\n', ''))

    def test_daily_emulator_versions_are_api_levels(self):
        android = CONFIG.replace('kind: swiftpm', 'kind: gradle').replace('    build:\n      configuration: release\n', '    emulator:\n      api_levels: [36]\n      daily_api_levels: [33, 36]\n')
        self.assertEqual(self.load(android).components[0]['emulator']['daily_api_levels'], [33, 36])
        for broken in ('[]', '33', "['33']", '[3]'):
            with self.subTest(broken=broken), self.assertRaisesRegex(ConfigError, 'daily_api_levels'):
                self.load(android.replace('[33, 36]', broken))
        # Daily versions add to the ones each change runs; they never replace them.
        with self.assertRaises(ConfigError):
            self.load(android.replace('      api_levels: [36]\n', ''))

    def test_health_urls_must_be_https(self):
        site = CONFIG.replace('kind: swiftpm', 'kind: cloudflare-worker').replace('    build:\n      configuration: release\n', '    health_url: https://example.com/health\n')
        self.assertEqual(self.load(site).components[0]['health_url'], 'https://example.com/health')
        with self.assertRaises(ConfigError):
            self.load(site.replace('https://example.com/health', 'http://example.com/health'))

    def test_direct_profiles_name_only_the_profile(self):
        declaration = MACOS.replace('    distribution: direct\n', '    distribution: direct\n    direct_provisioning_profiles:\n      studio.hypertext.curfew: Curfew Direct\n')
        self.assertEqual(self.load(declaration).components[0]['direct_provisioning_profiles'], {'studio.hypertext.curfew': 'Curfew Direct'})
        legacy = MACOS.replace('    distribution: direct\n', '    distribution: direct\n    direct_provisioning_profiles:\n      studio.hypertext.curfew:\n        specifier: Curfew Direct\n        build_setting: CURFEW_APP_PROFILE\n')
        with self.assertRaisesRegex(ConfigError, 'STUDIO_PROFILE_'):
            self.load(legacy)

    def test_architectures_are_not_a_product_choice(self):
        declaration = MACOS.replace('    distribution: direct\n', '    distribution: direct\n    macos:\n      architectures: [arm64]\n')
        with self.assertRaisesRegex(ConfigError, 'universal'):
            self.load(declaration)

    def test_health_access_names_the_standard_gateway_and_needs_a_probe(self):
        site = CONFIG.replace('kind: swiftpm', 'kind: cloudflare-worker').replace('    build:\n      configuration: release\n', '    health_url: https://example.com/health\n    health_access: cloudflare-access\n')
        self.assertEqual(self.load(site).components[0]['health_access'], 'cloudflare-access')
        with self.assertRaises(ConfigError):
            self.load(site.replace('cloudflare-access', 'basic-auth'))
        with self.assertRaises(ConfigError):
            self.load(site.replace('    health_url: https://example.com/health\n', ''))

    def test_test_services_come_from_the_standard_set(self):
        site = CONFIG.replace('kind: swiftpm', 'kind: pnpm').replace('    build:\n      configuration: release\n', '    services: [postgres]\n')
        self.assertEqual(self.load(site).components[0]['services'], ['postgres'])
        with self.assertRaises(ConfigError):
            self.load(site.replace('[postgres]', '[mysql]'))

    def test_release_versions_in_config_must_use_semver(self):
        self.assertEqual(self.load(CONFIG.replace('release:\n', 'release:\n  next_version: 0.2.0\n')).data['release']['next_version'], '0.2.0')
        for bad in ('1.0', '"1.0"', '"01.0.0"', '"v0.2.0"', '"0.2.0-beta.1"'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, 'SemVer'):
                self.load(CONFIG.replace('release:\n', f'release:\n  next_version: {bad}\n'))


WORKER = '''schema: 1
product: sync
repository: studio/sync
owner_repository: studio/sync
components:
  - id: coordinator
    kind: cloudflare-worker
    path: .
    distribution: workers
    migrations:
      type: d1
      binding: DB
      directory: drizzle
      maintenance: MIGRATION_MAINTENANCE
    deploy:
      secret_names:
        staging: [GOOGLE_CLIENT_ID]
        production: [GOOGLE_CLIENT_ID, STRIPE_SECRET_KEY]
release: {}
'''


class WorkerReleaseConfigTests(unittest.TestCase):
    def load(self, content):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'studio.yaml'
            path.write_text(content)
            return load_config(path)

    def test_a_worker_declares_its_d1_migrations_and_maintenance_variable(self):
        component = self.load(WORKER).components[0]
        self.assertEqual(component['migrations'], {'type': 'd1', 'binding': 'DB', 'directory': 'drizzle',
                                                   'maintenance': 'MIGRATION_MAINTENANCE'})
        self.assertEqual(self.load(WORKER.replace('      maintenance: MIGRATION_MAINTENANCE\n', '')).components[0]['migrations']['binding'], 'DB')

    def test_worker_migrations_reject_anything_but_the_standard_facts(self):
        for broken in (WORKER.replace('type: d1', 'type: postgres'),
                       WORKER.replace('binding: DB', 'binding: db-main'),
                       WORKER.replace('      binding: DB\n', ''),
                       WORKER.replace('directory: drizzle', 'directory: ../drizzle'),
                       WORKER.replace('maintenance: MIGRATION_MAINTENANCE', 'maintenance: maintenance'),
                       WORKER.replace('      maintenance: MIGRATION_MAINTENANCE\n', '      maintenance: X\n      database: main\n'),
                       WORKER.replace('    distribution: workers\n', '')):
            with self.subTest(broken=broken), self.assertRaises(ConfigError):
                self.load(broken)

    def test_worker_secret_names_map_each_environment_to_environment_secrets(self):
        component = self.load(WORKER).components[0]
        self.assertEqual(component['deploy']['secret_names'], {'staging': ['GOOGLE_CLIENT_ID'],
                                                               'production': ['GOOGLE_CLIENT_ID', 'STRIPE_SECRET_KEY']})
        for broken in (WORKER.replace('staging: [GOOGLE_CLIENT_ID]', 'preview: [GOOGLE_CLIENT_ID]'),
                       WORKER.replace('staging: [GOOGLE_CLIENT_ID]', 'staging: [google_client_id]'),
                       WORKER.replace('staging: [GOOGLE_CLIENT_ID]', 'staging: []'),
                       WORKER.replace('staging: [GOOGLE_CLIENT_ID]', 'staging: [GOOGLE_CLIENT_ID, GOOGLE_CLIENT_ID]'),
                       # The pipeline's own credentials never become Worker secrets.
                       WORKER.replace('staging: [GOOGLE_CLIENT_ID]', 'staging: [CLOUDFLARE_API_TOKEN]'),
                       WORKER.replace('staging: [GOOGLE_CLIENT_ID]', 'staging: [MIGRATION_MAINTENANCE]'),
                       WORKER.replace('kind: cloudflare-worker', 'kind: pnpm').replace('distribution: workers', 'distribution: npm')):
            with self.subTest(broken=broken), self.assertRaises(ConfigError):
                self.load(broken)
