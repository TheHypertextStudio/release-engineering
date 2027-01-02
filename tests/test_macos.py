import base64
import json
import os
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from studio.config import Config
from studio import macos

PUB = base64.b64encode(b'p' * 32).decode()
KEY = base64.b64encode(b's' * 64 + b'p' * 32).decode()


def fixture(root):
    (root / 'app.entitlements').write_bytes(plistlib.dumps({'com.apple.security.get-task-allow': False}))
    component = {'id': 'app', 'kind': 'macos', 'path': '.', 'distribution': 'direct', 'project': 'App.xcodeproj', 'scheme': 'App', 'macos': {'app_name': 'App', 'bundle_id': 'studio.hypertext.example.app', 'entitlements': 'app.entitlements', 'nested_entitlements': {}}}
    config = Config(root, {'product': 'app', 'components': [component], 'release': {'macos': {'team_id': 'TEAM', 'developer_id': 'Developer ID Application: Studio (TEAM)', 'notary_profile': 'studio-notary', 'sparkle': {'feed_url': 'https://example.com/appcast.xml', 'download_url': 'https://example.com/releases/', 'public_key': PUB, 'tools_path': str(root / 'tools')}}}})
    (root / 'tools').mkdir()
    for name in ('sign_update', 'generate_appcast'):
        file = root / 'tools' / name
        file.write_text('tool')
        file.chmod(0o755)
    return config, component


class NativeRunner:
    def __init__(self, root, config, *, accepted=True):
        self.root, self.config, self.calls, self.accepted = root, config, [], accepted

    def architectures(self, path):
        return 'x86_64 arm64\n'

    def __call__(self, command, cwd, **kwargs):
        self.calls.append(command)
        if command[:2] == ['lipo', '-archs']:
            return self.architectures(command[2])
        if command[:2] == ['security', 'find-identity']:
            return self.config['release']['macos']['developer_id']
        if 'archive' in command and command[0] == 'xcodebuild':
            return ''
        if '-exportArchive' in command:
            app = Path(command[command.index('-exportPath') + 1]) / 'App.app'
            (app / 'Contents' / 'MacOS').mkdir(parents=True)
            (app / 'Contents' / 'MacOS' / 'App').write_bytes(b'\xcf\xfa\xed\xfe' + b'binary')
            info = {'CFBundleIdentifier': 'studio.hypertext.example.app', 'CFBundleShortVersionString': '1.2.3', 'CFBundleVersion': '42', 'SUFeedURL': 'https://example.com/appcast.xml', 'SUPublicEDKey': PUB}
            (app / 'Contents' / 'Info.plist').write_bytes(plistlib.dumps(info))
        if command[0] == 'ditto':
            Path(command[-1]).write_bytes(b'zip-final')
        if command[0] == 'hdiutil' or command[1:4] == ['-I', '-m', 'dmgbuild']:
            Path(command[-1]).write_bytes(b'dmg-final')
        if command[:3] == ['xcrun', 'notarytool', 'submit']:
            return json.dumps({'status': 'Accepted' if self.accepted else 'Invalid', 'id': 'request'})
        if command[0].endswith('/sign_update') and '--verify' not in command:
            return base64.b64encode(b'a' * 64).decode()
        if command[0].endswith('/generate_appcast'):
            feed = Path(command[command.index('-o') + 1])
            zipfile = next(Path(command[-1]).glob('*.zip'))
            feed.write_text(f'<rss xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel><item><sparkle:version>42</sparkle:version><sparkle:shortVersionString>1.2.3</sparkle:shortVersionString><enclosure url="https://example.com/releases/{zipfile.name}" length="{zipfile.stat().st_size}" sparkle:edSignature="{base64.b64encode(bytes([97])*64).decode()}" /></item></channel></rss>')
        if command[:2] == ['codesign', '-d']:
            return plistlib.dumps({'com.apple.security.get-task-allow': False}).decode()
        return ''


class MacOSTests(unittest.TestCase):
    def setUp(self):
        mocked=patch('studio.tools.verified_sparkle',side_effect=lambda declared=None:Path(declared))
        mocked.start(); self.addCleanup(mocked.stop)

    def test_missing_sparkle_blocks_before_build(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(macos.MacOSError, 'SPARKLE_PRIVATE_KEY'):
                    macos.prepare(config, component, root / 'out', '1.2.3', 42, 'direct', runner=lambda *a, **k: '')
            self.assertFalse((root / 'out').exists())

    def test_direct_artifacts_notarize_zip_and_dmg_before_signing_final_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            runner = NativeRunner(root, config)
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY': KEY}):
                paths = macos.prepare(config, component, root / 'out', '1.2.3', 42, 'direct', runner=runner)
            self.assertEqual({p.suffix for p in paths}, {'.zip', '.dmg', '.xml'})
            archives = [c[3] for c in runner.calls if c[:3] == ['xcrun', 'notarytool', 'submit']]
            self.assertEqual([Path(p).suffix for p in archives], ['.zip', '.dmg'])
            archive = next(c for c in runner.calls if c[0] == 'xcodebuild' and 'archive' in c)
            self.assertIn('MARKETING_VERSION=1.2.3', archive)
            self.assertIn('CURRENT_PROJECT_VERSION=42', archive)
            self.assertFalse(any(argument.startswith('CODE_SIGN_ENTITLEMENTS=') for argument in archive))
            sign_index = next(i for i,c in enumerate(runner.calls) if c[0].endswith('/sign_update') and '--verify' not in c)
            self.assertGreater(sign_index, max(i for i,c in enumerate(runner.calls) if c[:3] == ['xcrun', 'stapler', 'staple']))
            self.assertNotIn(KEY, str(runner.calls))
            codesign = [c for c in runner.calls if c[0] == 'codesign' and '--sign' in c and not c[-1].endswith('.dmg')]
            self.assertGreaterEqual(len(codesign), 2)
            self.assertTrue(all('runtime' in c and '--timestamp' in c for c in codesign))

    def test_dmg_shows_the_app_beside_an_applications_shortcut(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            runner = NativeRunner(root, config)
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY': KEY}):
                macos.prepare(config, component, root / 'out', '1.2.3', 42, 'direct', runner=runner)
            command = next(c for c in runner.calls if c[1:4] == ['-I', '-m', 'dmgbuild'])
            self.assertEqual(command[-2:], ['App', str(root / 'out' / 'App-1.2.3-42.dmg')])
            layout = json.loads(Path(command[command.index('-s') + 1]).read_text())
            self.assertEqual(layout['title'], 'App')
            self.assertEqual(layout['background'], 'builtin-arrow')
            app, link = layout['contents']
            self.assertTrue(app['path'].endswith('App.app'))
            self.assertEqual((link['type'], link['path'], link['name']), ('link', '/Applications', 'Applications'))
            self.assertEqual(app['y'], link['y'])
            self.assertLess(app['x'], link['x'])
            self.assertEqual((layout['format'], layout['filesystem']), ('ULFO', 'APFS'))
            # The DMG is still signed and notarized after it is laid out.
            dmg_index = runner.calls.index(command)
            self.assertTrue(any(c[0] == 'codesign' and c[-1].endswith('.dmg') for c in runner.calls[dmg_index:]))

    def test_dmg_background_is_a_repository_png(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            (root / 'art').mkdir()
            (root / 'art' / 'dmg.png').write_bytes(b'png')
            facts = {'app_name': 'App', 'dmg_background': 'art/dmg.png'}
            layout = macos.dmg_layout(config, facts, root / 'App.app')
            self.assertEqual(layout['background'], str((root / 'art' / 'dmg.png').resolve()))
            for bad in ('../outside.png', 'art/missing.png', '', 'app.entitlements'):
                with self.assertRaisesRegex(macos.MacOSError, 'dmg_background'):
                    macos.dmg_layout(config, {'app_name': 'App', 'dmg_background': bad}, root / 'App.app')

    def test_direct_profiles_select_native_targets_and_export_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config,component=fixture(root)
            component['direct_provisioning_profiles']={'studio.hypertext.example.app':'Studio App Direct','studio.hypertext.example.app.widget':'Studio Widget Direct'}
            runner=NativeRunner(root,config)
            macos.archive(config,component,root/'archive','1.2.3',42,runner=runner)
            command=next(c for c in runner.calls if 'archive' in c)
            # The engine names each build setting from its bundle, so no product picks one.
            self.assertIn('STUDIO_PROFILE_STUDIO_HYPERTEXT_EXAMPLE_APP=Studio App Direct',command)
            self.assertIn('STUDIO_PROFILE_STUDIO_HYPERTEXT_EXAMPLE_APP_WIDGET=Studio Widget Direct',command)
            options=plistlib.loads((root/'archive/ExportOptions.plist').read_bytes())
            self.assertEqual(options['provisioningProfiles'],{'studio.hypertext.example.app':'Studio App Direct','studio.hypertext.example.app.widget':'Studio Widget Direct'})

    def test_resigning_preserves_resolved_identity_before_leaf_signing_changes_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config,component=fixture(root)
            app=root/'App.app'; (app/'Contents/MacOS').mkdir(parents=True)
            (app/'Contents/MacOS/App').write_bytes(b'\xcf\xfa\xed\xfebinary')
            (app/'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier':'studio.hypertext.example.app'}))
            (app/'Contents/embedded.provisionprofile').write_bytes(b'profile')
            component['direct_provisioning_profiles']={'studio.hypertext.example.app':'Studio App Direct'}
            resolved={'com.apple.security.get-task-allow':False,'com.apple.application-identifier':'TEAM.studio.hypertext.example.app','com.apple.developer.team-identifier':'TEAM'}
            current=dict(resolved); captured=[]
            def runner(command,cwd):
                nonlocal current
                if command[:2]==['security','cms']:
                    return plistlib.dumps({'Name':'Studio App Direct','TeamIdentifier':['TEAM'],'Entitlements':{'com.apple.application-identifier':'TEAM.studio.hypertext.example.app'}}).decode()
                if command[:2]==['codesign','-d']:
                    return plistlib.dumps(current).decode()
                if command[0]=='codesign' and '--force' in command:
                    if '--entitlements' in command:
                        current=plistlib.loads(Path(command[command.index('--entitlements')+1]).read_bytes()); captured.append(dict(current))
                    else:
                        current={}
                return ''
            macos.sign(config,component,app,runner=runner)
            self.assertEqual(captured,[resolved])

    def test_profile_identity_mismatch_blocks_before_resigning(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config,component=fixture(root); app=root/'App.app'; (app/'Contents').mkdir(parents=True)
            (app/'Contents/Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier':'studio.hypertext.example.app'}))
            component['direct_provisioning_profiles']={'studio.hypertext.example.app':'Studio App Direct'}
            calls=[]
            def runner(command,cwd):
                calls.append(command)
                return plistlib.dumps({'com.apple.security.get-task-allow':False,'com.apple.application-identifier':'OTHER.studio.hypertext.example.app','com.apple.developer.team-identifier':'OTHER'}).decode()
            with self.assertRaisesRegex(macos.MacOSError,'signing identity'):
                macos.sign(config,component,app,runner=runner)
            self.assertFalse(any('--force' in command for command in calls))

    def test_notary_rejection_stops_before_appcast(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            runner = NativeRunner(root, config, accepted=False)
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY': KEY}):
                with self.assertRaisesRegex(macos.MacOSError, 'notarization'):
                    macos.prepare(config, component, root / 'out', '1.2.3', 42, 'direct', runner=runner)
            self.assertFalse(any(c[0].endswith('/generate_appcast') for c in runner.calls))

    def test_public_private_mismatch_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            config, component = fixture(Path(directory))
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY': base64.b64encode(b'x' * 96).decode()}):
                with self.assertRaisesRegex(macos.MacOSError, 'public key'):
                    macos.preflight(config, component, runner=lambda *a, **k: '')

    def test_entitlements_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            (root / 'app.entitlements').write_bytes(plistlib.dumps({'com.apple.security.get-task-allow': True}))
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY': KEY}):
                with self.assertRaisesRegex(macos.MacOSError, 'get-task-allow'):
                    macos.preflight(config, component, runner=lambda *a, **k: '')

    def test_root_product_facts_are_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, component = fixture(root)
            facts = component.pop('macos')
            component.update(app_name=facts['app_name'],bundle_id=facts['bundle_id'],entitlements={'direct':facts['entitlements']},nested_binaries={})
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY': KEY}):
                result = macos.preflight(config,component,runner=NativeRunner(root,config))
            self.assertEqual(result['signing'],'passed')

    def test_entitlements_in_signed_app_must_match_declaration(self):
        class WrongEntitlements(NativeRunner):
            def __call__(self,command,cwd,**kwargs):
                if command[:2]==['codesign','-d']:
                    return plistlib.dumps({'com.apple.security.get-task-allow':False}).decode()
                return super().__call__(command,cwd,**kwargs)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config,component = fixture(root)
            (root / 'app.entitlements').write_bytes(plistlib.dumps({'com.apple.security.get-task-allow':False,'com.apple.security.automation.apple-events':True}))
            with patch.dict(os.environ, {'SPARKLE_PRIVATE_KEY':KEY}):
                with self.assertRaisesRegex(macos.MacOSError,'declared entitlements'):
                    macos.prepare(config,component,root/'out','1.2.3',42,runner=WrongEntitlements(root,config))

    def test_profile_build_setting_derives_from_the_bundle(self):
        self.assertEqual(macos.profile_setting('studio.hypertext.apps.curfew'), 'STUDIO_PROFILE_STUDIO_HYPERTEXT_APPS_CURFEW')
        self.assertEqual(macos.profile_setting('studio.hypertext.example.helper'), 'STUDIO_PROFILE_STUDIO_HYPERTEXT_EXAMPLE_HELPER')

    def test_every_release_archive_is_universal(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config,component=fixture(root)
            runner=NativeRunner(root,config)
            macos.archive(config,component,root/'archive','1.2.3',42,runner=runner)
            command=next(c for c in runner.calls if c[0]=='xcodebuild' and 'archive' in c)
            self.assertIn('ARCHS=arm64 x86_64',command)
            self.assertIn('ONLY_ACTIVE_ARCH=NO',command)

    def test_every_executable_in_the_app_needs_both_slices(self):
        class ThinHelper(NativeRunner):
            def __call__(self, command, cwd, **kwargs):
                result = super().__call__(command, cwd, **kwargs)
                if '-exportArchive' in command:
                    tool = Path(command[command.index('-exportPath') + 1]) / 'App.app/Contents/Resources/app-ctl'
                    tool.parent.mkdir(parents=True)
                    tool.write_bytes(b'\xcf\xfa\xed\xfe' + b'tool')
                return result

            def architectures(self, path):
                return 'arm64\n' if path.endswith('app-ctl') else 'x86_64 arm64\n'

        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); config,component=fixture(root)
            with self.assertRaisesRegex(macos.MacOSError,'universal.*Contents/Resources/app-ctl'):
                macos.archive(config,component,root/'archive','1.2.3',42,runner=ThinHelper(root,config))


class EntitlementExpansionTests(unittest.TestCase):
    def test_expands_app_identifier_prefix_without_mutating_other_values(self):
        from studio.macos import resolve_entitlements
        declared = {
            'keychain-access-groups': ['$(AppIdentifierPrefix)studio.hypertext.curfew'],
            'com.apple.security.application-groups': ['group.studio.hypertext.apps.curfew'],
            'com.apple.security.app-sandbox': False,
        }
        resolved = resolve_entitlements(declared, 'T95VDD3A4W')
        self.assertEqual(resolved['keychain-access-groups'], ['T95VDD3A4W.studio.hypertext.curfew'])
        self.assertEqual(resolved['com.apple.security.application-groups'], ['group.studio.hypertext.apps.curfew'])
        self.assertFalse(resolved['com.apple.security.app-sandbox'])


class CodeTargetsAndNotarizeTests(unittest.TestCase):
    def test_code_targets_signs_saver_bundle_after_its_nested_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            saver = app / 'Contents/Resources/Curfew.saver'
            macho = saver / 'Contents/MacOS/Curfew'
            nested_bundle = saver / 'Contents/Resources/CurfewKit.bundle'
            nested_fw = saver / 'Contents/Frameworks/CurfewKit.framework'
            macho.parent.mkdir(parents=True)
            nested_bundle.mkdir(parents=True)
            nested_fw.mkdir(parents=True)
            macho.write_bytes(b'\xcf\xfa\xed\xfe' + b'saver')

            targets = macos._code_targets(app)
            self.assertIn(saver, targets)
            saver_index = targets.index(saver)
            self.assertLess(targets.index(macho), saver_index)
            self.assertLess(targets.index(nested_bundle), saver_index)
            self.assertLess(targets.index(nested_fw), saver_index)

    def test_notarize_rejection_fetches_and_reports_notarytool_log(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, _ = fixture(root)
            artifact = root / 'App.zip'
            artifact.write_bytes(b'zip')
            calls = []

            def runner(command, cwd):
                calls.append(command)
                if command[:3] == ['xcrun', 'notarytool', 'submit']:
                    return json.dumps({'status': 'Invalid', 'id': 'req-123'})
                if command[:4] == ['xcrun', 'notarytool', 'log', 'req-123']:
                    return json.dumps({'issues': [{'message': 'The signature of the binary is invalid.'}]})
                raise AssertionError(f'Unexpected command: {command}')

            with self.assertRaisesRegex(macos.MacOSError, r'status=Invalid, request=req-123.*signature of the binary is invalid'):
                macos.notarize(config, artifact, runner=runner)
            self.assertEqual([c[:4] for c in calls], [
                ['xcrun', 'notarytool', 'submit', str(artifact)],
                ['xcrun', 'notarytool', 'log', 'req-123'],
            ])

    def test_notarize_rejection_still_raises_when_log_fetch_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, _ = fixture(root)
            artifact = root / 'App.zip'
            artifact.write_bytes(b'zip')

            def runner(command, cwd):
                if command[:3] == ['xcrun', 'notarytool', 'submit']:
                    return json.dumps({'status': 'Invalid', 'id': 'req-456'})
                if command[:4] == ['xcrun', 'notarytool', 'log', 'req-456']:
                    raise RuntimeError('network down')
                raise AssertionError(f'Unexpected command: {command}')

            with self.assertRaisesRegex(macos.MacOSError, r'status=Invalid, request=req-456'):
                macos.notarize(config, artifact, runner=runner)

    def test_xcodebuild_failure_reports_sanitized_diagnostic_lines(self):
        secret_key = 'PRIVATE-KEY-MATERIAL-VALUE'
        secret_pw = 'CERT-PASS-999'
        env = {
            **os.environ,
            'APPLE_API_PRIVATE_KEY': secret_key,
            'APPLE_CERTIFICATE_PASSWORD': secret_pw,
            'GH_TOKEN': 'ghs_secret_token_value',
        }
        lines = [
            'CompileSwift normal arm64 Foo.swift',
            *[f'error: early issue {i}' for i in range(18)],
            f'CodeSign failed with key {secret_key} and password {secret_pw}',
            'No provisioning profile matches studio.hypertext.apps.curfew (ghs_secret_token_value)',
            'fatal error: could not build module CurfewKit',
            '** ARCHIVE FAILED **',
            '** EXPORT FAILED **',
        ]
        completed = subprocess.CompletedProcess(
            ['xcodebuild', 'archive'],
            65,
            stdout='\n'.join(lines[:10]),
            stderr='\n'.join(lines[10:]),
        )
        with patch('studio.macos.subprocess.run', return_value=completed):
            with self.assertRaises(macos.MacOSError) as ctx:
                macos.execute(['xcodebuild', '-scheme', 'Curfew', 'archive'], Path('.'), env=env)
        message = str(ctx.exception)
        self.assertIn('Native tool failed: xcodebuild (exit 65)', message)
        self.assertIn('No provisioning profile matches studio.hypertext.apps.curfew', message)
        self.assertIn('fatal error: could not build module CurfewKit', message)
        self.assertIn('** ARCHIVE FAILED **', message)
        self.assertIn('** EXPORT FAILED **', message)
        self.assertIn('[REDACTED]', message)
        self.assertNotIn(secret_key, message)
        self.assertNotIn(secret_pw, message)
        self.assertNotIn('ghs_secret_token_value', message)
        self.assertNotIn('CompileSwift normal arm64 Foo.swift', message)
        self.assertNotIn('error: early issue 0', message)
        detail = message.split('\n', 1)[1]
        self.assertLessEqual(len(detail.splitlines()), 15)
        self.assertLessEqual(len(detail), 2000)

    def test_xcodebuild_failure_bounds_long_diagnostic_output(self):
        long_lines = [f'error: {"x" * 300} #{i}' for i in range(10)]
        completed = subprocess.CompletedProcess(
            ['xcodebuild', 'archive'], 65, stdout='', stderr='\n'.join(long_lines)
        )
        with patch('studio.macos.subprocess.run', return_value=completed):
            with self.assertRaises(macos.MacOSError) as ctx:
                macos.execute(['xcodebuild', 'archive'], Path('.'), env={})
        detail = str(ctx.exception).split('\n', 1)[1]
        self.assertLessEqual(len(detail), 2000)
        self.assertIn('#9', detail)

    def test_non_xcodebuild_failure_suppresses_output(self):
        completed = subprocess.CompletedProcess(
            ['security', 'import'], 1, stdout='error: leaked stdout', stderr='error: leaked stderr'
        )
        with patch('studio.macos.subprocess.run', return_value=completed):
            with self.assertRaises(macos.MacOSError) as ctx:
                macos.execute(['security', 'import'], Path('.'))
        self.assertEqual(str(ctx.exception), 'Native tool failed: security (exit 1)')
