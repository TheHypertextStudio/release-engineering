"""The dotnet kind: a .NET project checked, tested and built on a hosted Windows lane."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio import toolchains
from studio.config import load_config
from studio.conformance import check, template
from studio.lifecycle import check_commands, native_command
from studio.plan import outputs, plan
from readme_fixture import README

PRODUCT = '''schema: 1
product: curfew-protocols
repository: TheHypertextStudio/curfew-protocols
owner_repository: TheHypertextStudio/curfew-protocols
components:
  - id: windows
    kind: dotnet
    path: tests/dotnet
release: {}
'''


class DotnetTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / 'tests/dotnet').mkdir(parents=True)
        (self.root / 'tests/dotnet/Decoder.csproj').write_text('<Project Sdk="Microsoft.NET.Sdk" />\n')
        (self.root / 'studio.yaml').write_text(PRODUCT)
        self.config = load_config(self.root / 'studio.yaml')
        self.component = self.config.components[0]

    def test_the_sdk_is_pinned_once(self):
        self.assertRegex(toolchains.load()['dotnet'], r'^10\.\d+\.\d+$')
        self.assertEqual(toolchains.github_outputs()['dotnet'], toolchains.load()['dotnet'])
        self.assertIn('dotnet', toolchains.required_tools({'dotnet'}))

    def test_dotnet_lanes_run_on_a_hosted_windows_runner(self):
        lane = plan(self.config)['lanes'][0]
        self.assertEqual((lane['runner'], lane['dotnet'], lane['node'], lane['apple']), ('windows-latest', True, False, False))

    def test_the_plan_publishes_the_sdk_version_for_setup_dotnet(self):
        self.assertEqual(json.loads(outputs(self.config)['lanes'])[0]['dotnet'], True)

    def test_checks_verify_formatting_then_test_with_warnings_as_errors(self):
        self.assertEqual(check_commands(self.component, self.root / 'tests/dotnet'), [
            ['dotnet', 'format', '--verify-no-changes'],
            ['dotnet', 'test', '--configuration', 'Release', '-warnaserror', '-maxcpucount:2']])

    def test_setup_restores_and_build_compiles_release(self):
        self.assertEqual(native_command(self.component, 'setup'), ['dotnet', 'restore'])
        self.assertEqual(native_command(self.component, 'build'),
                         ['dotnet', 'build', '--configuration', 'Release', '-warnaserror', '-maxcpucount:2'])

    def conform(self):
        (self.root / '.github/workflows').mkdir(parents=True, exist_ok=True)
        (self.root / '.github/workflows/studio.yml').write_bytes(template('studio.yml'))
        (self.root / 'README.md').write_text(README)
        (self.root / 'run').write_bytes(template('run'))
        (self.root / 'run').chmod(0o755)
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        return check(self.config)

    def test_global_json_may_not_pin_another_sdk(self):
        path = self.root / 'tests/dotnet/global.json'
        path.write_text(json.dumps({'sdk': {'version': '9.0.100'}}))
        with self.assertRaisesRegex(ValueError, '9.0.100'):
            self.conform()
        path.write_text(json.dumps({'sdk': {'version': toolchains.load()['dotnet']}, 'test': {'runner': 'Microsoft.Testing.Platform'}}))
        self.assertEqual(self.conform(), {'status': 'passed'})


if __name__ == '__main__':
    unittest.main()
