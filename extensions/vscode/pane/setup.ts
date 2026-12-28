/**
 * First module of the pane's bundle: reads the address, starts the host and defines
 * `acquireVsCodeApi` before the webview script (`main.ts` imports it next) asks for it.
 *
 * Side effects: for each connection to the bridge, the browser's key of the `calu web` login is
 * read from the origin's local storage; the address keeps only the known parts of its fragment
 * (`history.replaceState`; an old `#token=` goes); the bridge connection is opened. The page
 * refreshes the session list when it becomes visible and disposes the bridge when it hides
 * (`pagehide`). `startPane` also starts the host's timer. It refreshes the session list while the
 * page is visible. While the server is stopped, it asks `ide.status` for it, which starts a few
 * programs where `calu web` runs (`claude --version`, a sandbox test). In calu's Android app, the
 * app is told which session the pane attaches.
 */

import { keptFragment, loginKey, readPaneConfig } from './config';
import { startPane } from './webHost';

/**
 * Read a storage without failing where the browser blocks it (some iframes).
 *
 * @param get Returns the storage.
 * @returns The storage, or `undefined` if reading it throws.
 */
function storage(get: () => Storage): Storage | undefined {
  try {
    return get();
  } catch {
    return undefined;
  }
}

const config = readPaneConfig(location.hash);
history.replaceState(null, '', `${location.pathname}${location.search}${keptFragment(config)}`);
const { view } = startPane(config, () => loginKey(storage(() => localStorage)));
(globalThis as unknown as { acquireVsCodeApi: () => unknown }).acquireVsCodeApi = () => view.api();
