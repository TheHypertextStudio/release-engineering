"""The flatpak kind: a Rust desktop app checked and bundled inside the Flatpak SDK it ships on."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import flatpak, toolchains
from studio.config import ConfigError, load_config
from studio.conformance import check
from studio.lifecycle import check_commands, native_command, run
from studio import toolchains
from studio.plan import plan
from readme_fixture import README

PRODUCT = '''schema: 1
product: logdate-linux
repository: TheHypertextStudio/logdate-linux
owner_repository: TheHypertextStudio/logdate-linux
components:
  - id: linux
    kind: flatpak
    path: apps/linux
    manifest: build-aux/studio.hypertext.LogDate.json
release: {}
'''


def manifest(runtime_version=None, runtime='org.gnome.Platform', sdk='org.gnome.Sdk'):
    pins = toolchains.load()['flatpak']
    return {
        'id': 'studio.hypertext.LogDate', 'runtime': runtime,
        'runtime-version': runtime_version or pins['gnome'], 'sdk': sdk,
        'sdk-extensions': ['org.freedesktop.Sdk.Extension.rust-stable'], 'command': 'logdate',
        'modules': [{'name': 'blueprint', 'buildsystem': 'meson', 'sources': []},
                    {'name': 'logdate', 'buildsystem': 'meson', 'sources': [{'type': 'dir', 'path': '..'}]}],
    }


class FlatpakProduct(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = self.root / 'apps/linux'
        (self.app / 'build-aux').mkdir(parents=True)
        (self.app / 'Cargo.toml').write_text('[package]\nname = "logdate"\n')
        (self.app / 'build-aux/sdk.sh').write_text('#!/bin/sh\n')
        (self.app / 'data/resources/ui').mkdir(parents=True)
        (self.app / 'data/resources/ui/window.blp').write_text('using Gtk 4.0;\n')
        self.write_manifest(manifest())
        (self.root / 'studio.yaml').write_text(PRODUCT)

    def write_manifest(self, data):
        (self.app / 'build-aux/studio.hypertext.LogDate.json').write_text(json.dumps(data))

    def config(self, text=PRODUCT):
        (self.root / 'studio.yaml').write_text(text)
        return load_config(self.root / 'studio.yaml')


class FlatpakConfigTests(FlatpakProduct):
    def test_a_flatpak_component_declares_its_manifest(self):
        component = self.config().components[0]
        self.assertEqual((component['kind'], component['manifest']), ('flatpak', 'build-aux/studio.hypertext.LogDate.json'))

    def test_the_manifest_is_required_and_stays_in_the_component(self):
        with self.assertRaisesRegex(ConfigError, 'manifest'):
            self.config(PRODUCT.replace('    manifest: build-aux/studio.hypertext.LogDate.json\n', ''))
        with self.assertRaisesRegex(ConfigError, 'manifest'):
            self.config(PRODUCT.replace('build-aux/studio.hypertext.LogDate.json', '../../../etc/passwd.json'))

    def test_only_flatpak_components_declare_a_manifest(self):
        with self.assertRaisesRegex(ConfigError, 'manifest'):
            self.config(PRODUCT.replace('kind: flatpak', 'kind: pnpm'))


class FlatpakPlanTests(FlatpakProduct):
    def test_each_architecture_gets_its_own_hosted_lane(self):
        lanes = plan(self.config(), is_private=False)['lanes']
        self.assertEqual([(lane['arch'], lane['runner']) for lane in lanes],
                         [('x86_64', 'ubuntu-latest'), ('aarch64', 'ubuntu-24.04-arm')])
        self.assertTrue(all(lane['flatpak'] and not lane['node'] for lane in lanes))

    def test_a_private_repository_builds_each_architecture_on_its_own_pool_machine(self):
        # GitHub never starts a hosted job for a private repository without paid minutes, and a
        # bundle must be built on its own processor.
        pools = toolchains.load()['runners']
        lanes = plan(self.config(), is_private=True)['lanes']
        self.assertEqual([(lane['arch'], lane['runner']) for lane in lanes],
                         [('x86_64', pools['linux_x64']), ('aarch64', pools['linux_arm64'])])


@patch('studio.flatpak.tool_path', lambda name: f'/tools/{name}')
@patch('studio.flatpak.lint_config', lambda name: f'/standard/{name}')
class FlatpakCommandTests(FlatpakProduct):
    def component(self):
        return self.config().components[0]

    def test_setup_installs_the_pinned_runtime_sdk_and_rust_extension(self):
        pins = toolchains.load()['flatpak']
        commands = flatpak.setup_commands(self.component(), self.app)
        self.assertEqual(commands[0][:5], ['flatpak', 'remote-add', '--user', '--if-not-exists', 'flathub'])
        refs = commands[1][commands[1].index('flathub') + 1:]
        self.assertEqual(refs, [f'org.gnome.Platform//{pins["gnome"]}', f'org.gnome.Sdk//{pins["gnome"]}',
                                f'org.freedesktop.Sdk.Extension.rust-stable//{pins["freedesktop"]}'])

    def test_checks_run_shellcheck_then_rust_inside_the_sdk(self):
        commands = check_commands(self.component(), self.app)
        self.assertEqual(commands[0], ['/tools/shellcheck', '--rcfile', '/standard/shellcheckrc', '--', 'build-aux/sdk.sh'])
        prepare = commands[1]
        self.assertEqual(prepare[0], 'flatpak-builder')
        self.assertIn('--build-only', prepare)
        # The SDK build directory holds every dependency module but not the app itself.
        self.assertIn('--stop-at=logdate', prepare)
        rust = [' '.join(command) for command in commands[2:]]
        self.assertTrue(any('cargo fmt' in line and line.endswith('--check -- --config-path /standard/rustfmt.toml') for line in rust))
        clippy = next(line for line in rust if 'cargo clippy' in line)
        self.assertIn('--locked --all-targets -- -D warnings', clippy)
        self.assertIn('--env=CLIPPY_CONF_DIR=', clippy)
        test = next(command for command in commands if 'test' in command and 'cargo' in command)
        self.assertEqual(test[0], 'xvfb-run')
        self.assertIn('--socket=x11', test)
        self.assertTrue(any('cargo doc' in line and 'RUSTDOCFLAGS=-D warnings' in line for line in rust))
        self.assertTrue(any('blueprint-compiler format' in line and line.endswith('data/resources/ui/window.blp') for line in rust))

    def test_meson_flatpak_runs_meson_setup_compile_and_test_inside_the_sdk(self):
        (self.app / 'meson.build').write_text("project('logdate', 'rust')\n")
        data = manifest()
        data['modules'][-1]['config-opts'] = ['-Dprofile=default', '-Denvironment=production']
        self.write_manifest(data)
        commands = check_commands(self.component(), self.app)
        lines = [' '.join(command) for command in commands]
        self.assertFalse(any('cargo test' in line for line in lines))
        setup = next(command for command in commands if 'meson' in command and 'setup' in command)
        self.assertIn('-Dprofile=default', setup)
        self.assertIn('-Denvironment=production', setup)
        self.assertTrue(any('meson compile -C' in line for line in lines))
        test = next(command for command in commands if 'meson' in command and 'test' in command)
        self.assertEqual(test[0], 'xvfb-run')
        self.assertIn('--socket=x11', test)
        self.assertIn('--print-errorlogs', test)

    def test_rust_inside_the_sdk_is_the_pinned_toolchain(self):
        commands = check_commands(self.component(), self.app)
        clippy = next(command for command in commands if 'clippy' in command)
        version = toolchains.load()['rust']['version']
        self.assertIn(f'--env=RUSTUP_TOOLCHAIN={version}', clippy)
        self.assertTrue(any(argument.startswith('--env=PATH=') and str(toolchains.rust_home()) in argument for argument in clippy))

    def test_build_bundles_the_manifest_then_validates_the_exported_desktop_data(self):
        calls = []

        def runner(command, cwd):
            calls.append(command)
            if command[:2] == ['xvfb-run', '-a'] and 'flatpak-builder' in command:
                build = Path(next(argument for argument in command if argument.endswith('/build')))
                (build / 'files/share/applications').mkdir(parents=True)
                (build / 'files/share/applications/studio.hypertext.LogDate.desktop').write_text('[Desktop Entry]\n')
                (build / 'files/share/metainfo').mkdir(parents=True)
                (build / 'files/share/metainfo/studio.hypertext.LogDate.metainfo.xml').write_text('<component/>\n')
            return 0

        with patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.root / 'cache')}), \
                patch('studio.flatpak._arch', return_value='x86_64'):
            flatpak.build(self.component(), self.app, runner)
        builder = calls[0]
        self.assertIn('flatpak-builder', builder)
        self.assertIn('--force-clean', builder)
        self.assertEqual(builder[-1], str((self.app / 'build-aux/studio.hypertext.LogDate.json').resolve()))
        validations = [' '.join(command) for command in calls[1:-1]]
        self.assertTrue(any('desktop-file-validate' in line and line.endswith('studio.hypertext.LogDate.desktop') for line in validations))
        self.assertTrue(any('--command=appstreamcli' in line and 'validate --no-net' in line and line.endswith('.metainfo.xml') for line in validations))
        bundle = calls[-1]
        self.assertEqual(bundle[:2], ['flatpak', 'build-bundle'])
        with patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.root / 'cache')}):
            self.assertEqual(bundle[-2:], [str(flatpak.bundle_path(self.component(), self.app, 'x86_64')), 'studio.hypertext.LogDate'])
            self.assertFalse(Path(bundle[-2]).is_relative_to(self.app))

    def test_a_bundle_without_desktop_data_fails(self):
        with patch.dict(os.environ, {'XDG_CACHE_HOME': str(self.root / 'cache')}), \
                patch('studio.flatpak._arch', return_value='x86_64'):
            with self.assertRaisesRegex(RuntimeError, 'desktop'):
                flatpak.build(self.component(), self.app, lambda command, cwd: 0)

    def test_lifecycle_routes_build_through_the_flatpak_bundle(self):
        config = self.config()
        with patch('studio.flatpak.build', return_value=[['bundled']]) as build:
            self.assertEqual(run(config, 'build', component='linux', runner=lambda command, cwd: 0), [['bundled']])
        build.assert_called_once()

    def test_flatpak_has_no_development_server(self):
        with self.assertRaises(ConfigError):
            native_command(self.component(), 'dev')


class FlatpakConformanceTests(FlatpakProduct):
    def setUp(self):
        super().setUp()
        from studio.conformance import template
        (self.root / '.github/workflows').mkdir(parents=True)
        (self.root / '.github/workflows/studio.yml').write_bytes(template('studio.yml'))
        (self.root / 'README.md').write_text(README)
        (self.root / 'run').write_bytes(template('run'))
        (self.root / 'run').chmod(0o755)
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)

    def test_the_pinned_runtime_passes(self):
        self.assertEqual(check(self.config()), {'status': 'passed'})

    def test_a_manifest_on_another_runtime_branch_fails(self):
        self.write_manifest(manifest(runtime_version='48'))
        with self.assertRaisesRegex(ValueError, 'runtime-version 48'):
            check(self.config())

    def test_a_runtime_outside_the_standard_fails(self):
        self.write_manifest(manifest(runtime='org.kde.Platform', sdk='org.kde.Sdk'))
        with self.assertRaisesRegex(ValueError, 'org.kde.Platform'):
            check(self.config())

    def test_product_rust_and_shell_style_files_fail(self):
        for name in ('rust-toolchain.toml', 'rust-toolchain', 'clippy.toml', '.clippy.toml', 'rustfmt.toml',
                     '.rustfmt.toml', '.shellcheckrc'):
            with self.subTest(name=name):
                path = self.app / name
                path.write_text('')
                with self.assertRaisesRegex(ValueError, 'forbidden'):
                    check(self.config())
                path.unlink()


class RustPinTests(unittest.TestCase):
    def test_rust_shellcheck_and_flatpak_runtimes_are_pinned_once(self):
        pins = toolchains.load()
        self.assertRegex(pins['rust']['version'], r'^\d+\.\d+\.\d+$')
        self.assertRegex(pins['flatpak']['gnome'], r'^\d+$')
        self.assertRegex(pins['flatpak']['freedesktop'], r'^\d{2}\.\d{2}$')
        for name in ('rustup', 'shellcheck'):
            for platform in ('linux-x64', 'linux-arm64', 'darwin-arm64'):
                with self.subTest(name=name, platform=platform):
                    asset = toolchains.asset(name, platform)
                    self.assertRegex(asset['sha256'], r'^[0-9a-f]{64}$')
                    self.assertIn(pins[name]['version'], asset['url'])

    def test_the_shared_rust_and_shell_style_ship_with_the_engine(self):
        from importlib import resources
        lint = resources.files('studio').joinpath('lint')
        for name in ('rustfmt.toml', 'clippy.toml', 'shellcheckrc'):
            self.assertTrue(lint.joinpath(name).is_file(), name)

    def test_setup_installs_shellcheck_and_rust_for_flatpak_components(self):
        self.assertTrue({'shellcheck', 'rust'} <= toolchains.required_tools({'flatpak'}))

    def test_rust_installs_the_pinned_toolchain_through_verified_rustup(self):
        calls = []
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, {'XDG_CACHE_HOME': folder}), \
                patch('studio.toolchains._install_binary', return_value=Path('/tools/rustup-init')), \
                patch('studio.toolchains.subprocess.run', side_effect=lambda command, **options: calls.append((command, options))):
            toolchains._install_rust()
            home = toolchains.rust_home()
        command, options = calls[0]
        version = toolchains.load()['rust']['version']
        self.assertEqual(command[0], '/tools/rustup-init')
        self.assertIn('--no-modify-path', command)
        self.assertEqual(command[command.index('--default-toolchain') + 1], version)
        self.assertEqual(options['env']['RUSTUP_HOME'], str(home / 'rustup'))


if __name__ == '__main__':
    unittest.main()
