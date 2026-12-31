// Unit tests: modules without a `vscode` import, or with `vscode` replaced by a stand-in
// (such as test/unit/panels.test.ts), run in Node without an editor. Some tests also read files of
// the project (package.json, sources, the built chat pane), bundle code in memory with esbuild, or
// start a shell. Where a Chromium is installed, some run webview code in it, headless and from a
// temporary directory (test/unit/webviewPage.ts). Run with `npm run test:unit`.
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    include: ['test/unit/**/*.test.ts'],
    environment: 'node',
  },
});
