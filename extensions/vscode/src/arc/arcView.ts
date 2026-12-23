/**
 * The ARC view shows calu's chat channels of agents and people in a panel of its own
 * (agent/records/notes/arc-design.md, 6.4). It is shown and hidden without the chat.
 *
 *     view `calu.arc` (webview/arc/main.ts) ◄── ArcViewProvider ──► the front folder's bridge
 *                                                                    ide.arc.snapshot, ide.arc.line
 *
 * While the view is visible, the provider asks for a snapshot every `POLL_MS` and after every
 * line the person sends, except while another snapshot request is in flight. A poll asks with
 * `interactive` false, so it never opens the password prompt; a line the person sends may. The
 * bridge is the one of the folder whose chat is in front (`PaneGroup.front`), so the person is
 * the OS user of that folder's `calu ide`.
 */
import * as vscode from 'vscode';
import type { Bridge } from '../bridge';
import { errorCode, errorText } from '../bridge';
import { BridgeError } from '../bridgeProtocol';
import { renderHtml } from '../chatView';
import { parseArcToHost, type ArcToView } from '../shared/arc';

/** The id of the view in `package.json`. */
export const ARC_VIEW_ID = 'calu.arc';

/** How often a visible view asks for a new snapshot. */
export const POLL_MS = 3000;

/**
 * Say why the channels cannot be read.
 *
 * @param error What the snapshot request threw.
 * @returns For a login that needs the calu user password, how to give it from the view (a
 *   poll never asks; a line the person sends does); otherwise the bridge's message.
 */
export function readFailure(error: unknown): string {
  if (errorCode(error) === BridgeError.NEEDS_PASSWORD) {
    return 'calu needs your calu user password: send a line here (e.g. /list) to be asked for it, or unlock in the chat.';
  }
  return `The channels cannot be read: ${errorText(error)}`;
}

/** Provides the webview of the view `calu.arc` and talks to the bridge for it. */
export class ArcViewProvider implements vscode.WebviewViewProvider {
  private view: vscode.WebviewView | undefined;
  private timer: ReturnType<typeof setInterval> | undefined;
  /** The channel the view shows; "" lets the bridge choose the first. */
  private channel = '';
  /** True while a snapshot request is in flight, so polls do not pile up. */
  private reading = false;
  /** True after a read failed and before one succeeded: the view shows why, until then. */
  private readFailed = false;

  /**
   * Make the provider; nothing is shown before VSCode resolves the view.
   *
   * @param extensionUri Root of the extension, for the script and the stylesheet.
   * @param bridge Gives the bridge of the folder in front, or `undefined` without a folder.
   */
  constructor(
    private readonly extensionUri: vscode.Uri,
    private readonly bridge: () => Bridge | undefined,
  ) {}

  /**
   * Take the view's webview (WebviewViewProvider contract): load the script, follow the
   * view's visibility, and handle its messages.
   *
   * @param view The view VSCode made.
   * @returns Nothing.
   */
  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    const media = vscode.Uri.joinPath(this.extensionUri, 'media');
    const dist = vscode.Uri.joinPath(this.extensionUri, 'dist');
    view.webview.options = { enableScripts: true, localResourceRoots: [media, dist] };
    view.webview.html = renderHtml(view.webview, this.extensionUri, 'arc.js', ['arc.css'], 'ARC');
    view.webview.onDidReceiveMessage((raw: unknown) => void this.receive(raw));
    view.onDidChangeVisibility(() => this.follow());
    view.onDidDispose(() => {
      this.stop();
      if (this.view === view) this.view = undefined;
    });
    this.follow();
  }

  /** Stop polling; for the extension's deactivation. */
  dispose(): void {
    this.stop();
  }

  /** Poll while the view is visible, and not while it is hidden. */
  private follow(): void {
    if (this.view?.visible) {
      if (!this.timer) this.timer = setInterval(() => void this.read(false), POLL_MS);
      void this.read(false);
    } else {
      this.stop();
    }
  }

  /** Stop the poll timer. */
  private stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = undefined;
  }

  /**
   * Post a message to the view, if it is there.
   *
   * @param message The message.
   */
  private post(message: ArcToView): void {
    void this.view?.webview.postMessage(message);
  }

  /**
   * Handle a message of the view's script; anything malformed is dropped.
   *
   * @param raw What the script posted.
   * @returns A promise that resolves when the message was handled (never rejects).
   */
  private async receive(raw: unknown): Promise<void> {
    const message = parseArcToHost(raw);
    if (!message) return;
    if (message.type === 'ready') {
      await this.read(false);
    } else if (message.type === 'channel') {
      this.channel = message.channel;
      await this.read(false);
    } else {
      await this.send(message.channel, message.line);
    }
  }

  /**
   * Ask the bridge for a snapshot and show it, or say why there is none. Does nothing without
   * a view or while another read is in flight. The snapshot's channel becomes the channel in view.
   *
   * @param interactive True when the person asked for it: a password prompt may open.
   * @returns A promise that resolves when the view was told or the read was skipped (never
   *   rejects).
   */
  private async read(interactive: boolean): Promise<void> {
    const bridge = this.bridge();
    if (!this.view || this.reading) return;
    if (!bridge) {
      this.post({ type: 'answer', text: 'Open a folder to use calu.', error: true });
      return;
    }
    this.reading = true;
    try {
      await bridge.ensureStarted();
      const snapshot = await bridge.request('ide.arc.snapshot', this.channel ? { channel: this.channel } : {}, interactive);
      this.channel = snapshot.channel ?? '';
      this.post({ type: 'snapshot', snapshot });
      if (this.readFailed) {
        // The reason the channels could not be read no longer holds (a login came meanwhile).
        this.readFailed = false;
        this.post({ type: 'answer', text: '', error: false });
      }
    } catch (error) {
      this.readFailed = true;
      this.post({ type: 'answer', text: readFailure(error), error: true });
    } finally {
      this.reading = false;
    }
  }

  /**
   * Send a line the person typed, show the answer, and read again (skipped while
   * another read is in flight).
   *
   * @param channel The channel in view.
   * @param line The line.
   * @returns A promise that resolves when the view was told (never rejects).
   */
  private async send(channel: string, line: string): Promise<void> {
    const bridge = this.bridge();
    if (!bridge) {
      this.post({ type: 'answer', text: 'Open a folder to use calu.', error: true, toLine: true });
      return;
    }
    try {
      await bridge.ensureStarted();
      const result = await bridge.request('ide.arc.line', { channel, line });
      if (result.ok) {
        if (result.channel) this.channel = result.channel;
        this.post({ type: 'answer', text: result.answer, error: false, toLine: true });
      } else {
        this.post({ type: 'answer', text: result.message, error: true, toLine: true });
      }
    } catch (error) {
      this.post({ type: 'answer', text: `Not sent: ${errorText(error)}`, error: true, toLine: true });
    }
    await this.read(true);
  }
}
