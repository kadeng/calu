/**
 * One chat pane per root folder of the workspace (requirement 85,
 * 45923e43:agent/records/notes/vscode-multi-root-design.md, section 3).
 *
 *     root folder 1 ── Bridge 1 (calu ide in folder 1) ── ChatHost 1 ── ChatViewProvider 1 ──┐
 *     root folder 2 ── Bridge 2 (calu ide in folder 2) ── ChatHost 2 ── ChatViewProvider 2 ──┤
 *     ...                                         (up to MAX_PANES, `shared/folderTabs.ts`)  │
 *                                                                                            ▼
 *     view calu.chat: one webview, the shell (webview/shell.ts) with one frame per pane and the
 *     tab strip; messages in both directions are tagged with the pane's key (`ShellMessage`)
 *     all bridges ── one SharedPassword: one prompt, one held password (`shared/sharedPassword.ts`)
 *
 * A folder's bridge starts when the folder is in the workspace, not when its chat is first
 * shown, so that its session can ask for the user's attention. Adding or removing a root
 * folder starts or stops its pane. A window without a local folder has one pane without a
 * folder, whose bridge says "Open a folder to use calu." (as before requirement 85).
 *
 * The group keeps which pane is in view and the pin, saves both in the workspace state, and
 * sends them with the tabs and their attention state to the shell after every change. The
 * pane in view is `front`, which the commands act on. It changes when the user clicks a tab,
 * when a notification's "Show" asks for a pane, and when the active editor moves to a file of
 * another folder (`followEditor`), unless the pin is on. Following the editor only chooses
 * which frame the shell shows: it never opens the view and never moves the keyboard focus.
 *
 * The decisions are in `shared/folderTabs.ts`; this file connects them to VSCode.
 */

import * as vscode from 'vscode';
import { Bridge, inputBoxPasswordDeps } from './bridge';
import { CHAT_VIEW_ID, ChatViewProvider, renderShellHtml, type ChatOutlet } from './chatView';
import { ChatHost, type HostUi } from './host/chatHost';
import { asksAboutSession } from './shared/chatModel';
import { vscodeSessionsUi } from './sessions';
import { folderChanges, followEditor, frontAfterChange, paneFolders, panesToRetry, paneTabs, tabNames, type FolderRef, type FrontState } from './shared/folderTabs';
import { parseShellMessage, type ChatSettings, type HostMessage, type ShellHostMessage } from './shared/messages';
import { SharedPassword, type PasswordClient } from './shared/sharedPassword';

/** Key of the workspace state that held the last attached session before requirement 85. */
const LEGACY_SESSION_KEY = 'calu.lastAttachedSession';

/** Key of the workspace state that holds the pane in view and the pin (`FrontState`). */
const FRONT_KEY = 'calu.paneInView';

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

/**
 * Read the saved pane in view and pin defensively.
 *
 * @param saved What the workspace state holds under `FRONT_KEY`.
 * @returns The state; no pane and no pin for anything of another shape.
 */
function savedFront(saved: unknown): FrontState {
  const s = saved as { front?: unknown; pinned?: unknown } | undefined;
  return { front: typeof s?.front === 'string' ? s.front : undefined, pinned: s?.pinned === true };
}

/** What the pane group needs from `extension.ts`. */
export interface PaneGroupDeps {
  /** Root of the extension (for the webview's files). */
  extensionUri: vscode.Uri;
  /** The "calu" output channel; every bridge writes to it. */
  output: vscode.OutputChannel;
  /** The extension's version, sent in `ide.initialize`. */
  version: string;
  /** The workspace state: each pane's last attached session, the pane in view and the pin. */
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
   * Called after each change of a pane's view state, and with the new pane in view after it
   * changed.
   *
   * @param pane The pane.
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
  /** The view state; its frame in the shell is reached through the group. */
  readonly chat: ChatViewProvider;
  /** What the chat's messages and the bridge's events do. */
  readonly host: ChatHost;

  /**
   * Make the pane and start it: the host subscribes to the bridge, and the bridge starts in
   * the background if the pane has a folder. While the server is stopped, the host's timer
   * asks `ide.status` for it, which starts a few programs (`claude --version`, a sandbox
   * test).
   *
   * @param folder The root folder; `undefined` for the pane of a window without a folder.
   * @param ref The folder as the tabs name it (`NO_FOLDER` without a folder).
   * @param outlet The way to the pane's frame in the group's webview.
   * @param deps What the group got from `extension.ts`.
   * @param shared The password prompt and store of all panes.
   * @param first True for the first pane. It reads the session the window attached before
   *   requirement 85 (`LEGACY_SESSION_KEY`) if its folder has none stored yet. If it has a
   *   folder, it also removes that key from the workspace state, so that a session the user
   *   detached from does not come back from there. A session read from it is stored under
   *   the folder's key.
   */
  constructor(
    readonly folder: vscode.WorkspaceFolder | undefined,
    readonly ref: FolderRef,
    outlet: ChatOutlet,
    deps: PaneGroupDeps,
    shared: SharedPassword,
    first: boolean,
  ) {
    this.key = ref.uri;
    this.passwords = shared.client();
    const bridge = new Bridge(deps.output, deps.version, folder, this.passwords);
    this.bridge = bridge;
    this.chat = new ChatViewProvider(
      outlet,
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
      // A reloaded window attaches to the session this folder showed last (the bridge resumes
      // it through a running server if it stopped); otherwise to the session of the folder.
      // The id stays stored until the user detaches (requirement 88); if no session is
      // attached in the end, the chat asks with the "reattach-failed" card.
      remembered || undefined,
    );
    // Without a folder the old key is the pane's own (`sessionKey`) and stays.
    if (first && key !== LEGACY_SESSION_KEY) void deps.workspaceState.update(LEGACY_SESSION_KEY, undefined);
    this.host.start();
    if (folder) void bridge.ensureStarted().catch(() => {});
  }

  /** The folder's name, or "" without a folder. */
  get name(): string {
    return this.folder?.name ?? '';
  }

  /**
   * End the pane at once: stop the host's timers and kill the bridge without the shutdown
   * handshake (the window closes). Sessions keep running in the server.
   *
   * @returns Nothing.
   */
  dispose(): void {
    this.chat.frameGone();
    this.host.dispose();
    this.bridge.dispose();
  }

  /**
   * End the pane after its folder left the workspace: stop the host, and stop the bridge with
   * the shutdown handshake. Sessions keep running in the server.
   *
   * @returns A promise that resolves once the bridge is gone (never rejects).
   */
  async close(): Promise<void> {
    this.chat.frameGone();
    this.host.dispose();
    await this.bridge.stop();
    this.bridge.dispose();
  }
}

/** The panes of the window, one per root folder (see the module comment). */
export class PaneGroup implements vscode.Disposable {
  /** The panes in the order of the workspace's folders; never empty after the constructor. */
  private current: Pane[] = [];
  /** The webview of `calu.chat` (the shell) while it is resolved. */
  private view: vscode.WebviewView | undefined;
  /** The listeners on `view`. */
  private viewListeners: vscode.Disposable[] = [];
  /** The pane in view and the pin; saved in the workspace state. */
  private frontState: FrontState;
  /** The root folder of the last active editor in a root folder (`FollowInput.lastEditorFolder`). */
  private lastEditorFolder: string | undefined;
  /** The `panes` message sent to the shell last, as JSON; "" forces the next one. */
  private lastPanes = '';
  /** The badge value set last; -1 forces the next one. */
  private lastBadge = -1;
  /** The keys of the panes whose chat counted as visible at the last check. */
  private visibleKeys = new Set<string>();
  /** The keys of the panes that had a session attached at the last call of `retryWaiting`. */
  private attachedKeys = new Set<string>();
  /** True once the notice about folders beyond `MAX_PANES` was shown. */
  private droppedShown = false;
  /** The password prompt and the held password of all panes. */
  private readonly passwords: SharedPassword;
  private readonly subscriptions: vscode.Disposable[] = [];

  /**
   * Make the panes of the workspace's folders now, and follow later changes of the folders
   * and of the active editor. Registers the provider of the view `calu.chat` and the
   * listeners; all are disposed with the group. An accepted password unlocks the other
   * locked bridges (`unlockWaiting`).
   *
   * @param deps What the panes need from `extension.ts`.
   */
  constructor(private readonly deps: PaneGroupDeps) {
    const ask = inputBoxPasswordDeps().ask;
    this.passwords = new SharedPassword(
      (problem, left) => ask(problem, left),
      () => this.unlockWaiting(),
    );
    this.frontState = savedFront(deps.workspaceState.get(FRONT_KEY));
    this.lastEditorFolder = this.editorFolder(vscode.window.activeTextEditor);
    this.sync();
    this.subscriptions.push(
      vscode.window.registerWebviewViewProvider(CHAT_VIEW_ID, { resolveWebviewView: (view) => this.resolve(view) }, {
        webviewOptions: { retainContextWhenHidden: true },
      }),
      vscode.workspace.onDidChangeWorkspaceFolders(() => this.sync()),
      vscode.window.onDidChangeActiveTextEditor((editor) => this.follow(editor)),
    );
  }

  /** The panes in the order of the workspace's folders (at least one). */
  get panes(): readonly Pane[] {
    return this.current;
  }

  /** The pane in view: the one the shell shows and the commands act on. */
  get front(): Pane {
    return this.current.find((p) => p.key === this.frontState.front) ?? this.current[0];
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
   * Name a pane as its tab does, for texts that must say which folder they mean.
   *
   * @param pane The pane.
   * @returns The tab's text (`tabNames`) while there are two or more panes; `undefined` with
   *   one pane.
   */
  tabText(pane: Pane): string | undefined {
    if (this.current.length < 2) return undefined;
    const index = this.current.indexOf(pane);
    return index < 0 ? undefined : tabNames(this.current.map((p) => p.ref))[index];
  }

  /**
   * End every pane at once (the window closes) and remove the registrations.
   *
   * @returns Nothing.
   */
  dispose(): void {
    for (const s of this.subscriptions.splice(0)) s.dispose();
    for (const s of this.viewListeners.splice(0)) s.dispose();
    for (const pane of this.current.splice(0)) pane.dispose();
  }

  // ---------------------------------------------------------------- folders

  /**
   * Bring the panes in line with the workspace's folders (`paneFolders`, `folderChanges`):
   * start the panes of new folders, close those of removed ones, and keep the others with
   * their chats. The pane in view stays if its folder stays (`frontAfterChange`). The shell
   * gets the new list and drops the frames of removed panes. Folders beyond `MAX_PANES` are
   * named in a notice, once per window.
   *
   * @returns Nothing.
   */
  private sync(): void {
    const workspace = (vscode.workspace.workspaceFolders ?? []).filter((f) => f.uri.scheme === 'file');
    const refs: FolderRef[] = workspace.map((f) => ({ uri: f.uri.toString(), name: f.name, path: f.uri.fsPath }));
    const { panes, dropped } = paneFolders(refs);
    const wanted: FolderRef[] = panes.length > 0 ? panes : [{ uri: NO_FOLDER, name: '', path: '' }];
    const { start, stop } = folderChanges(
      this.current.map((p) => p.key),
      wanted,
    );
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
      return new Pane(folder, ref, this.outlet(ref.uri), this.deps, this.passwords, index === 0);
    });
    this.setFront(frontAfterChange(this.frontState, this.current.map((p) => p.key)));
    if (dropped.length > 0 && !this.droppedShown) {
      this.droppedShown = true;
      void vscode.window.showInformationMessage(
        `calu: only the first ${panes.length} root folders get a chat; these have none: ${dropped.map((d) => d.name).join(', ')}.`,
      );
    }
  }

  // ---------------------------------------------------------------- the pane in view

  /**
   * Take a new pane in view and pin. If either changed, save both in the workspace state. Then
   * tell the shell, the chats whose visibility changed, and `deps.onStateChange` (with the pane
   * in view).
   *
   * @param next The new state.
   * @returns Nothing.
   */
  private setFront(next: FrontState): void {
    const changed = next.front !== this.frontState.front || next.pinned !== this.frontState.pinned;
    this.frontState = next;
    if (changed) void this.deps.workspaceState.update(FRONT_KEY, next);
    this.sendPanes();
    this.updateVisibility();
    const front = this.front;
    if (front) this.deps.onStateChange(front);
  }

  /**
   * Find the root folder of an editor's file.
   *
   * @param editor The editor, or `undefined`.
   * @returns The folder's URI as a string; `undefined` without an editor or for a file outside
   *   every root folder.
   */
  private editorFolder(editor: vscode.TextEditor | undefined): string | undefined {
    if (!editor) return undefined;
    return vscode.workspace.getWorkspaceFolder(editor.document.uri)?.uri.toString();
  }

  /**
   * Follow the active editor (`followEditor`): bring the pane of its folder into view unless
   * the pin is on or the editor stayed in its folder. Only the shell's frame changes; the view
   * is not opened and the focus stays where it is.
   *
   * @param editor The new active editor, or `undefined`.
   * @returns Nothing.
   */
  private follow(editor: vscode.TextEditor | undefined): void {
    const editorFolder = this.editorFolder(editor);
    const target = followEditor({
      state: this.frontState,
      panes: this.current.map((p) => p.key),
      editorFolder,
      lastEditorFolder: this.lastEditorFolder,
    });
    if (editorFolder !== undefined) this.lastEditorFolder = editorFolder;
    if (target !== undefined) this.setFront({ front: target, pinned: this.frontState.pinned });
  }

  /**
   * Make a pane's chat visible without moving the keyboard focus if possible
   * (`ChatOutlet.reveal`). A resolved view is shown with `WebviewView.show(preserveFocus =
   * true)`; a view that was never resolved is opened with the `calu.chat.focus` command
   * (VSCode then moves the focus to it).
   *
   * @param key The pane's key.
   * @param bringIntoView True to bring the pane into view first; false to do nothing unless it
   *   is in view.
   * @returns A promise that resolves when the request was made (never rejects).
   */
  private async reveal(key: string, bringIntoView: boolean): Promise<void> {
    if (bringIntoView) {
      if (this.current.some((p) => p.key === key)) this.setFront({ front: key, pinned: this.frontState.pinned });
    } else if (this.front?.key !== key) {
      return;
    }
    try {
      if (this.view) this.view.show(true);
      else await vscode.commands.executeCommand(`${CHAT_VIEW_ID}.focus`);
    } catch {
      // The view container may be unavailable (e.g. during shutdown).
    }
  }

  // ---------------------------------------------------------------- the webview

  /**
   * Make the way from a pane's chat to its frame.
   *
   * @param key The pane's key.
   * @returns The outlet: `post` wraps the message for the shell; `visible` is true while the
   *   pane is in view and the view is visible; `reveal` is `PaneGroup.reveal`; `stateChanged`
   *   updates the strip and the badge, and lets the panes that wait for a server try again
   *   when a pane attached (`retryWaiting`).
   */
  private outlet(key: string): ChatOutlet {
    const group = this;
    return {
      post: (message: HostMessage) => this.post({ type: 'pane', pane: key, message }),
      get visible(): boolean {
        return group.view?.visible === true && group.front?.key === key;
      },
      reveal: (bringIntoView: boolean) => this.reveal(key, bringIntoView),
      stateChanged: () => {
        this.sendPanes();
        this.retryWaiting();
      },
    };
  }

  /**
   * Send a message to the shell if the view is resolved; drop it otherwise.
   *
   * @param message The message.
   * @returns Nothing.
   */
  private post(message: ShellHostMessage): void {
    void this.view?.webview.postMessage(message);
  }

  /**
   * Send the tabs, the pane in view and the pin to the shell if they changed since the last
   * time, and set the view's badge to the open decisions of all panes. A pane whose chat asks
   * what to do with its remembered session (`asksAboutSession`, requirement 88) marks its tab
   * while it is not in view (`paneTabs`), but does not count in the badge.
   *
   * @returns Nothing.
   */
  private sendPanes(): void {
    const waiting: Record<string, number> = Object.create(null) as Record<string, number>;
    const asking: string[] = [];
    let total = 0;
    for (const pane of this.current) {
      waiting[pane.key] = pane.chat.waiting;
      total += pane.chat.waiting;
      if (asksAboutSession(pane.chat.state)) asking.push(pane.key);
    }
    const front = this.front;
    if (!front) return;
    const message: ShellHostMessage = {
      type: 'panes',
      tabs: paneTabs(
        this.current.map((p) => p.ref),
        front.key,
        waiting,
        asking,
      ),
      inView: front.key,
      pinned: this.frontState.pinned,
    };
    const text = JSON.stringify(message);
    if (text !== this.lastPanes && this.view) {
      this.lastPanes = text;
      this.post(message);
    }
    if (this.view && total !== this.lastBadge) {
      this.lastBadge = total;
      this.view.badge = total ? { value: total, tooltip: `${total} step(s) wait for your decision` } : undefined;
    }
  }

  /**
   * Let the panes that wait for a server try their remembered session again once another
   * pane attached a session, which shows that a server answers (`panesToRetry`, requirement
   * 88). Each such pane attaches its remembered session again as "Restart it" does. Since
   * nobody asked for it, it does so as an automatic reattach (`ChatHost.reattachRemembered`).
   *
   * @returns Nothing. Remembers which panes are attached for the next call.
   */
  private retryWaiting(): void {
    const links = this.current.map((pane) => ({
      uri: pane.key,
      attached: pane.host.sessions.attachedId !== null,
      waitsForServer: pane.host.sessions.reattachFailure?.problem === 'no-server',
    }));
    const retry = panesToRetry(links, this.attachedKeys);
    this.attachedKeys = new Set(links.filter((link) => link.attached).map((link) => link.uri));
    for (const pane of this.current) if (retry.includes(pane.key)) void pane.host.reattachRemembered(true);
  }

  /**
   * Tell each pane's chat whose visibility (`ChatOutlet.visible`) changed since the last
   * check.
   *
   * @returns Nothing.
   */
  private updateVisibility(): void {
    for (const pane of this.current) {
      const visible = pane.chat.isVisible;
      if (visible === this.visibleKeys.has(pane.key)) continue;
      if (visible) this.visibleKeys.add(pane.key);
      else this.visibleKeys.delete(pane.key);
      pane.chat.visibilityChanged(visible);
    }
  }

  /**
   * Take the webview of `calu.chat` (WebviewViewProvider contract): load the shell into it and
   * listen to it. The frames of an earlier webview are gone.
   *
   * @param view The view VSCode resolved.
   * @returns Nothing.
   */
  private resolve(view: vscode.WebviewView): void {
    for (const s of this.viewListeners.splice(0)) s.dispose();
    for (const pane of this.current) pane.chat.frameGone();
    this.view = view;
    this.lastPanes = '';
    this.lastBadge = -1;
    const media = vscode.Uri.joinPath(this.deps.extensionUri, 'media');
    const dist = vscode.Uri.joinPath(this.deps.extensionUri, 'dist');
    view.webview.options = { enableScripts: true, localResourceRoots: [media, dist] };
    view.webview.html = renderShellHtml(view.webview, this.deps.extensionUri);
    this.viewListeners.push(
      view.webview.onDidReceiveMessage((raw: unknown) => this.receive(raw)),
      view.onDidChangeVisibility(() => this.updateVisibility()),
      view.onDidDispose(() => {
        if (this.view !== view) return;
        this.view = undefined;
        for (const s of this.viewListeners.splice(0)) s.dispose();
        for (const pane of this.current) pane.chat.frameGone();
        this.updateVisibility();
      }),
    );
    this.sendPanes();
    this.updateVisibility();
  }

  /**
   * Handle a message of the shell (validated with `parseShellMessage`; invalid ones are
   * dropped).
   *
   *     shellReady       the shell (re)loaded: every frame is new; the panes are sent again
   *     pane             to that pane's chat (`ChatViewProvider.receive`)
   *     showPane         a tab click: that pane comes into view
   *     setPin           the pin is switched
   *
   * @param raw The message as received.
   * @returns Nothing.
   */
  private receive(raw: unknown): void {
    const message = parseShellMessage(raw);
    if (!message) return;
    switch (message.type) {
      case 'shellReady':
        for (const pane of this.current) pane.chat.frameGone();
        this.lastPanes = '';
        this.sendPanes();
        return;
      case 'pane':
        this.current.find((p) => p.key === message.pane)?.chat.receive(message.message);
        return;
      case 'showPane':
        if (this.current.some((p) => p.key === message.pane)) this.setFront({ front: message.pane, pinned: this.frontState.pinned });
        return;
      case 'setPin':
        this.setFront({ front: this.frontState.front, pinned: message.pinned });
        return;
    }
  }

  // ---------------------------------------------------------------- passwords

  /**
   * After a password was accepted: call `ChatHost.unlock` for every running bridge that is
   * locked and has not tried the held password yet (design section 3: one prompt for all
   * bridges). Each such call joins the open prompt or opens one (`BridgeCore.unlock`), and the
   * pane connects to its folder's session once it holds a login.
   *
   * @returns Nothing.
   */
  private unlockWaiting(): void {
    for (const pane of this.current) {
      if (pane.bridge.status === 'running' && pane.bridge.locked && pane.passwords.fresh()) void pane.host.unlock();
    }
  }
}
