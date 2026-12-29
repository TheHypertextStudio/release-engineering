// The Studio ESLint standard for every web and service product. The engine
// installs this file beside its pinned dependencies, so imports resolve there.
// It writes one small config per component that calls studio() with the
// component's kind and the frameworks its studio.yaml declares.
import js from '@eslint/js';
import react from '@eslint-react/eslint-plugin';
import next from '@next/eslint-plugin-next';
import astro from 'eslint-plugin-astro';
import jsxA11y from 'eslint-plugin-jsx-a11y-x';
import perfectionist from 'eslint-plugin-perfectionist';
import globals from 'globals';
import tseslint from 'typescript-eslint';

/** Built-in `no-restricted-syntax` entry banning nested inline object types in interfaces and type aliases. */
export const NO_NESTED_INLINE_OBJECT_TYPE = Object.freeze({
  selector:
    ':matches(TSInterfaceBody, TSTypeAliasDeclaration :matches(TSPropertySignature, TSIndexSignature, TSMethodSignature)) TSTypeLiteral',
  message:
    'Do not nest inline object types inside an interface or type alias. Extract a named interface or type declaration.',
});

/** `perfectionist/sort-modules` configuration enforcing top-down (inverted-pyramid) ordering with autofix. */
export const INVERTED_PYRAMID_MODULE_ORDER = Object.freeze({
  type: 'unsorted',
  newlinesBetween: 'ignore',
  sortArrowFunctions: true,
  useExperimentalDependencyDetection: true,
  groups: [
    ['declare-enum', 'declare-interface', 'declare-type', 'declare-class', 'declare-function'],
    ['export-enum', 'export-interface', 'export-type', 'export-class', 'export-function'],
    ['enum', 'interface', 'type', 'class', 'function'],
  ],
});

const SCRIPTS = '**/*.{js,jsx,mjs,cjs,ts,tsx,mts,cts}';
// TypeScript reports undefined names itself, so these globs matter for JavaScript files.
const NODE = ['**/*.cjs', '**/*.mjs', '**/scripts/**', '**/bin/**', '**/*.config.*',
  '**/{test,tests,__tests__,e2e}/**', '**/*.{test,spec}.*'];
const BROWSER = ['**/public/**', '**/static/**', '**/assets/**', '**/client/**', '**/browser/**',
  '**/*.{jsx,tsx}', '**/*.astro/*.{js,ts}'];
const WORKERS = ['**/worker/**', '**/workers/**'];
// Playwright specs run in Node, but the callbacks they hand to page.evaluate run in the page.
const PLAYWRIGHT = ['**/*.spec.*', '**/{e2e,acceptance}/**'];
const UNUSED = {
  args: 'after-used',
  argsIgnorePattern: '^_',
  varsIgnorePattern: '^_',
  caughtErrorsIgnorePattern: '^_',
  destructuredArrayIgnorePattern: '^_',
  ignoreRestSiblings: true,
};

export function studio({ kind = 'pnpm', frameworks = [] } = {}) {
  return tseslint.config(
    {
      ignores: ['**/node_modules/**', '**/dist/**', '**/build/**', '**/.wrangler/**', '**/coverage/**',
        '**/.next/**', '**/.open-next/**', '**/.astro/**', '**/.turbo/**', '**/*.gen.*'],
    },
    js.configs.recommended,
    ...tseslint.configs.recommended,
    {
      plugins: { perfectionist },
      languageOptions: {
        globals: {
          ...globals['shared-node-browser'],
          // A Worker's whole source runs in the Workers runtime.
          ...(kind === 'cloudflare-worker' ? globals.serviceworker : {}),
        },
      },
      rules: {
        'no-unused-vars': 'off',
        '@typescript-eslint/no-unused-vars': ['error', UNUSED],
        'no-restricted-syntax': ['error', NO_NESTED_INLINE_OBJECT_TYPE],
        'perfectionist/sort-modules': ['error', INVERTED_PYRAMID_MODULE_ORDER],
      },
    },
    // A bare directory glob would make ESLint parse every file under it, such as a
    // shell script in tests/, so each runtime glob only narrows SCRIPTS.
    { files: NODE.map((glob) => [glob, SCRIPTS]), languageOptions: { globals: globals.node } },
    { files: BROWSER.map((glob) => [glob, SCRIPTS]), languageOptions: { globals: globals.browser } },
    { files: WORKERS.map((glob) => [glob, SCRIPTS]), languageOptions: { globals: globals.serviceworker } },
    {
      files: PLAYWRIGHT.map((glob) => [glob, SCRIPTS]),
      languageOptions: { globals: { ...globals.node, ...globals.browser } },
    },
    ...frameworkConfigs(new Set(frameworks)),
  );
}

export default studio();

function frameworkConfigs(frameworks) {
  const configs = [];
  if (frameworks.has('react') || frameworks.has('next')) {
    configs.push(
      { ...react.configs['recommended-typescript'], files: [SCRIPTS] },
      { ...jsxA11y.configs.recommended, files: [SCRIPTS] },
    );
  }
  if (frameworks.has('next')) {
    configs.push(
      { ...next.configs.recommended, files: [SCRIPTS] },
      { ...next.configs['core-web-vitals'], files: [SCRIPTS] },
    );
  }
  if (frameworks.has('astro')) {
    configs.push(
      ...astro.configs.recommended,
      ...astro.configs['jsx-a11y-recommended'],
      // Astro frontmatter and <script lang="ts"> blocks are TypeScript.
      {
        files: ['**/*.astro'],
        languageOptions: { parserOptions: { parser: tseslint.parser, extraFileExtensions: ['.astro'] } },
      },
      { files: ['**/*.astro/*.ts'], languageOptions: { parser: tseslint.parser } },
    );
  }
  return configs;
}
