"""The shared Apple lint rules never rewrite valid code into code that fails to compile."""
from importlib import resources
import re
import unittest

import yaml

from studio import toolchains


def swiftformat_options():
    text = resources.files('studio').joinpath('lint', 'swiftformat').read_text()
    return [line.split() for line in text.splitlines() if line.strip() and not line.startswith('#')]


class AppleLintRuleTests(unittest.TestCase):
    def test_swiftformat_skips_rules_whose_rewrites_change_meaning(self):
        disabled = {rule for option in swiftformat_options() if option[0] == '--disable' for rule in option[1].split(',')}
        # trailingClosures cannot see which parameter a trailing closure backward-matches,
        # and conditionalAssignment keeps a `var` the compiler then flags as never mutated.
        self.assertLessEqual({'trailingClosures', 'conditionalAssignment'}, disabled)

    def test_swiftformat_pin_parses_closures_that_expect_throws_and_nests_no_require(self):
        # 0.64.7 stopped noForceUnwrapInTests nesting #require, and 0.64.8 parses
        # `{ (x: T) throws in #expect(throws:) ... }` that 0.64.1 rejected.
        version = tuple(int(part) for part in toolchains.load()['swiftformat']['version'].split('.'))
        self.assertGreaterEqual(version, (0, 64, 8))
        for platform in ('darwin-arm64', 'linux-x64', 'linux-arm64'):
            self.assertIn('/' + toolchains.load()['swiftformat']['version'] + '/', toolchains.asset('swiftformat', platform)['url'])

    def test_swiftlint_skips_redundant_sendable(self):
        # Its correction removes a Sendable that a conformance declared in another file needs.
        rules = yaml.safe_load(resources.files('studio').joinpath('lint', 'swiftlint.yml').read_text()) or {}
        self.assertIn('redundant_sendable', rules.get('disabled_rules', []))
        self.assertNotIn('redundant_sendable', rules.get('opt_in_rules', []))


class WebLintRuleTests(unittest.TestCase):
    def test_eslint_bans_nested_inline_object_types(self):
        config = resources.files('studio').joinpath('lint', 'eslint.config.mjs').read_text()
        self.assertIn('NO_NESTED_INLINE_OBJECT_TYPE', config)
        self.assertIn(
            ':matches(TSInterfaceBody, TSTypeAliasDeclaration :matches(TSPropertySignature, TSIndexSignature, TSMethodSignature)) TSTypeLiteral',
            config,
        )
        self.assertIn("'no-restricted-syntax': ['error', NO_NESTED_INLINE_OBJECT_TYPE]", config)

    def test_eslint_enforces_inverted_pyramid_ordering_via_perfectionist(self):
        config = resources.files('studio').joinpath('lint', 'eslint.config.mjs').read_text()
        self.assertIn("import perfectionist from 'eslint-plugin-perfectionist';", config)
        self.assertIn('INVERTED_PYRAMID_MODULE_ORDER', config)
        self.assertIn("'perfectionist/sort-modules': ['error', INVERTED_PYRAMID_MODULE_ORDER]", config)
        self.assertIn("eslint_perfectionist", toolchains.load())


if __name__ == '__main__':
    unittest.main()
