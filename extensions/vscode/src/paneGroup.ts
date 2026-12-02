/**
 * One chat pane per root folder of the workspace (requirement 85,
 * agent/records/notes/vscode-multi-root-design.md, section 3).
 *
 *     root folder 1 ── Bridge 1 (calu ide in folder 1) ── ChatHost 1 ── ChatViewProvider 1
 *     root folder 2 ── Bridge 2 (calu ide in folder 2) ── ChatHost 2 ── ChatViewProvider 2
 *     ...                                         (up to MAX_PANES, `shared/folderTabs.ts`)
 *     all bridges ── one SharedPassword: one prompt, one held password (`shared/sharedPassword.ts`)
 *
 * A folder's bridge starts when the folder is in the workspace, not when its chat is first
 * shown, so that its session can ask for the user's attention. Adding or removing a root
 * folder starts or stops its pane. A window without a local folder has one pane without a
 * folder, whose bridge says "Open a folder to use calu." (as before requirement 85).
 *
 * How the panes are shown is not decided yet (design section 7). Until it is, the one view
 * `calu.chat` shows the first pane, and the first pane is the pane in front that the commands
 * act on (`front`). The other panes run without a view.
 *
 * The decisions are in `shared/folderTabs.ts`; this file connects them to VSCode.
 */

import * as vscode from 'vscode';
import { Bridge, inputBoxPasswordDeps } from './bridge';
import { CHAT_VIEW_ID, ChatViewProvider } from './chatView';
import { ChatHost, type HostUi } from './host/chatHost';
import { vscodeSessionsUi } from './sessions';
import { folderChanges, paneFolders, type FolderRef } from './shared/folderTabs';
import type { ChatSettings } from './shared/messages';
import { SharedPassword, type PasswordClient } from './shared/sharedPassword';

/** Key of the workspace state that held the last attached session before requirement 85. */
const LEGACY_SESSION_KEY = 'calu.lastAttachedSession';

/** The name of the pane of a window without a local folder. */
const NO_FOLDER = '';

/**
 * Return the key of the workspace state that holds the last attached session of a folder.
 *
 * @param folderKey The folder's URI as a string; `NO_FOLDER` for the pane without a folder.
 * @returns `LEGACY_SESSION_KEY` for the pane without a folder, else that key with ":" and the
 *   folder's URI appended.
 */
function sessionKey(folderKey: string): string {
  return folderKey === NO_FOLDER ? LEGACY_SESSION_KEY : `${LEGACY_SESSION_KEY}:${folderKey}`;
}

/** What the pane group needs from `extension.ts`. */
export interface PaneGroupDeps {
  /** Root of the extension (for the webview's files). */
  extensionUri: vscode.Uri;
  /** The "calu" output channel; every bridge writes to it. */
  output: vscode.OutputChannel;
  /** The extension's version, sent in `ide.initialize`. */
  version: string;
  /** The workspace state, where each pane keeps the id of its last attached session. */
  workspaceState: vscode.Memento;
  /**
   * Build the platform side of a pane's `ChatHost`. Called once per pane, in its constructor,
   * before `pane.host` is set: the result may use `pane` only when it is called later.
   *
   * @param pane The pane.
   * @returns The pane's `HostUi`.
   */
  ui(pane: Pane): HostUi;
  /** Returns the current display settings of the chat (`calu.chat.*`). */
  chatSettings(): ChatSettings;
  /**
   * Called after each change of a pane's view state.
   *
   * @param pane The pane whose state changed.
   */
  onStateChange(pane: Pane): void;
}

/** One root folder's chat: its bridge, its host logic and its view state. */
export class Pane implements vscode.Disposable {
  /** The folder's URI as a string; `NO_FOLDER` ("") for the pane of a window without a folder. */
  readonly key: string;
  /** The folder's password flow, a client of the group's `SharedPassword`. */
  readonly passwords: PasswordClient;
  /** The bridge, running `calu ide` in the folder. */
  readonly bridge: Bridge;
  /** The view state and, while it has one, the webview. */
  readonly chat: ChatViewProvider;
  /** What the chat's messages and the bridge's events do. */
  readonly host: ChatHost;

  /**
   * Make the pane and start it: the host subscribes to the bridge, and the bridge starts in
   * the background if the pane has a folder.
   *
   * @param folder The root folder; `undefined` for the pane of a window without a folder.
   * @param deps What the group got from `extension.ts`.
   * @param shared The password prompt and store of all panes.
   * @param first True for the first pane: it reads the session that the window attached
   *   before requirement 85 (`LEGACY_SESSION_KEY`) if its folder has none stored yet.
   */
  constructor(
    readonly folder: vscode.WorkspaceFolder | undefined,
    deps: PaneGroupDeps,
    shared: SharedPassword,
    first: boolean,
  ) {
    this.key = folder ? folder.uri.toString() : NO_FOLDER;
    this.passwords = shared.client();
    const bridge = new Bridge(deps.output, deps.version, folder, this.passwords);
    this.bridge = bridge;
    this.chat = new ChatViewProvider(
      deps.extensionUri,
      (message) => void this.host.handle(message),
      () => void bridge.ensureStarted().catch(() => {}),
      (visible) => {
        if (visible) void this.host.sessions.refresh();
      },
    );
    this.chat.setSettings(deps.chatSettings());
    this.chat.onStateChange = () => deps.onStateChange(this);
    const key = sessionKey(this.key);
    const remembered = deps.workspaceState.get<string>(key) || (first ? deps.workspaceState.get<string>(LEGACY_SESSION_KEY) : undefined);
    this.host = new ChatHost(
      bridge,
      this.chat,
      deps.ui(this),
      vscodeSessionsUi(deps.output, folder?.uri),
      (id) => void deps.workspaceState.update(key, id ?? undefined),
      // A reloaded window attaches to the session this folder showed last, if it still runs;
      // otherwise to the session of the folder, as at a first start.
      remembered || undefined,
    );
    this.host.start();
    if (folder) void bridge.ensureStarted().catch(() => {});
  }

  /** The folder's name, or "" without a folder. */
  get name(): string {
    return this.folder?.name ?? '';
  }

  /**
   * End the pane at once: let go of its webview, stop the host's timers and kill the bridge
   * without the shutdown handshake (the window closes). Sessions keep running in the server.
   *
   * @returns Nothing.
   */
  dispose(): void {
    this.chat.releaseView();
    this.host.dispose();
    this.bridge.dispose();
  }

  /**
   * End the pane after its folder left the workspace: let go of its webview, stop the host,
   * and stop the bridge with the shutdown handshake. Sessions keep running in the server.
   *
   * @returns A promise that resolves once the bridge is gone (never rejects).
   */
  async close(): Promise<void> {
    this.chat.releaseView();
    this.host.dispose();
    await this.bridge.stop();
    this.bridge.dispose();
  }
}

/** The panes of the window, one per root folder (see the module comment). */
export class PaneGroup implements vscode.Disposable {
  /** The panes in the order of the workspace's folders; never empty. */
  private current: Pane[] = [];
  /** The webview of `calu.chat` while it is resolved; it shows the first pane. */
  private view: vscode.WebviewView | undefined;
  /** True once the notice about folders beyond `MAX_PANES` was shown. */
  private droppedShown = false;
  /** The password prompt and the held password of all panes. */
  private readonly passwords: SharedPassword;
  private readonly subscriptions: vscode.Disposable[] = [];

  /**
   * Make the panes of the workspace's folders now, and follow later changes of the folders.
   * Registers the provider of the view `calu.chat` and the listener of folder changes; both
   * are disposed with the group.
   *
   * @param deps What the panes need from `extension.ts`.
   */
  constructor(private readonly deps: PaneGroupDeps) {
    const ask = inputBoxPasswordDeps().ask;
    this.passwords = new SharedPassword(
      (problem, left) => ask(problem, left),
      () => this.unlockWaiting(),
    );
    this.sync();
    this.subscriptions.push(
      vscode.window.registerWebviewViewProvider(CHAT_VIEW_ID, { resolveWebviewView: (view) => this.resolve(view) }, {
        webviewOptions: { retainContextWhenHidden: true },
      }),
      vscode.workspace.onDidChangeWorkspaceFolders(() => this.sync()),
    );
  }

  /** The panes in the order of the workspace's folders (at least one). */
  get panes(): readonly Pane[] {
    return this.current;
  }

  /**
   * The pane the commands act on. Until the panes are shown on their own (module comment),
   * this is the first pane, which the view `calu.chat` shows.
   */
  get front(): Pane {
    return this.current[0];
  }

  /**
   * Find the pane whose root folder holds a file.
   *
   * @param uri The file.
   * @returns The pane, or `undefined` if no pane's folder holds the file.
   */
  paneOf(uri: vscode.Uri): Pane | undefined {
    const folder = vscode.workspace.getWorkspaceFolder(uri);
    if (!folder) return undefined;
    const key = folder.uri.toString();
    return this.current.find((p) => p.key === key);
  }

  /**
   * End every pane at once (the window closes) and remove the registrations.
   *
   * @returns Nothing.
   */
  dispose(): void {
    for (const s of this.subscriptions.splice(0)) s.dispose();
    for (const pane of this.current.splice(0)) pane.dispose();
  }

  /**
   * Bring the panes in line with the workspace's folders (`paneFolders`, `folderChanges`):
   * start the panes of new folders, close those of removed ones, and keep the others with
   * their chats. If the first pane changed, the view `calu.chat` is handed to the new first
   * pane, whose webview then loads its state. Folders beyond `MAX_PANES` are named in a
   * notice, once per window.
   *
   * @returns Nothing.
   */
  private sync(): void {
    const workspace = (vscode.workspace.workspaceFolders ?? []).filter((f) => f.uri.scheme === 'file');
    const refs: FolderRef[] = workspace.map((f) => ({ uri: f.uri.toString(), name: f.name }));
    const { panes, dropped } = paneFolders(refs);
    const wanted: FolderRef[] = panes.length > 0 ? panes : [{ uri: NO_FOLDER, name: '' }];
    const { start, stop } = folderChanges(
      this.current.map((p) => p.key),
      wanted,
    );
    const before = this.current[0];
    for (const key of stop) {
      const pane = this.current.find((p) => p.key === key);
      if (pane) void pane.close();
    }
    const kept = new Map(this.current.filter((p) => !stop.includes(p.key)).map((p) => [p.key, p]));
    const starting = new Set(start.map((s) => s.uri));
    this.current = wanted.map((ref, index) => {
      const old = kept.get(ref.uri);
      if (old && !starting.has(ref.uri)) return old;
      const folder = workspace.find((f) => f.uri.toString() === ref.uri);
      return new Pane(folder, this.deps, this.passwords, index === 0);
    });
    if (this.view && this.current[0] !== before) {
      before?.chat.releaseView();
      this.current[0].chat.resolveWebviewView(this.view);
    }
    if (dropped.length > 0 && !this.droppedShown) {
      this.droppedShown = true;
      void vscode.window.showInformationMessage(
        `calu: only the first ${panes.length} root folders get a chat; these have none: ${dropped.map((d) => d.name).join(', ')}.`,
      );
    }
  }

  /**
   * Take the webview of `calu.chat` (WebviewViewProvider contract) and give it to the first
   * pane.
   *
   * @param view The view VSCode resolved.
   * @returns Nothing.
   */
  private resolve(view: vscode.WebviewView): void {
    this.view = view;
    view.onDidDispose(() => {
      if (this.view === view) this.view = undefined;
    });
    this.front.chat.resolveWebviewView(view);
  }

  /**
   * After a password was accepted: unlock, with that password and without a prompt, every
   * running bridge that is locked and has not tried it yet (design section 3: one prompt for
   * all bridges). Each such pane then connects to its folder's session.
   *
   * @returns Nothing.
   */
  private unlockWaiting(): void {
    for (const pane of this.current) {
      if (pane.bridge.status === 'running' && pane.bridge.locked && pane.passwords.fresh()) void pane.host.unlock();
    }
  }
}
