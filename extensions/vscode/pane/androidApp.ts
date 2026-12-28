/**
 * What the pane tells calu's Android app, which shows it as its chat (PLAN.md D395).
 *
 * The app puts an object named `caluApp` into the page (`ChatPaneBridge` in
 * `extensions/android/.../ui/WebScreen.kt`). A browser has none, and then nothing here has an effect.
 *
 *     pane ── attached(session, directory) ──► the app's bar and its view of the changes follow
 *     pane ── keep(state) ──► the app's memory ── kept() ──► the pane of the next opening
 *
 * The app deletes the page's storage whenever the pane is closed, so text that was typed and not
 * sent would be gone without `keep`.
 */

import type { IdeAttachResult } from '../src/bridgeProtocol';

/** The object the app puts into the page. Its methods take and return strings only. */
export interface AndroidApp {
  /** The pane has attached the session with this id, which works in this directory. */
  attached(session: string, directory: string): void;
  /** Keep the pane's state, as JSON, until the app disconnects. */
  keep(state: string): void;
  /** The state kept last, or "". */
  kept(): string;
}

/**
 * Find the app around this page.
 *
 * @returns The app's object, or undefined in a browser.
 */
export function androidApp(): AndroidApp | undefined {
  return (globalThis as { caluApp?: AndroidApp }).caluApp;
}

/**
 * Tell the app which session the pane has attached.
 *
 * @param result The result of `ide.attach` or `ide.start`.
 * @param app The app, or undefined in a browser, where nothing happens.
 * @returns Nothing.
 */
export function reportAttached(result: IdeAttachResult, app: AndroidApp | undefined = androidApp()): void {
  app?.attached(result.session_id, result.snapshot?.workspace ?? '');
}

/**
 * Read the saved state of the pane's page.
 *
 * @param inTab The state the browser tab holds, as JSON, or null.
 * @param app The app, or undefined in a browser.
 * @returns The tab's state; without one the state the app kept; null without either or if it is no JSON.
 */
export function savedState(inTab: string | null, app: AndroidApp | undefined = androidApp()): unknown {
  try {
    return JSON.parse(inTab ?? (app?.kept() || 'null')) as unknown;
  } catch {
    return null;
  }
}
