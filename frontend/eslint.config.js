import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
  },
  {
    // The shadcn generator writes these files. A fix by hand is lost when a
    // component is generated again, so three rules it does not follow are off
    // here: variants exported beside a component (only hot reload suffers),
    // state set in an effect, and a random width made during render.
    files: ['src/components/ui/**'],
    rules: {
      'react-refresh/only-export-components': 'off',
      'react-hooks/set-state-in-effect': 'off',
      'react-hooks/purity': 'off',
    },
  },
  {
    // A context's hook stays in the file of its provider. Editing such a file
    // reloads the page in development; a split would touch every user of it.
    files: ['src/lib/theme.tsx', 'src/lib/language.tsx'],
    rules: {
      'react-refresh/only-export-components': ['error', { allowExportNames: ['useTheme', 'useLanguage'] }],
    },
  },
])
