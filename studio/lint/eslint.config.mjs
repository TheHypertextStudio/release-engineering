// The Studio ESLint standard for every web and service product. The engine
// installs this file beside its pinned dependencies, so imports resolve there.
import js from '@eslint/js';
import tseslint from 'typescript-eslint';

export default tseslint.config(
  {
    ignores: ['**/node_modules/**', '**/dist/**', '**/build/**', '**/.wrangler/**', '**/coverage/**', '**/.next/**', '**/.turbo/**', '**/*.gen.*'],
  },
  js.configs.recommended,
  ...tseslint.configs.recommended,
);
