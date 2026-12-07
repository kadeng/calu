/**
 * First module of the pane's bundle: reads the address, starts the host and defines
 * `acquireVsCodeApi` before the webview script (`main.ts` imports it next) asks for it.
 *
 * Side effects: reads the browser's key of the `calu web` login from the origin's local storage
 * and passes it on to the bridge; the address keeps only the known parts of its fragment
 * (`history.replaceState`; an old `#token=` goes); the bridge connection is opened. The page
 * refreshes the session list when it becomes visible and disposes the bridge when it hides
 * (`pagehide`).
 */

import { keptFragment, readPaneConfig } from './config';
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

const config = readPaneConfig(
  location.hash,
  storage(() => localStorage),
);
history.replaceState(null, '', `${location.pathname}${location.search}${keptFragment(config)}`);
const { view } = startPane(config);
(globalThis as unknown as { acquireVsCodeApi: () => unknown }).acquireVsCodeApi = () => view.api();
