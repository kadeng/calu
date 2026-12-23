// Runs webview code in a headless browser, for what needs a real page: rendered Markdown, focus,
// the scripts of the views. Not a test itself.
import { execFile } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import * as esbuild from 'esbuild';

/** Where `scripts/get-browser.sh` of the repository puts Playwright's browsers. */
const PLAYWRIGHT = join(homedir(), '.cache', 'ms-playwright');
/** Where the same script puts the libraries that the browser needs and the machine may lack. */
const LIBS = join(process.env.CALU_BROWSER_LIBS ?? join(homedir(), '.cache', 'calu-browser-libs'), 'root/usr/lib/x86_64-linux-gnu');

/**
 * Find a Chromium: the headless one of Playwright, else an installed Chrome.
 *
 * @returns The path of the program, or `undefined`.
 */
function findBrowser(): string | undefined {
  const shells = existsSync(PLAYWRIGHT) ? readdirSync(PLAYWRIGHT).filter((name) => name.startsWith('chromium_headless_shell-')).sort() : [];
  const paths = [
    ...shells.reverse().map((name) => join(PLAYWRIGHT, name, 'chrome-headless-shell-linux64/chrome-headless-shell')),
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
  ];
  return paths.find((path) => existsSync(path));
}

/** The browser of `inPage`; without one, skip the test (`describe.skipIf(!BROWSER)`). */
export const BROWSER = findBrowser();

/** Milliseconds a test with `inPage` may take: it bundles code and starts a browser. */
export const PAGE_TIMEOUT = 90_000;

/**
 * Run a script in a new page and return what it returns.
 *
 * The page has an empty `<div id="app">` and a stub of VSCode's webview API: `window.posted` is
 * the list of the messages the page posted. `send(message)` hands it a message of the host,
 * and `frame()` waits until a scheduled render is done. The page counts as focused. Its
 * animation frames are timers, because the browser draws no second frame of a page it only dumps.
 *
 * @param script The body of an async function in TypeScript (not type-checked). It imports the
 *   code under test with `await import('./webview/...')`, relative to the extension's folder,
 *   and may use `input`.
 * @param input A JSON value for the script.
 * @returns The JSON value the script returned.
 * @throws Error if the script threw or did not end; the message has the script's error.
 */
export async function inPage(script: string, input: unknown = null): Promise<unknown> {
  const source = `
    const posted = [];
    Object.assign(window, { posted, acquireVsCodeApi: () => ({ postMessage: (m) => posted.push(m), getState: () => undefined, setState: () => {} }) });
    document.hasFocus = () => true;
    window.requestAnimationFrame = (call) => setTimeout(() => call(performance.now()), 16);
    const send = (data) => window.dispatchEvent(new MessageEvent('message', { data }));
    const frame = () => new Promise((done) => setTimeout(done, 50));
    const input = ${JSON.stringify(input)};
    const report = (result) => document.body.setAttribute('data-result', encodeURIComponent(JSON.stringify(result)));
    (async () => { ${script} })().then((value) => report({ value }), (error) => report({ error: String(error?.stack ?? error) }));`;
  const bundle = await esbuild.build({
    stdin: { contents: source, resolveDir: process.cwd(), loader: 'ts' },
    bundle: true,
    write: false,
    format: 'iife',
    platform: 'browser',
    target: 'es2022',
    logLevel: 'error',
  });
  const dir = mkdtempSync(join(tmpdir(), 'calu-webview-'));
  try {
    writeFileSync(join(dir, 'page.js'), bundle.outputFiles[0].text);
    const html = join(dir, 'page.html');
    writeFileSync(html, '<!DOCTYPE html><meta charset="utf-8"><body><div id="app"></div><script src="page.js"></script></body>');
    const { stdout } = await promisify(execFile)(
      BROWSER ?? '',
      ['--headless', '--no-sandbox', '--disable-gpu', `--user-data-dir=${join(dir, 'profile')}`, '--virtual-time-budget=10000', '--dump-dom', `file://${html}`],
      { env: { ...process.env, LD_LIBRARY_PATH: `${LIBS}:${process.env.LD_LIBRARY_PATH ?? ''}` }, maxBuffer: 50_000_000, timeout: 60_000 },
    );
    const found = /<body[^>]* data-result="([^"]*)"/.exec(stdout);
    if (!found) throw new Error(`the script did not end; the page:\n${stdout.slice(-2000)}`);
    const result = JSON.parse(decodeURIComponent(found[1])) as { value?: unknown; error?: string };
    if (result.error !== undefined) throw new Error(result.error);
    return result.value;
  } finally {
    rmSync(dir, { recursive: true, force: true, maxRetries: 5 });
  }
}
