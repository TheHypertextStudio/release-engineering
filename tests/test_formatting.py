"""./run format: one formatter per language, pinned and styled only by the standard."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from studio import formatting, toolchains

ROOT = Path(__file__).resolve().parents[1]
# Stands in for every real formatter: it strips trailing spaces from each file it is given.
FAKE = '''
import sys
from pathlib import Path
for name in sys.argv[1:]:
    path = Path(name)
    lines = path.read_text().split("\\n")
    path.write_text("\\n".join(line.rstrip() for line in lines))
'''


def git(root, *args, **kwargs):
    return subprocess.run(['git', *args], cwd=root, check=True, capture_output=True, **kwargs).stdout


class Repository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        git(self.root, 'init', '--quiet', '--initial-branch=main')
        git(self.root, 'config', 'user.name', 'Dev')
        git(self.root, 'config', 'user.email', 'dev@hypertext.studio')
        git(self.root, 'config', 'commit.gpgsign', 'false')
        self.fake = self.root.parent / (self.root.name + '-fake.py')
        self.fake.write_text(FAKE)
        self.addCleanup(self.fake.unlink)
        patcher = patch('studio.formatting.formatter', side_effect=lambda tool: [sys.executable, str(self.fake)])
        self.formatter = patcher.start()
        self.addCleanup(patcher.stop)
        # The suite itself runs in GitHub Actions, whose pull request event names commits
        # this scratch repository does not have; each test opts into that event explicitly.
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for key in [key for key in os.environ if key.startswith('GITHUB_')]:
            del os.environ[key]

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def commit(self, *names):
        git(self.root, 'add', *names)
        git(self.root, 'commit', '--quiet', '--no-verify', '-m', 'chore(app): Seed\n\nSeed the fixture.')

    def staged(self, name):
        return git(self.root, 'show', ':' + name).decode()


class StagedTests(Repository):
    def test_formats_the_staged_version_and_keeps_unstaged_edits(self):
        self.write('app.js', 'one\n')
        self.commit('app.js')
        self.write('app.js', 'one   \ntwo\n')
        git(self.root, 'add', 'app.js')
        self.write('app.js', 'one   \ntwo\nunstaged   \n')
        self.assertEqual(formatting.main(['--staged'], root=self.root), 0)
        self.assertEqual(self.staged('app.js'), 'one\ntwo\n')
        self.assertEqual((self.root / 'app.js').read_text(), 'one\ntwo\nunstaged   \n')

    def test_fully_staged_file_is_formatted_in_the_working_tree_too(self):
        self.write('notes.md', 'hello   \n')
        git(self.root, 'add', 'notes.md')
        self.assertEqual(formatting.main(['--staged'], root=self.root), 0)
        self.assertEqual(self.staged('notes.md'), 'hello\n')
        self.assertEqual((self.root / 'notes.md').read_text(), 'hello\n')

    def test_files_no_formatter_claims_and_opted_out_files_are_untouched(self):
        self.write('.gitattributes', 'vendor/** -format\n')
        self.write('notes.txt', 'plain   \n')
        self.write('vendor/lib.js', 'kept   \n')
        self.write('pnpm-lock.yaml', 'lock:   \n')
        git(self.root, 'add', '.')
        self.assertEqual(formatting.main(['--staged'], root=self.root), 0)
        self.assertEqual(self.staged('notes.txt'), 'plain   \n')
        self.assertEqual(self.staged('vendor/lib.js'), 'kept   \n')
        self.assertEqual(self.staged('pnpm-lock.yaml'), 'lock:   \n')

    def test_generated_sources_are_untouched(self):
        self.write('studio.yaml', 'schema: 1\ngenerated: [src/protocol/validators.js, public/bundles]\n')
        for name in ('src/protocol/validators.js', 'public/bundles/app.js', 'generated/typescript/index.ts',
                     'apps/web/.astro/types.d.ts', 'worker-configuration.d.ts', 'src/api.gen.ts'):
            self.write(name, 'kept   \n')
        self.write('src/app.js', 'one   \n')
        git(self.root, 'add', '.')
        self.assertEqual(formatting.main(['--staged'], root=self.root), 0)
        self.assertEqual(self.staged('src/app.js'), 'one\n')
        for name in ('src/protocol/validators.js', 'public/bundles/app.js', 'generated/typescript/index.ts',
                     'apps/web/.astro/types.d.ts', 'worker-configuration.d.ts', 'src/api.gen.ts'):
            self.assertEqual(self.staged(name), 'kept   \n', name)

    def test_docs_json_beside_docs_site_json_is_skipped_and_standalone_is_formatted(self):
        self.write('docs/docs.site.json', '{}\n')
        self.write('docs/docs.json', 'kept   \n')
        self.write('docs.site.json', '{}\n')
        self.write('docs.json', 'root kept   \n')
        self.write('standalone/docs.json', 'fix   \n')
        self.write('other/sub/docs.json', 'sub fix   \n')
        self.write('other/docs.site.json', '{}\n')
        git(self.root, 'add', '.')
        self.assertEqual(formatting.main(['--staged'], root=self.root), 0)
        self.assertEqual(self.staged('docs/docs.json'), 'kept   \n')
        self.assertEqual(self.staged('docs.json'), 'root kept   \n')
        self.assertEqual(self.staged('standalone/docs.json'), 'fix\n')
        self.assertEqual(self.staged('other/sub/docs.json'), 'sub fix\n')

    def test_each_language_goes_to_its_standard_formatter(self):
        for name in ('a.swift', 'b.kt', 'c.py', 'd.ts', 'e.yml'):
            self.write(name, 'x   \n')
        git(self.root, 'add', '.')
        formatting.main(['--staged'], root=self.root)
        self.assertEqual(sorted(call.args[0] for call in self.formatter.call_args_list),
                         ['ktlint', 'prettier', 'ruff', 'swiftformat'])

    def test_post_commit_reapplies_formatting_after_a_commit_with_paths(self):
        self.write('app.js', 'one\n')
        self.commit('app.js')
        old = git(self.root, 'rev-parse', ':app.js').decode().strip()
        new = git(self.root, 'hash-object', '-w', '--stdin', input=b'formatted\n').decode().strip()
        pending = Path(git(self.root, 'rev-parse', '--absolute-git-dir').decode().strip()) / 'hypertext-format-pending.json'
        pending.write_text(json.dumps([['100644', old, new, 'app.js']]))
        self.assertEqual(formatting.main(['--post-commit'], root=self.root), 0)
        self.assertEqual(self.staged('app.js'), 'formatted\n')
        self.assertFalse(pending.exists())


class CheckTests(Repository):
    def test_unformatted_tracked_files_fail_and_formatted_ones_pass(self):
        self.write('app.js', 'one   \n')
        self.commit('app.js')
        self.assertEqual(formatting.main(['--check'], root=self.root), 1)
        self.write('app.js', 'one\n')
        self.commit('app.js')
        self.assertEqual(formatting.main(['--check'], root=self.root), 0)

    def test_a_base_limits_the_check_to_files_changed_since_it(self):
        self.write('old.js', 'legacy   \n')
        self.commit('old.js')
        base = git(self.root, 'rev-parse', 'HEAD').decode().strip()
        self.write('new.js', 'clean\n')
        self.commit('new.js')
        self.assertEqual(formatting.main(['--check', base], root=self.root), 0)
        self.write('new.js', 'dirty   \n')
        self.commit('new.js')
        self.assertEqual(formatting.main(['--check', base], root=self.root), 1)

    def test_check_skips_docs_json_beside_docs_site_json_and_flags_standalone(self):
        self.write('path/to/docs.site.json', '{}\n')
        self.write('path/to/docs.json', 'generated   \n')
        self.commit('path/to/docs.site.json', 'path/to/docs.json')
        self.assertEqual(formatting.main(['--check'], root=self.root), 0)
        base = git(self.root, 'rev-parse', 'HEAD').decode().strip()
        self.write('path/to/docs.json', 'changed generated   \n')
        self.commit('path/to/docs.json')
        self.assertEqual(formatting.main(['--check', base], root=self.root), 0)
        self.write('standalone/docs.json', 'unformatted   \n')
        self.commit('standalone/docs.json')
        self.assertEqual(formatting.main(['--check'], root=self.root), 1)
        self.assertEqual(formatting.main(['--check', base], root=self.root), 1)

    def test_the_check_passes_on_what_format_just_wrote(self):
        # `git checkout REV -- PATH` stages the file it restores, so its index copy stays unformatted.
        self.write('src/page.astro', 'one\n')
        self.commit('src/page.astro')
        self.write('src/page.astro', 'one   \n')
        git(self.root, 'add', 'src/page.astro')
        self.assertEqual(formatting.main(['--check'], root=self.root), 1)
        self.assertEqual(formatting.main([], root=self.root), 0)
        self.assertEqual(formatting.main(['--check'], root=self.root), 0)

    def test_a_formatter_that_cannot_be_prepared_fails_the_check(self):
        self.write('app.js', 'one\n')
        self.commit('app.js')
        self.formatter.side_effect = formatting.Unavailable('Node.js is not installed')
        self.assertEqual(formatting.main(['--check'], root=self.root), 2)

    def test_in_github_actions_the_check_compares_against_the_pull_request_base(self):
        self.write('old.js', 'legacy   \n')
        self.commit('old.js')
        base = git(self.root, 'rev-parse', 'HEAD').decode().strip()
        self.write('new.js', 'clean\n')
        self.commit('new.js')
        head = git(self.root, 'rev-parse', 'HEAD').decode().strip()
        event = self.root.parent / (self.root.name + '-event.json')
        event.write_text(json.dumps({'pull_request': {'base': {'sha': base}, 'head': {'sha': head}}}))
        self.addCleanup(event.unlink)
        environment = {'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'pull_request', 'GITHUB_EVENT_PATH': str(event)}
        with patch.dict(os.environ, environment):
            self.assertEqual(formatting.main(['--check'], root=self.root), 0)


class InstallTests(Repository):
    def test_install_prepares_every_formatter_the_repository_uses_and_no_other(self):
        for name in ('src/App.kt', 'README.md', 'build/generated.py'):
            self.write(name, 'x\n')
        self.commit('src/App.kt', 'README.md', 'build/generated.py')
        self.assertEqual(formatting.main(['--install'], root=self.root), 0)
        self.assertEqual([call.args[0] for call in self.formatter.call_args_list], ['ktlint', 'prettier'])

    def test_install_fails_when_a_formatter_cannot_be_prepared(self):
        self.write('app.js', 'one\n')
        self.commit('app.js')
        self.formatter.side_effect = formatting.Unavailable('timed out')
        self.assertEqual(formatting.main(['--install'], root=self.root), 2)


class FixTests(Repository):
    def test_plain_format_rewrites_working_files(self):
        self.write('src/app.ts', 'one   \n')
        self.assertEqual(formatting.main([], root=self.root), 0)
        self.assertEqual((self.root / 'src/app.ts').read_text(), 'one\n')

    def test_format_fix_skips_docs_json_beside_docs_site_json_and_formats_standalone(self):
        self.write('path/to/docs.site.json', '{}\n')
        self.write('path/to/docs.json', 'generated   \n')
        self.write('standalone/docs.json', 'unformatted   \n')
        self.assertEqual(formatting.main([str(self.root / 'path/to/docs.json')], root=self.root), 0)
        self.assertEqual((self.root / 'path/to/docs.json').read_text(), 'generated   \n')
        self.assertEqual(formatting.main([], root=self.root), 0)
        self.assertEqual((self.root / 'path/to/docs.json').read_text(), 'generated   \n')
        self.assertEqual((self.root / 'standalone/docs.json').read_text(), 'unformatted\n')


class StandardOwnershipTests(unittest.TestCase):
    def test_formatter_commands_use_the_pinned_tools_and_shared_style(self):
        with patch('studio.toolchains._install_binary', side_effect=lambda name: Path('/tools') / name), \
                patch('studio.toolchains._pinned_java', return_value='/jdk/bin/java'), \
                patch('studio.toolchains._install_prettier', return_value=Path('/tools/prettier/node_modules/prettier/bin/prettier.cjs')), \
                patch('studio.toolchains.prettier_plugins', side_effect=lambda modules: ['--plugin', f'{modules}/astro.js']), \
                patch('studio.toolchains.lint_config', side_effect=lambda name: '/standard/' + name):
            swift = toolchains.formatter('swiftformat')
            ruff = toolchains.formatter('ruff')
            kotlin = toolchains.formatter('ktlint')
            prettier = toolchains.formatter('prettier')
        self.assertEqual(swift[:3], ['/tools/swiftformat', '--config', '/standard/swiftformat'])
        self.assertIn('/standard/ruff.toml', ruff)
        self.assertIn('/standard/ktlint.editorconfig', kotlin)
        self.assertIn('/standard/prettier.config.mjs', prettier)
        self.assertIn('--no-editorconfig', prettier)
        # Astro components format with the pinned plugin, installed beside the pinned Prettier.
        self.assertEqual(prettier[prettier.index('--plugin') + 1], '/tools/prettier/node_modules/astro.js')
        self.assertEqual(formatting.CLAIMS['astro'], 'prettier')

    def test_ktlint_runs_its_jar_on_the_pinned_java_not_its_shell_header(self):
        pin = toolchains.load()['java']['version'].split('+')[0]
        for found, expected in (('', '/cache/jdk/bin/java'), ('openjdk version ".ea" 2026', '/cache/jdk/bin/java'),
                                (f'openjdk version "{pin}" 2025-10-21 LTS', '/usr/bin/java')):
            with patch('studio.toolchains._install_binary', side_effect=lambda name: Path('/tools') / name), \
                    patch('studio.toolchains.lint_config', side_effect=lambda name: '/standard/' + name), \
                    patch('studio.toolchains._probe', return_value=found), \
                    patch('studio.toolchains.shutil.which', return_value='/usr/bin/java'), \
                    patch('studio.toolchains._install_java', return_value=Path('/cache/jdk')):
                command = toolchains.formatter('ktlint')
            self.assertEqual(command[:4], [expected, '-Xmx512m', '-jar', '/tools/ktlint'], found)

    def test_the_check_runs_the_formatter_invocation_with_check_in_place_of_write(self):
        with patch('studio.toolchains._install_prettier', return_value=Path('/tools/prettier/node_modules/prettier/bin/prettier.cjs')), \
                patch('studio.toolchains.prettier_plugins', side_effect=lambda modules: ['--plugin', f'{modules}/astro.js']), \
                patch('studio.toolchains.lint_config', side_effect=lambda name: '/standard/' + name):
            write = toolchains.formatter('prettier')
            check = toolchains.formatter('prettier', check=True)
        self.assertEqual(check, [argument if argument != '--write' else '--check' for argument in write])

    def test_the_formatter_module_carries_no_version_digest_or_style_of_its_own(self):
        source = (ROOT / 'studio/formatting.py').read_text()
        self.assertIsNone(re.search(r'\b\d+\.\d+\.\d+\b', source))
        self.assertIsNone(re.search(r'\b[0-9a-f]{64}\b', source))
        for option in ('printWidth', 'singleQuote', 'trailingComma', 'line-length', 'indent'):
            self.assertNotIn(option, source)

    def test_every_formatter_is_pinned_in_the_toolchain_file(self):
        pins = toolchains.load()
        for name in ('swiftformat', 'ktlint', 'ruff'):
            self.assertIn(name, pins)
        self.assertIn('prettier', pins)
        for name in formatting.FORMATTERS:
            self.assertIn(name, pins)


if __name__ == '__main__':
    unittest.main()


class PrettierPluginTests(unittest.TestCase):
    def test_plugins_load_from_their_package_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / 'prettier-plugin-astro'
            package.mkdir()
            (package / 'package.json').write_text(json.dumps({'name': 'prettier-plugin-astro', 'main': 'dist/index.js'}))
            self.assertEqual(toolchains.prettier_plugins(folder), ['--plugin', str(package / 'dist/index.js')])

    def test_the_plugin_is_pinned_and_installed_with_both_prettiers(self):
        pins = toolchains.load()
        self.assertRegex(pins['prettier_astro'], r'^\d+\.\d+\.\d+$')
        self.assertEqual(toolchains._node_tools_manifest(pins)['dependencies']['prettier-plugin-astro'], pins['prettier_astro'])
