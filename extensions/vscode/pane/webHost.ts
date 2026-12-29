/**
 * The host side of the browser pane. It does for the chat webview what the VSCode extension
 * host does, in the same browser tab as the webview script (PLAN.md D261).
 *
 *     webview script (webview/main.ts)
 *        │ acquireVsCodeApi().postMessage ──► PaneView ──► ChatHost.handle (src/host/chatHost.ts)
 *        ◄── onHostMessage (reset, event, settings, bell, restoreInput)        │
 *                                                                               ▼
 *                                   BridgeCore ──WebSocket /pane/rpc──► calu web ──► Bridge
 *
 * What VSCode does with editors, the browser does like this:
 *
 *     open a file          read it with `ide.fs.read`, show it read-only at the line
 *     open an edit's diff  a unified diff of the edit (`diff.ts`)
 *     checker context,     the session's text, rendered as Markdown in a dialog
 *     escalation context
 *     settings, checkers   the full web interface in another window (`/settings`)
 *     the server terminal  the command to copy (a browser has no terminal)
 *
 * The login is the key that a login to `calu web` left in this origin's local storage. The
 * browser also sends the cookie itself. A pane in a frame of another site has neither. It asks
 * for the password of `calu web` and keeps it in memory only (`SocketLauncher`, PLAN.md D279).
 */

import { BridgeCore, LaunchError, STOP_TIMEOUT_MS, type Launched, type Launcher } from '../src/host/bridgeCore';
import { ChatHost, type ChatView, type HostUi } from '../src/host/chatHost';
import type { SessionsUi } from '../src/host/sessions';
import type { EditDiff } from '../src/protocol.generated';
import { formatCheckerContext, formatEscalationContext } from '../src/shared/contextText';
import { findingOk } from '../src/shared/hints';
import { resolveItemAction, workspaceRelative } from '../src/shared/itemMenu';
import { parseWebviewMessage, type ChatSettings, type HostMessage, type WebviewMessage } from '../src/shared/messages';
import { buildServerHelp } from '../src/shared/serverCommand';
import { withoutCodicons } from '../src/shared/sessionPick';
import { isSourceRef, linkTarget } from '../src/shared/sourceRefs';
import { PROMPT_TITLE, promptText } from '../src/shared/unlock';
import { applyEvent, initialViewState, isKnownFile, own, type ViewEvent, type ViewState } from '../src/shared/viewState';
import { renderMarkdownHtml } from '../webview/markdown';
import { androidApp, reportAttached, savedState } from './androidApp';
import { loginProtocols, type PaneConfig } from './config';
import * as dialogs from './dialogs';
import { unifiedDiff } from './diff';
import { Reconnector } from './reconnect';

/** Version string sent in `ide.initialize`. */
const CLIENT_VERSION = 'pane';

/** The file view reads at most this many bytes of a file. */
const FILE_VIEW_BYTES = 512 * 1024;

/** At most this many edit diffs, the newest, are kept for "show the edit". */
const MAX_DIFFS = 300;

/** The log keeps this many lines for "Show log". */
const MAX_LOG = 500;

/** The tab keeps the pane's state for the webview here (`getState` / `setState`). */
const UI_STATE_KEY = 'calu-pane-ui';

/** How long a pane whose login was refused waits for a new sign-in before it asks for the password. */
const SIGN_IN_WAIT_MS = 5000;

/** How often it looks for the key of a new sign-in. */
const KEY_POLL_MS = 250;

/** What one open attempt of a `SocketLauncher` gave: an open connection, or a closed one with or without a reason. */
type Attempt = { link: Launched } | { reason: string };

/** What `calu web` makes of this browser's login; "away" if `calu web` itself cannot be reached. */
export type LoginAnswer = 'accepted' | 'refused' | 'away';

/**
 * Opens the WebSocket to the pane's bridge in `calu web`. When `calu web` refuses the login, it
 * waits for a new sign-in of this browser and asks for the password.
 *
 *     launch ─► open with loginProtocols(readKey(), password) ─► open: done
 *                 │ refused before it opened (no reason; the browser hides the server's 1008)
 *                 ▼
 *               askLogin() ─ "away" ─────► LaunchError "does not answer"
 *                 │        └ "accepted" ─► open again, once: the way to calu web just came back
 *                 │ "refused", or "accepted" a second time
 *                 ▼
 *               was there a key? ─ yes ─► a new key within SIGN_IN_WAIT_MS? ─ yes ─► open again
 *                 │ no                      │ no
 *                 ▼                         ▼
 *               askPassword(wrong) ─ cancelled ─► LaunchError "did not accept this pane"
 *                 ├─ typed: kept in memory, open again
 *                 └─ a new key meanwhile: the question is taken back, open again
 *
 * A restarted `calu web` knows no login of before. The Android app then signs its web view in
 * again by itself, and a person can sign in in another tab. Either one stores a new key.
 */
export class SocketLauncher implements Launcher {
  /** The password a person typed. It is kept for reconnects until the page closes, never stored. */
  private password: string | undefined;

  /** True after a person cancelled the question for the password, until the next `launch`. */
  cancelled = false;

  /**
   * @param url The WebSocket address, e.g. "ws://calu.localhost:8800/pane/rpc?dir=...".
   * @param readKey Reads the key of this browser's login now, "" without one.
   * @param askPassword Asks a person for the password of `calu web`; `wrong` is true when the
   *   last one was refused. Resolves to undefined when they cancel or `signal` aborts.
   * @param askLogin Asks `calu web` what it makes of this browser's login (a refused login and
   *   a server that cannot be reached look the same to a WebSocket).
   */
  constructor(
    private readonly url: string,
    private readonly readKey: () => string,
    private readonly askPassword: (wrong: boolean, signal: AbortSignal) => Promise<string | undefined>,
    private readonly askLogin: () => Promise<LoginAnswer>,
  ) {}

  /**
   * Open the WebSocket, asking for the password as often as `calu web` refuses it and no new
   * sign-in of this browser helps.
   *
   * @param onData Called with each message, followed by a newline.
   * @param onEnd Called once when an open connection closes.
   * @returns The connection, once it is open.
   * @throws (rejects) LaunchError if calu web cannot be reached, closes the connection with a
   *   reason before it opened, or the person cancels the password dialog (`cancelled` is then true).
   */
  async launch(onData: (chunk: string) => void, onEnd: (description: string) => void): Promise<Launched> {
    this.cancelled = false;
    let triedAgain = false;
    for (;;) {
      const key = this.readKey();
      const attempt = await this.open(loginProtocols(key, this.password), onData, onEnd);
      if ('link' in attempt) return attempt.link;
      if (attempt.reason) throw new LaunchError('error', `calu web closed the connection: ${attempt.reason}.`);
      const login = await this.askLogin();
      if (login === 'away') {
        throw new LaunchError('error', 'calu web does not answer: is it running? The chat tries again by itself.');
      }
      if (login === 'accepted' && !triedAgain) {
        triedAgain = true;
        continue;
      }
      if (key && (await this.newKey(key, AbortSignal.timeout(SIGN_IN_WAIT_MS)))) continue;
      const answered = new AbortController();
      const signedIn = new AbortController();
      void this.newKey(key, answered.signal).then((found) => {
        if (found) signedIn.abort();
      });
      const typed = await this.askPassword(this.password !== undefined, signedIn.signal);
      answered.abort();
      if (typed === undefined && signedIn.signal.aborted) continue;
      if (typed === undefined) {
        this.cancelled = true;
        throw new LaunchError(
          'error',
          'calu web did not accept this pane: sign in to calu web in this browser, or type its password into the pane.',
        );
      }
      this.password = typed;
    }
  }

  /**
   * Wait until this browser has another login than the refused one, looking every KEY_POLL_MS.
   *
   * @param refused The key `calu web` refused, or "".
   * @param signal Ends the wait.
   * @returns True once there is another key; false when `signal` aborted first.
   */
  private async newKey(refused: string, signal: AbortSignal): Promise<boolean> {
    while (!signal.aborted) {
      const key = this.readKey();
      if (key && key !== refused) return true;
      await new Promise((resolve) => setTimeout(resolve, KEY_POLL_MS));
    }
    return false;
  }

  /**
   * Open the WebSocket once.
   *
   * @param protocols The subprotocols that carry the login.
   * @param onData Called with each message, followed by a newline.
   * @param onEnd Called once when the connection closes after it opened.
   * @returns The open connection, or the reason ("" if none) it closed before it opened.
   */
  private open(protocols: string[], onData: (chunk: string) => void, onEnd: (description: string) => void): Promise<Attempt> {
    return new Promise((resolve) => {
      const socket = new WebSocket(this.url, protocols);
      let opened = false;
      let closed: () => void = () => {};
      const gone = new Promise<void>((r) => {
        closed = r;
      });
      socket.onopen = () => {
        opened = true;
        resolve({
          link: {
            write: (line) => socket.send(line.replace(/\n$/, '')),
            end: async () => {
              socket.close();
              await Promise.race([gone, new Promise((r) => setTimeout(r, STOP_TIMEOUT_MS))]);
            },
            kill: () => socket.close(),
          },
        });
      };
      socket.onmessage = (event: MessageEvent) => {
        if (typeof event.data === 'string') onData(`${event.data}\n`);
      };
      socket.onclose = (event: CloseEvent) => {
        closed();
        if (!opened) resolve({ reason: event.reason });
        else onEnd(`closed the connection${event.reason ? `: ${event.reason}` : ` (code ${event.code})`}`);
      };
    });
  }
}

/**
 * Ask `calu web` for something that needs a login, to learn what it makes of this browser's. The
 * pane's own page needs none. The Android app signs in again when it sees the status 401 of a GET.
 *
 * @returns "refused" for the status 401. "away" on a network error and for a status from 500 on:
 *   the Android app's proxy answers 502 while the app has no connection to the server. "accepted"
 *   for any other status.
 */
export async function askLogin(): Promise<LoginAnswer> {
  try {
    const { status } = await fetch('/api/sessions', { cache: 'no-store' });
    if (status === 401) return 'refused';
    return status >= 500 ? 'away' : 'accepted';
  } catch {
    return 'away';
  }
}

/**
 * The chat view of the pane. It keeps the authoritative state and mirrors it into the webview
 * script of the same page. In VSCode, `ChatViewProvider` plays this part.
 */
export class PaneView implements ChatView {
  private viewState: ViewState = initialViewState();
  private chatSettings: ChatSettings = { showThinking: true, escalationSound: true };
  private deliver: ((message: HostMessage) => void) | undefined;
  /** Called for every message of the webview but "ready" and "stateReport". */
  onMessage: (message: WebviewMessage) => void = () => {};

  /** The current state. */
  get state(): ViewState {
    return this.viewState;
  }

  /** True while the tab is visible. */
  get isVisible(): boolean {
    return document.visibilityState === 'visible';
  }

  /**
   * Apply an event and forward it to the webview script. An escalation request rings the bell
   * when the sound is on. Every event sets the tab's title.
   *
   * @param event The event.
   * @returns Nothing.
   */
  dispatch(event: ViewEvent): void {
    this.viewState = applyEvent(this.viewState, event);
    if (event.method === 'ui.attached' || event.method === 'ui.history') this.send({ type: 'reset', state: this.viewState });
    else this.send({ type: 'event', event });
    if (event.method === 'escalation.request' && this.chatSettings.escalationSound) this.send({ type: 'bell' });
    document.title = titleFor(this.viewState);
  }

  /**
   * Send a message to the webview script (dropped before it is connected).
   *
   * @param message The message.
   * @returns Nothing.
   */
  send(message: HostMessage): void {
    this.deliver?.(message);
  }

  /**
   * Bring the pane into sight: focus its window.
   *
   * @returns Nothing.
   */
  reveal(): void {
    window.focus();
  }

  /**
   * The object the webview script gets from `acquireVsCodeApi()`.
   *
   * @returns `postMessage` (validates the message, answers `ready` with the state and the
   *   settings, drops `stateReport`, and passes the rest to `onMessage`), `getState` /
   *   `setState` (the tab's session storage, and the memory of the Android app around the
   *   page), and `onHostMessage`, through which this view delivers its messages.
   */
  api(): {
    postMessage(message: unknown): void;
    getState(): unknown;
    setState(state: unknown): void;
    onHostMessage(handler: (message: HostMessage) => void): void;
  } {
    return {
      postMessage: (raw) => {
        const message = parseWebviewMessage(raw);
        if (!message) return;
        if (message.type === 'ready') {
          this.send({ type: 'reset', state: this.viewState });
          this.send({ type: 'settings', settings: this.chatSettings });
          return;
        }
        if (message.type === 'stateReport') return;
        this.onMessage(message);
      },
      getState: () => {
        try {
          return savedState(sessionStorage.getItem(UI_STATE_KEY));
        } catch {
          return savedState(null);
        }
      },
      setState: (state) => {
        const text = JSON.stringify(state);
        androidApp()?.keep(text);
        try {
          sessionStorage.setItem(UI_STATE_KEY, text);
        } catch {
          // Storage blocked or full: the drafts are then not kept over a reload.
        }
      },
      onHostMessage: (handler) => {
        // Delivered asynchronously, as a VSCode webview receives them.
        this.deliver = (message) => queueMicrotask(() => handler(message));
      },
    };
  }
}

/**
 * The tab's title lists the open decisions first, then the session.
 *
 * @param state The view state.
 * @returns E.g. "(2) calu chat · my-project" or "calu chat".
 */
function titleFor(state: ViewState): string {
  const open = Object.values(state.escalations).filter((e) => e.status === 'open').length;
  const where = state.session.workspace ? ` · ${state.session.workspace.split(/[\\/]/).pop()}` : '';
  return `${open ? `(${open}) ` : ''}calu chat${where}`;
}

/**
 * Open a page of the full web interface in its own window (never inside the pane's frame).
 * The window has the browser's login to `calu web`, or asks for the password.
 *
 * @param path The path, e.g. "/settings".
 * @returns Nothing.
 */
export function openWeb(path: string): void {
  window.open(new URL(path, location.origin).toString(), 'calu-web', 'noopener');
}

/**
 * Start the pane: connect the bridge, start the host and create the view. The session list is
 * refreshed when the tab becomes visible, and by the host's timer while it is visible. A bridge
 * whose connection broke is started again (`Reconnector`), at once when the tab becomes visible or
 * the browser has a network again. The bridge is disposed when the page hides. While the server is
 * stopped, the host's timer also asks `ide.status` for it, which starts a few programs
 * (`claude --version`, a sandbox test).
 *
 * In calu's Android app, the app is told the id and the directory of each session the pane
 * attaches (`reportAttached`).
 *
 * @param config What the pane was opened with (`readPaneConfig`).
 * @param readKey Reads the key of this browser's `calu web` login now, "" without one.
 * @returns The view, whose `api()` the webview script gets, and the host (for tests).
 */
export function startPane(config: PaneConfig, readKey: () => string): { view: PaneView; host: ChatHost } {
  const view = new PaneView();
  const logLines: string[] = [];
  const log = (line: string): void => {
    logLines.push(`${new Date().toLocaleTimeString()} ${line}`);
    if (logLines.length > MAX_LOG) logLines.splice(0, logLines.length - MAX_LOG);
  };
  const diffs = new Map<string, EditDiff>();
  const keepDiff = (diff: EditDiff): void => {
    if (!diff.tool_use_id) return;
    diffs.delete(diff.tool_use_id);
    diffs.set(diff.tool_use_id, diff);
    while (diffs.size > MAX_DIFFS) diffs.delete(diffs.keys().next().value as string);
  };
  // The calu user password is kept in this page until it closes, never stored, as in VSCode.
  let heldPassword: string | undefined;
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const query = config.dir ? `?${new URLSearchParams({ dir: config.dir }).toString()}` : '';
  const launcher = new SocketLauncher(
    `${scheme}//${location.host}/pane/rpc${query}`,
    readKey,
    (wrong, signal) =>
      dialogs.input(
        {
          title: 'Sign in to calu web',
          prompt: wrong
            ? 'calu web did not accept that password. The password of calu web:'
            : 'The password of calu web (the calu user password, or the one chosen with `calu web --set-password`):',
          password: true,
        },
        signal,
      ),
    askLogin,
  );
  const bridge = new BridgeCore(
    { line: log, append: (text) => log(text.trimEnd()), warn: (text) => void dialogs.notify('warning', text) },
    'web',
    CLIENT_VERSION,
    launcher,
    {
      ask: (problem, left) => dialogs.input({ title: PROMPT_TITLE, prompt: promptText(problem, left), password: true }),
      stored: async () => heldPassword,
      store: async (password) => {
        heldPassword = password;
      },
      forget: async () => {
        heldPassword = undefined;
      },
      offerRemember: async () => true,
    },
  );

  /**
   * The bridge's workspace folder, which `ide.fs.read` paths are relative to.
   *
   * @returns The folder, or "" before the bridge answered `ide.initialize`.
   */
  const workspace = (): string => bridge.initializeResult?.workspace ?? '';

  /**
   * Show a project file read-only, at a line.
   *
   * @param path Relative to the bridge's workspace, or absolute inside it.
   * @param line 1-based line to mark, if any.
   * @returns Resolves when the view was closed.
   * @throws (rejects) Error if the path is outside the workspace or cannot be read.
   */
  const viewFile = async (path: string, line?: number): Promise<void> => {
    const rel = workspaceRelative(path, workspace());
    const answer = await bridge.request('ide.fs.read', { path: rel, length: FILE_VIEW_BYTES });
    const bytes = Uint8Array.from(atob(answer.content_b64), (c) => c.charCodeAt(0));
    let text = new TextDecoder('utf-8', { fatal: false }).decode(bytes);
    if (!answer.eof) text += `\n[… the file has ${answer.size} bytes; the first ${bytes.length} are shown]`;
    await dialogs.showText(rel, { text, ...(line ? { line } : {}) });
  };

  /**
   * Show the diff of an edit.
   *
   * @param toolUseId The edit's tool call.
   * @returns Resolves when the view was closed.
   * @throws (rejects) Error if the diff is no longer held.
   */
  const viewDiff = async (toolUseId: string): Promise<void> => {
    const diff = diffs.get(toolUseId);
    if (!diff) throw new Error('the diff of this edit is no longer held');
    await dialogs.showText(`Edit of ${diff.path}`, { diff: unifiedDiff(diff.before, diff.after, diff.path) || '(no change)' });
  };

  /**
   * Copy a text to the clipboard and say so.
   *
   * @param text The text.
   * @param what What was copied, for the notice.
   * @returns Resolves when copied.
   * @throws (rejects) If the browser refuses the clipboard (e.g. a frame without the permission).
   */
  const copy = async (text: string, what: string): Promise<void> => {
    await navigator.clipboard.writeText(text);
    void dialogs.notify('info', `${what} copied.`);
  };

  /**
   * Handle the messages that `ChatHost` leaves to the platform (`HostUi.handle`).
   *
   * @param message The message.
   * @returns Resolves when handled.
   * @throws (rejects) Errors of reading files, of the clipboard and of the bridge.
   */
  const handle = async (message: WebviewMessage): Promise<void> => {
    const state = view.state;
    switch (message.type) {
      case 'why': {
        const escalation = own(state.escalations, message.escalationId);
        if (!escalation) return;
        const context = await bridge.session('escalation.context', { escalation_id: escalation.escalationId });
        await dialogs.showText('What the checker saw', { html: renderMarkdownHtml(formatEscalationContext(context)) });
        return;
      }
      case 'showContext': {
        const context = await bridge.session('context.get', {});
        await dialogs.showText('The conversation as the checkers see it', { html: renderMarkdownHtml(formatCheckerContext(context, new Date())) });
        return;
      }
      case 'openSettings':
      case 'editChecker':
        openWeb('/settings');
        return;
      case 'copyServerCommand':
        await copy(host.sessions.serverHelp().command, 'The server command');
        return;
      case 'install':
        void dialogs.notify('info', 'calu is installed where calu web runs; nothing to install here.');
        return;
      case 'openFile':
        if (isKnownFile(state, message.path)) await viewFile(message.path, message.line);
        return;
      case 'openToolFile': {
        const file = own(state.tools, message.toolUseId)?.files?.[message.index];
        if (file) await viewFile(file.path, message.line);
        return;
      }
      case 'openDiff':
        await viewDiff(message.toolUseId);
        return;
      case 'openLink': {
        const href = message.href;
        if (/^https?:\/\//i.test(href)) {
          window.open(href, '_blank', 'noopener');
          return;
        }
        if ((/^[a-z][a-z0-9+.-]*:/i.test(href) && !isSourceRef(href)) || href.startsWith('#')) return;
        const { path, line } = linkTarget(href);
        await viewFile(path, line);
        return;
      }
      case 'showLog':
        await dialogs.showText('calu chat pane: log', { text: logLines.join('\n') || '(empty)' });
        return;
      case 'itemAction': {
        const resolved = resolveItemAction(own(state.tools, message.toolUseId), message.action, workspace());
        if (resolved.action === 'copy') await copy(resolved.text, 'The text');
        else if (resolved.action === 'showEdit') await viewDiff(resolved.toolUseId);
        else if (resolved.action === 'openFileAtEdit') await viewFile(resolved.path, resolved.line);
        else void dialogs.notify('info', 'The uncommitted changes of a file are shown in an editor; the chat pane cannot show them.');
        return;
      }
      default:
        return;
    }
  };

  const ui: HostUi = {
    log,
    confirm: dialogs.confirm,
    input: dialogs.input,
    notify: dialogs.notify,
    flash: (text) => void dialogs.notify('info', text),
    focused: () => document.hasFocus(),
    notificationMode: () => 'decisions',
    activeFile: () => '',
    settingsChanged: () => undefined,
    offerInstall: () => undefined,
    sessionEvent: (method, params) => {
      if (method === 'edit.diff') keepDiff(params as unknown as EditDiff);
    },
    attached: (result) => {
      reportAttached(result);
      for (const event of result.events ?? []) {
        if (event?.method === 'edit.diff') keepDiff(event.params as unknown as EditDiff);
      }
    },
    handle,
  };

  const sessionsUi: SessionsUi = {
    log,
    error: (text) => void dialogs.notify('error', text),
    info: (text) => void dialogs.notify('info', text),
    input: dialogs.input,
    pickSession: async (picks) => {
      // The pane draws no codicons: "$(add) New session…" is shown as "New session…".
      const rows = picks.map((p) =>
        p.separator
          ? { label: withoutCodicons(p.label) }
          : {
              label: withoutCodicons(p.label),
              description: p.description,
              detail: p.detail,
              value: p.choice,
              ...(p.choice.kind === 'stored' ? { secondary: 'Fork' } : {}),
            },
      );
      const chosen = await dialogs.choose('Sessions', rows);
      return chosen ? { choice: chosen.value, fork: chosen.secondary } : undefined;
    },
    pickAgent: async (agents) => {
      const rows = agents.map((agent) => ({ label: agent.name, description: agent.model ?? 'default model', value: agent }));
      return (await dialogs.choose('Coding agent and model of the new session', rows))?.value;
    },
    serverHelp: (status) =>
      buildServerHelp({
        calu: ['calu'],
        sudo: false,
        insecure: false,
        extraArgs: [],
        tmux: status ? findingOk(status, 'tmux') : false,
        screen: status ? findingOk(status, 'screen') : false,
      }),
    // A browser has no terminal: show the command to run in one.
    startServer: (help) => void showServerCommand('Start the calu server in a terminal', help.command, help.note),
    showServerHelp: (reason, help) => showServerCommand(reason, help.command, help.note),
    progress: (_title, work) => work(),
  };

  /**
   * Show the server command with a copy button.
   *
   * @param title Why it is shown.
   * @param command The command.
   * @param note What it does.
   * @returns Resolves when the dialog was closed.
   */
  const showServerCommand = (title: string, command: string, note: string): Promise<void> =>
    dialogs.showText(title.replace(/^calu: /, ''), { text: `Run in a terminal on the machine calu web runs on:\n\n${command}\n\n${note}` }, [
      { label: 'Copy command', run: () => void copy(command, 'The server command').catch(() => undefined) },
    ]);

  // A link of `calu web`'s sessions list names the session to attach to (`#session=`).
  const host = new ChatHost(bridge, view, ui, sessionsUi, () => undefined, config.session || undefined);
  view.onMessage = (message) => void host.handle(message);
  host.start();
  const reconnector = new Reconnector(bridge, () => !launcher.cancelled);
  document.addEventListener('visibilitychange', () => {
    if (!view.isVisible) return;
    reconnector.now();
    void host.sessions.refresh();
  });
  window.addEventListener('online', () => reconnector.now());
  window.addEventListener('pagehide', () => {
    reconnector.dispose();
    bridge.dispose();
  });
  void bridge.ensureStarted().catch(() => undefined);
  return { view, host };
}
