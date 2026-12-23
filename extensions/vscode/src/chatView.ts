/**
 * The chat of one pane (one root folder, requirement 85). It keeps the authoritative `ViewState`
 * and mirrors it into the pane's frame of the view `calu.chat`. The view itself, its shell and
 * the routing of messages belong to `PaneGroup` (`paneGroup.ts`). This class reaches its frame
 * through a `ChatOutlet`.
 *
 *     dispatch(event) --> state = applyEvent(state, event) --> outlet.post {type: "event"}
 *     frame "ready"   --> outlet.post {type: "reset", state}   (after the frame (re)loaded)
 *     frame actions   --> onMessage handler (set by the pane)
 *
 * Events that arrive while the frame does not exist are not lost: the state is kept here and
 * sent with the next "reset".
 */

import { randomBytes } from 'node:crypto';
import * as vscode from 'vscode';
import { decisionsWaiting } from './shared/chatModel';
import type { ChatSettings, HostMessage, WebviewMessage } from './shared/messages';
import { applyEvent, initialViewState, type ViewEvent, type ViewState } from './shared/viewState';

/** Id of the webview view (package.json `contributes.views`). */
export const CHAT_VIEW_ID = 'calu.chat';

/** How a pane's chat reaches its frame in the group's one webview (`PaneGroup`). */
export interface ChatOutlet {
  /**
   * Send a message to the pane's frame.
   *
   * @param message The message; dropped if the view or the frame does not exist.
   */
  post(message: HostMessage): void;
  /** True while the pane is the one in view and the view is visible on screen. */
  readonly visible: boolean;
  /**
   * Make the chat visible without moving the keyboard focus if possible.
   *
   * @param bringIntoView True to bring the pane into view first (the user asked for it, e.g.
   *   "Show" in a notification). False: the view is revealed only if the pane is in view
   *   already, so that a pane in the background never takes the view.
   * @returns Resolves when the request was made (never rejects).
   */
  reveal(bringIntoView: boolean): Promise<void>;
  /**
   * The pane's state changed. The pane group then updates the badge and the tab strip, and
   * lets the panes that wait for a server try their remembered session again when a pane
   * attached a session (`PaneGroup.retryWaiting`, requirement 88).
   */
  stateChanged(): void;
}

/** The chat of one pane. The pane group passes its frame's messages to `receive`. */
export class ChatViewProvider {
  private viewState: ViewState = initialViewState();
  private chatSettings: ChatSettings = { showThinking: true, escalationSound: true };
  /** True once the current frame sent "ready" (messages are posted only then). */
  private frameReady = false;
  /** A chime requested while no frame was ready; played after the next "ready". */
  private bellPending = false;
  private nextReportId = 1;
  private readonly reports = new Map<number, (state: unknown) => void>();
  private readyEmitter = new vscode.EventEmitter<void>();

  /** Fires each time the frame has loaded its script and received the state. */
  readonly onDidBecomeReady = this.readyEmitter.event;

  /**
   * @param outlet The way to the pane's frame.
   * @param onMessage Called for every valid message from the frame (except "ready" and
   *   "stateReport", which this class handles).
   * @param onResolved Called each time the frame has loaded (first shown, or after a reload).
   * @param onVisibility Called when the chat becomes visible or hidden (`visibilityChanged`).
   */
  constructor(
    private readonly outlet: ChatOutlet,
    private readonly onMessage: (message: WebviewMessage) => void,
    private readonly onResolved: () => void = () => {},
    private readonly onVisibility: (visible: boolean) => void = () => {},
  ) {}

  /** The current state (the same object until the next event). */
  get state(): ViewState {
    return this.viewState;
  }

  /** True while the pane's frame is loaded (it may be hidden). */
  get isResolved(): boolean {
    return this.frameReady;
  }

  /** True if the pane is in view and the view is visible on screen. */
  get isVisible(): boolean {
    return this.outlet.visible;
  }

  /** How many decisions the user can still make in this chat (`decisionsWaiting`). */
  get waiting(): number {
    return decisionsWaiting(this.viewState);
  }

  /**
   * Send a message to the frame that is not a state change (e.g. `restoreInput`).
   *
   * @param message The message; dropped if no frame is loaded.
   * @returns Nothing.
   */
  send(message: HostMessage): void {
    this.post(message);
  }

  /**
   * Make the chat visible without moving the keyboard focus if possible, but only if this
   * pane is in view: a pane in the background never takes the view (an attach at start-up
   * reveals the chat).
   *
   * @returns A promise that resolves when the request was made (never rejects).
   */
  reveal(): Promise<void> {
    return this.outlet.reveal(false);
  }

  /**
   * Bring this pane into view and make the view visible (the user chose the chat, e.g. with
   * "Show" or "Open" in a notification).
   *
   * @returns A promise that resolves when the request was made (never rejects).
   */
  present(): Promise<void> {
    return this.outlet.reveal(true);
  }

  /**
   * Apply an event to the state, call `onStateChange`, and forward the event to the frame if one
   * is loaded (after an attach or a loaded history, the whole state instead). Then call the
   * outlet's `stateChanged`. An escalation request rings the chime when the escalation sound is
   * on.
   *
   * @param event A session or extension event (see `ViewEvent`).
   * @returns Nothing.
   */
  dispatch(event: ViewEvent): void {
    this.viewState = applyEvent(this.viewState, event);
    this.onStateChange?.(this.viewState);
    // An attach replaces the whole transcript, and the recorded turns are put above it: send
    // the result, not the (large) event.
    if (event.method === 'ui.attached' || event.method === 'ui.history') this.post({ type: 'reset', state: this.viewState });
    else this.post({ type: 'event', event });
    this.outlet.stateChanged();
    if (event.method === 'escalation.request' && this.chatSettings.escalationSound) this.ringBell();
  }

  /**
   * Called with the new state after every `dispatch` and `replaceState` (the status bar item
   * follows it); `undefined` = nobody listens.
   */
  onStateChange: ((state: ViewState) => void) | undefined;

  /**
   * Ask the frame to play the escalation chime; if no frame is ready (not loaded yet), the
   * request waits for the next "ready".
   *
   * @returns Nothing.
   */
  private ringBell(): void {
    if (this.frameReady) this.post({ type: 'bell' });
    else this.bellPending = true;
  }

  /**
   * Change the display settings and send them to the frame (takes effect immediately).
   *
   * @param settings The new settings.
   * @returns Nothing.
   */
  setSettings(settings: ChatSettings): void {
    this.chatSettings = settings;
    this.post({ type: 'settings', settings });
  }

  /** The current display settings. */
  get settings(): ChatSettings {
    return this.chatSettings;
  }

  /**
   * Replace the whole state (used by tests) and send it to the frame.
   *
   * @param state The new state.
   * @returns Nothing.
   */
  replaceState(state: ViewState): void {
    this.viewState = state;
    this.onStateChange?.(state);
    this.post({ type: 'reset', state });
    this.outlet.stateChanged();
  }

  /**
   * Note that the frame is gone (the webview was reloaded or disposed): nothing is posted until
   * a new frame sends "ready".
   *
   * @returns Nothing.
   */
  frameGone(): void {
    this.frameReady = false;
  }

  /**
   * Tell the chat that it became visible or hidden (the pane came into view or left it, or the
   * view was shown or hidden).
   *
   * @param visible The new value of `isVisible`.
   * @returns Nothing.
   */
  visibilityChanged(visible: boolean): void {
    this.onVisibility(visible);
  }

  /**
   * Ask the frame for its own copy of the state (integration tests use this to check what the
   * frame rendered from).
   *
   * @param timeoutMs Maximum wait.
   * @returns The frame's state object.
   * @throws (rejects) Error if no frame is loaded or it does not answer in time.
   */
  requestWebviewState(timeoutMs = 5000): Promise<unknown> {
    if (!this.frameReady) return Promise.reject(new Error('the chat view is not resolved'));
    const requestId = this.nextReportId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.reports.delete(requestId);
        reject(new Error('the chat webview did not report its state'));
      }, timeoutMs);
      this.reports.set(requestId, (state) => {
        clearTimeout(timer);
        resolve(state);
      });
      this.post({ type: 'reportState', requestId });
    });
  }

  /**
   * Handle a message of the pane's frame, already validated by the group
   * (`parseShellMessage`).
   *
   * Side effects: on "ready" the frame gets the state, the settings and a pending chime, and
   * `onResolved` and `onDidBecomeReady` fire; "stateReport" answers `requestWebviewState`;
   * every other message goes to `onMessage`.
   *
   * @param message The message.
   * @returns Nothing.
   */
  receive(message: WebviewMessage): void {
    if (message.type === 'ready') {
      this.frameReady = true;
      this.post({ type: 'reset', state: this.viewState });
      this.post({ type: 'settings', settings: this.chatSettings });
      if (this.bellPending && this.chatSettings.escalationSound) this.post({ type: 'bell' });
      this.bellPending = false;
      this.readyEmitter.fire();
      this.onResolved();
      return;
    }
    if (message.type === 'stateReport') {
      this.reports.get(message.requestId)?.(message.state);
      this.reports.delete(message.requestId);
      return;
    }
    this.onMessage(message);
  }

  /**
   * Send a message to the frame if it is loaded; drop it otherwise.
   *
   * @param message The message.
   * @returns Nothing.
   */
  private post(message: HostMessage): void {
    if (this.frameReady) this.outlet.post(message);
  }
}

/**
 * Build the webview HTML with a strict Content Security Policy: no inline code, scripts only
 * with a per-load nonce. The policy allows `data:` images and media, and resources from the
 * webview origin, which `localResourceRoots` limits to the extension's `media/` and `dist/`
 * folders.
 *
 * @param webview The webview (for `asWebviewUri` and `cspSource`).
 * @param extensionUri Root of the extension.
 * @param scriptName File name of the bundled script in `dist/` (default: the chat view's).
 * @param styleNames File names of stylesheets in `media/` (default: the chat view's).
 * @param title The document title.
 * @returns The HTML document: the stylesheets, an empty `<div id="app">` and the script.
 */
export function renderHtml(
  webview: vscode.Webview,
  extensionUri: vscode.Uri,
  scriptName = 'webview.js',
  styleNames: readonly string[] = ['chat.css'],
  title = 'calu',
): string {
  const nonce = randomBytes(16).toString('base64');
  const script = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, 'dist', scriptName));
  const styles = styleNames
    .map((name) => `<link href="${webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, 'media', name))}" rel="stylesheet">`)
    .join('\n');
  const csp = [
    "default-src 'none'",
    `img-src ${webview.cspSource} data:`,
    `media-src ${webview.cspSource} data:`,
    `style-src ${webview.cspSource}`,
    `font-src ${webview.cspSource}`,
    `script-src 'nonce-${nonce}'`,
  ].join('; ');
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
${styles}
<title>${title}</title>
</head>
<body>
<div id="app"></div>
<script nonce="${nonce}" src="${script}"></script>
</body>
</html>`;
}

/**
 * Build the HTML of the shell of the view `calu.chat` (`webview/shell.ts`, requirement 85,
 * design section 2b). Its policy differs from `renderHtml` in three points, all for the frames:
 *   - `connect-src` the webview origin: the shell fetches the chat's script and stylesheet as
 *     text;
 *   - `style-src` also allows the nonce: the frames get that stylesheet and VSCode's default
 *     styles as `<style>` elements with it;
 *   - `frame-src 'self'`: the frames (`srcdoc`), which inherit this policy and its nonce.
 *
 * @param webview The webview (for `asWebviewUri` and `cspSource`).
 * @param extensionUri Root of the extension.
 * @returns The HTML document: `media/shell.css`, the element `#shell` whose data attributes
 *   name the chat's script and stylesheet, the frames' container, the strip, and the script
 *   `dist/shell.js`. When that script loads, it replaces the page document's `execCommand`, so
 *   the Edit menu's commands reach the focused frame.
 */
export function renderShellHtml(webview: vscode.Webview, extensionUri: vscode.Uri): string {
  const nonce = randomBytes(16).toString('base64');
  const asUri = (...parts: string[]): vscode.Uri => webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, ...parts));
  const csp = [
    "default-src 'none'",
    `img-src ${webview.cspSource} data:`,
    `media-src ${webview.cspSource} data:`,
    `style-src ${webview.cspSource} 'nonce-${nonce}'`,
    `font-src ${webview.cspSource}`,
    `script-src 'nonce-${nonce}'`,
    `connect-src ${webview.cspSource}`,
    "frame-src 'self'",
  ].join('; ');
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link href="${asUri('media', 'shell.css')}" rel="stylesheet">
<title>calu</title>
</head>
<body>
<div id="shell" data-script="${asUri('dist', 'webview.js')}" data-style="${asUri('media', 'chat.css')}">
<div id="frames"></div>
<div id="strip" role="toolbar" aria-label="Chats of the root folders" hidden></div>
</div>
<script nonce="${nonce}" src="${asUri('dist', 'shell.js')}"></script>
</body>
</html>`;
}
