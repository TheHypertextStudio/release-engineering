import json
import os
import tempfile
import re
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import toolchains

ROOT = Path(__file__).resolve().parents[1]


class ToolchainPinTests(unittest.TestCase):
    def test_one_file_pins_every_standard_tool_exactly(self):
        pins = toolchains.load()
        # Versions change only in studio/toolchains.json; these checks hold the shape.
        self.assertRegex(pins['xcode'], r'^\d+\.\d+$')
        for value in (pins['swiftformat']['version'], pins['node'], pins['pnpm'], pins['python']):
            self.assertRegex(value, r'^\d+\.\d+\.\d+$')
        self.assertEqual(pins['java']['distribution'], 'temurin')
        self.assertTrue(pins['java']['version'].startswith('21.'))
        for name in ('swiftlint', 'turbo', 'wrangler', 'ktlint', 'gradle', 'kotlin', 'android_gradle_plugin', 'eslint', 'prettier'):
            value = pins[name]['version'] if isinstance(pins[name], dict) else pins[name]
            self.assertRegex(value, r'^\d+\.\d+\.\d+$', name)
        for name in ('swiftformat', 'swiftlint', 'ktlint'):
            self.assertRegex(pins[name]['sha256'], r'^[0-9a-f]{64}$')
            self.assertTrue(pins[name]['url'].startswith('https://github.com/'))

    def test_formatters_have_a_verified_build_for_each_ci_and_developer_platform(self):
        pins = toolchains.load()
        self.assertRegex(pins['ruff']['version'], r'^\d+\.\d+\.\d+$')
        for name in ('swiftformat', 'ruff'):
            for platform in ('darwin-arm64', 'linux-x64'):
                with self.subTest(name=name, platform=platform):
                    asset = toolchains.asset(name, platform)
                    self.assertRegex(asset['sha256'], r'^[0-9a-f]{64}$')
                    self.assertTrue(asset['url'].startswith('https://github.com/'))
                    self.assertIn(pins[name]['version'], asset['url'])

    def test_platform_builds_install_the_named_archive_member(self):
        import hashlib, io, tarfile
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w:gz') as archive:
            body = b'#!/bin/sh\necho tool\n'
            info = tarfile.TarInfo('tool-x86_64-unknown-linux-gnu/tool')
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
        archive = data.getvalue()
        pins = {'tool': {'version': '1.0.0', 'binary': 'tool', 'platforms': {'linux-x64': {
            'url': 'https://github.com/example/tool/releases/download/1.0.0/tool.tar.gz',
            'sha256': hashlib.sha256(archive).hexdigest()}}}}
        with tempfile.TemporaryDirectory() as folder, \
                patch('studio.toolchains.load', return_value=pins), \
                patch('studio.toolchains._platform', return_value=('linux', 'x64')), \
                patch('studio.toolchains._download', return_value=archive), \
                patch.dict('os.environ', {'XDG_CACHE_HOME': folder}):
            binary = toolchains._install_binary('tool')
            self.assertEqual(binary.read_bytes(), b'#!/bin/sh\necho tool\n')
            self.assertTrue(os.access(binary, os.X_OK))

    def test_downloads_use_curl_when_python_has_no_certificate_store(self):
        # python.org's macOS Python ships without CA certificates until its installer script runs.
        import ssl
        from urllib.error import URLError
        failure = URLError(ssl.SSLCertVerificationError('unable to get local issuer certificate'))
        completed = subprocess.CompletedProcess([], 0, stdout=b'bytes', stderr=b'')
        with patch('studio.toolchains.urlopen', side_effect=failure), \
                patch('studio.toolchains.subprocess.run', return_value=completed) as run:
            self.assertEqual(toolchains._download('https://github.com/example/tool'), b'bytes')
        self.assertEqual(run.call_args.args[0][0], 'curl')

    def test_downloaded_tool_must_match_its_pinned_digest(self):
        with patch('studio.toolchains._download', return_value=b'tampered'):
            with self.assertRaisesRegex(ValueError, 'SHA-256'):
                toolchains.fetch_verified('https://example.invalid/tool', '0' * 64)

    def test_github_outputs_flatten_versions_for_workflow_setup_actions(self):
        outputs = toolchains.github_outputs()
        pins = toolchains.load()
        self.assertEqual(outputs['node'], pins['node'])
        self.assertEqual(outputs['python'], pins['python'])
        self.assertEqual(outputs['java_distribution'], pins['java']['distribution'])
        self.assertEqual(outputs['xcode'], pins['xcode'])

    def test_doctor_rejects_any_version_other_than_the_pin(self):
        def fake(command):
            return {'node': 'v22.1.0', 'pnpm': '12.11.2'}.get(command[0], '')
        report = toolchains.version_report({'node', 'pnpm'}, probe=fake)
        self.assertFalse(report['version:node'])
        self.assertTrue(report['version:pnpm'])

    def test_no_other_file_in_this_repository_pins_a_standard_version(self):
        pins = toolchains.load()
        literals = {pins['node'], pins['pnpm'], pins['python'], pins['swiftformat']['version']}
        offenders = []
        for path in [*ROOT.glob('.github/workflows/*.yml'), *ROOT.glob('templates/*'), *ROOT.glob('studio/*.py')]:
            text = path.read_text()
            offenders += [f'{path.name}:{value}' for value in literals if re.search(r'(?<![\d.])' + re.escape(value) + r'(?![\d.])', text)]
        self.assertEqual(offenders, [])


if __name__ == '__main__':
    unittest.main()
