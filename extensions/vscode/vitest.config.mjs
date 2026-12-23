// Unit tests: modules without a `vscode` import, or with `vscode` replaced by a stand-in
// (test/unit/panels.test.ts), run in Node without an editor. Some tests also read files of the
// project (package.json, sources, the built chat pane), bundle the pane in memory with esbuild,
// or start `sh`. Run with `npm run test:unit`.
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    include: ['test/unit/**/*.test.ts'],
    environment: 'node',
  },
});
