/**
 * The chat's host logic, shared by the VSCode extension (`src/extension.ts`) and the browser
 * pane of `calu web` (`pane/`): what a message of the chat view does, what an event of the
 * bridge does to the view, and the flows behind both (attach, send, decide, fork, honesty,
 * usage, a lost link, a stopped server).
 *
 *     chat view ──WebviewMessage──► ChatHost.handle ──► bridge (session.call, ide.*)
 *                                         │                    │
 *                                         └─ HostUi            └─ notifications ──► ChatHost
 *                                            (dialogs, files,      session.event ──► view
 *                                             links, settings)     ide.link      ──► view, lost link
 *
 *     platform     ChatView                      HostUi
 *     VSCode       ChatViewProvider (webview)    showInputBox, editors, diff views, settings panel
 *     web pane     the page itself               dialogs in the page, links into `calu web`
 *
 * Messages that only make sense on one platform (open a file in an editor, show the log, open
 * the settings) go to `HostUi.handle`. No `vscode` and no Node.js import.
 */

import type { IdeAttachResult } from '../bridgeProtocol';
import type { ChatSendParams, ConversationSettingSetParams } from '../protocol.generated';
import { commentMessageText, type SentComment } from '../shared/commentMessage';
import { BUSY_TEXT, type BusyHandle, BusyTracker, changesSession, sessionChangeBusy } from '../shared/busy';
import { buildHints } from '../shared/hints';
import { flagsForLevel } from '../shared/levels';
import type { HostMessage, WebviewMessage } from '../shared/messages';
import { lostCause, serverCheck, serverStoppedAfterLoss } from '../shared/serverLoss';
import { neutraliseBidi } from '../shared/bidi';
import { stoppedMessage } from '../shared/chatModel';
import { goneSession, namedSession } from '../shared/sessionPick';
import { presentSetting, rulesNotice, trustArgs } from '../shared/slashCommands';
import { describeStatusbar, statusbarOf } from '../shared/statusbar';
import { isAttached, own, sessionEntry, sessionTitle, sideHistory, type EscalationView, type ViewEvent, type ViewState } from '../shared/viewState';
import { errorText, type BridgeCore } from './bridgeCore';
import type { Disposable } from './emitter';
import { Sessions, type InputOptions, type SessionsUi } from './sessions';

/** Milliseconds between two refreshes of the session list while the chat view is visible. */
export const SESSIONS_REFRESH_MS = 10_000;

/** Most steps asked from `session.history` for the recorded turns above the transcript. */
const HISTORY_STEPS = 3000;

/** Least milliseconds between two `usage.get` requests that events of a running turn cause. */
const USAGE_REFRESH_MS = 2000;

/** Shown when a start attached another session than the remembered or linked one. */
const OTHER_SESSION =
  'The conversation that was opened here does not run any more. This is the session that runs in this folder now. '
  + 'The sessions list has the earlier conversation.';

/** Longest reason of a mark made by hand (the limit of `honesty.mark`). */
const MAX_MARK_REASON = 500;

/** Longest command a notification shows whole. */
const MAX_NOTIFIED_COMMAND = 200;

/** The input fields of a command that a notification may leave out next to the command itself. */
const COMMAND_FIELDS: readonly string[] = ['command', 'description', 'timeout'];

/**
 * Word the step of an escalation for a notification.
 *
 * @param card The escalation.
 * @returns `text`: the tool and its command, else the step in one line (`subject`), then the
 *   reason why a person is asked, if there is one. Command and reason are each cut to
 *   `MAX_NOTIFIED_COMMAND` characters. `whole`: true if the text shows everything that an
 *   Allow would approve: a short command on one line, without invisible characters, no
 *   other input than `COMMAND_FIELDS`, and a reason why a person is asked that is as short.
 */
function notifiedStep(card: EscalationView): { text: string; whole: boolean } {
  const command = typeof card.toolInput.command === 'string' ? card.toolInput.command : undefined;
  const step = command ?? card.subject ?? '';
  /** One line of at most `MAX_NOTIFIED_COMMAND` characters. */
  const short = (text: string): string => {
    const line = neutraliseBidi(text).replace(/\s+/g, ' ').trim();
    return line.length > MAX_NOTIFIED_COMMAND ? `${line.slice(0, MAX_NOTIFIED_COMMAND)}…` : line;
  };
  // VSCode draws "[text](command:...)" in a notification as a link; a space keeps it text.
  const plain = (text: string): string => short(text).replace(/\]\(/g, '] (');
  const shown = plain(step);
  const reason = plain(card.reason);
  const whole = command !== undefined && shown === short(command) && !/[\p{C}\u2028\u2029]/u.test(command) && command.length <= MAX_NOTIFIED_COMMAND && Object.keys(card.toolInput).every((key) => COMMAND_FIELDS.includes(key)) && !reason.endsWith('…');
  return { text: `${shown ? `${card.toolName}: ${shown}` : card.toolName}${reason ? ` — ${reason}` : ''}`, whole };
}

/** The chat view as the host sees it. */
export interface ChatView {
  /** The authoritative view state. */
  readonly state: ViewState;
  /** True while the user can see the view. */
  readonly isVisible: boolean;
  /**
   * Apply a view event to the state and the view.
   *
   * @param event The event.
   */
  dispatch(event: ViewEvent): void;
  /**
   * Send a message to the view's script (e.g. `restoreInput`).
   *
   * @param message The message.
   */
  send(message: HostMessage): void;
  /** Bring the view into sight. */
  reveal(): unknown;
  /**
   * Bring this chat into view on the user's request (a notification's "Show" or "Open"). In
   * VSCode with several root folders this shows the folder's chat, which `reveal` does not do
   * for a chat in the background. Optional: without it `reveal` is used.
   */
  present?(): unknown;
}

/** A message with buttons; the answer is the chosen button. */
export type Notify = (level: 'info' | 'warning' | 'error', text: string, ...buttons: string[]) => Promise<string | undefined>;

/** What the host logic needs from the platform besides the view. */
export interface HostUi {
  /** Append a line to the log. */
  log(line: string): void;
  /**
   * Ask a yes/no question in a modal dialog.
   *
   * @param question The question.
   * @param detail What answering yes does.
   * @param button Label of the yes button.
   * @returns True if the user chose the button.
   */
  confirm(question: string, detail: string, button: string): Promise<boolean>;
  /** Ask for a text (see `InputOptions`); `undefined` if cancelled. */
  input(options: InputOptions): Promise<string | undefined>;
  /** Show a message, optionally with buttons (not modal). */
  notify: Notify;
  /**
   * Show a short-lived status text (VSCode: the status bar).
   *
   * @param text The text.
   */
  flash(text: string): void;
  /** True if the platform's window has the focus. */
  focused(): boolean;
  /** The user's choice of notifications: "all", "decisions" or "off". */
  notificationMode(): 'all' | 'decisions' | 'off';
  /**
   * The file the user looks at, relative to the workspace, to suggest for "Trust a file".
   *
   * @returns The path, or "" if there is none.
   */
  activeFile(): string;
  /**
   * Called after the host stored a value in calu's settings (`honesty.check_human_edits`): an
   * open settings view reloads. A change for the attached conversation alone does not call it.
   */
  settingsChanged(): void;
  /**
   * Offer to install calu after the bridge reported that it is missing (once per start).
   */
  offerInstall(): void;
  /**
   * Called with every event of the attached session before it is applied (VSCode keeps the
   * edit diffs and refreshes the context document).
   *
   * @param method The event's method.
   * @param params The event's params.
   */
  sessionEvent(method: string, params: Record<string, unknown>): void;
  /**
   * Called after a session was attached, with the attach result.
   *
   * @param result The result of `ide.attach` / `ide.start`.
   */
  attached(result: IdeAttachResult): void;
  /**
   * Name the root folder of this chat when the window shows several (requirement 85).
   * Optional: a host with one chat leaves it out.
   *
   * @returns The folder's name as its tab shows it, or `undefined` while there is only one
   *   chat.
   */
  paneName?(): string | undefined;
  /**
   * Handle a message that is not the host logic's (open a file, a diff or a link, the log, the
   * settings, the checker instructions, the context documents, copying the server command,
   * installing calu).
   *
   * @param message The message.
   * @returns Resolves when it was handled; rejections are shown as a notice.
   */
  handle(message: WebviewMessage): Promise<void>;
}

/** The chat's host logic. Create one per chat: per root folder of a VSCode window, or per browser tab. */
export class ChatHost implements Disposable {
  /** The session commands. */
  readonly sessions: Sessions;
  /** Shows the slow actions in the chat (`ui.busy`); shared with `sessions`. */
  private readonly busy: BusyTracker;
  /** The run of `busy` "password" while an entered password is checked. */
  private passwordCheck: BusyHandle | undefined;
  private nextSideId = 1;
  /** Time (ms) of the last `usage.get` request. */
  private lastUsageAt = 0;
  private lastHints = '';
  private lastServerHelp = '';
  /** True once the install offer for a missing calu was made. */
  private installOffered = false;
  /** True once the password prompt was opened by itself for the running bridge. */
  private askedAtStart = false;
  /**
   * True from a lost link whose server stopped (`serverStoppedAfterLoss`) until a server is
   * found again or a session is attached: the chat shows "The calu server stopped".
   */
  private serverStopped = false;
  /** Local time of the last Retry that found no server; null before the first. */
  private serverRetriedAt: string | null = null;
  /** True while a look for the stopped server runs, so looks do not overlap. */
  private lookingForServer = false;
  private readonly subscriptions: Disposable[] = [];
  private timer: ReturnType<typeof setInterval> | undefined;

  /**
   * @param bridge The bridge client.
   * @param chat The chat view.
   * @param ui The platform's dialogs and actions.
   * @param sessionsUi The platform's session picker, server help and progress.
   * @param remember Stores the id of the last attached session (or null) for the next start.
   * @param remembered The id stored by `remember` at the last run, if any.
   */
  constructor(
    readonly bridge: BridgeCore,
    readonly chat: ChatView,
    private readonly ui: HostUi,
    sessionsUi: SessionsUi,
    remember: (sessionId: string | null) => void = () => undefined,
    remembered?: string,
  ) {
    this.busy = new BusyTracker((event) => this.dispatch(event));
    this.sessions = new Sessions(
      bridge,
      (event) => {
        this.dispatch(event);
        // A new session list may name the session of the "reattach-failed" card.
        if (event.method === 'ui.sessions') this.updateHints();
      },
      (result, resumed) => this.onAttached(result, resumed),
      () => this.updateHints(),
      sessionsUi,
      (id) => this.sessionName(id),
      remember,
      this.busy,
      (id) => this.openSession(id),
    );
    if (remembered) this.sessions.lastAttachedId = remembered;
  }

  /**
   * Name a session for the user.
   *
   * @param id The session's id.
   * @returns Its title (`sessionTitle`) from the session list, else from the chat's header if
   *   the chat shows that session; `undefined` if neither knows it.
   */
  private sessionName(id: string): string | undefined {
    const state = this.chat.state;
    const entry = sessionEntry(state, id);
    if (entry) return sessionTitle(entry);
    return id === state.session.sessionId ? sessionTitle({ id, name: '', directory: state.session.workspace ?? '' }) : undefined;
  }

  /**
   * Subscribe to the bridge and start the refresh timer. Call once.
   *
   * Side effects: on "running" the setup is checked and the workspace's session attached; on
   * "missing" calu's installation is offered once; notifications go to the view; while an
   * entered password is checked, the chat shows it (`ui.busy` "password"). The refresh timer
   * reloads the session list every `SESSIONS_REFRESH_MS` while the chat is visible. While the
   * chat shows "The calu server stopped", it also asks `ide.status` for the server (`lookForServer`)
   * at every tick while the chat is visible, else at every third; `ide.status` starts a few
   * programs (`claude --version`, a sandbox test).
   *
   * @returns Nothing.
   */
  start(): void {
    this.subscriptions.push(
      this.bridge.onStatus(({ status, message, version }) => {
        this.dispatch({
          method: 'bridge.status',
          params: { status, ...(message ? { message } : {}), ...(version ? { version } : {}) },
        });
        if (status !== 'running') this.sessions.attachedId = null;
        this.updateHints();
        if (status === 'missing' && !this.installOffered) {
          this.installOffered = true;
          this.ui.offerInstall();
        }
        if (status === 'running') {
          // Fresh bridge: check the setup, attach to the session of the workspace if one runs.
          this.askedAtStart = false;
          void this.connectWorkspace(true);
        }
      }),
      this.bridge.onLockedChange(() => this.updateHints()),
      // An entered password is checked by a database login: say so until the answer came, or
      // until the time limit of `BusyTracker` released the controls.
      this.bridge.onPasswordCheck((checking) => {
        this.passwordCheck?.end();
        this.passwordCheck = checking ? this.busy.hold('password', BUSY_TEXT.password) : undefined;
      }),
      this.bridge.onNotification((notification) => {
        if (notification.method === 'session.event') {
          const method = notification.params.method;
          const params = notification.params.params;
          if (typeof method !== 'string' || !params || typeof params !== 'object') return;
          this.onSessionEvent(method, params as Record<string, unknown>);
        } else if (notification.method === 'ide.link') {
          this.dispatch({ method: 'ui.link', params: notification.params });
          if (notification.params.state === 'lost') void this.onLinkLost(String(notification.params.message ?? ''), notification.params.cause);
        } else if (notification.method === 'ide.log') {
          this.ui.log(`[calu ide] ${String(notification.params.level ?? 'info')}: ${String(notification.params.message ?? '')}`);
        }
      }),
    );
    let ticks = 0;
    this.timer = setInterval(() => {
      ticks += 1;
      if (this.chat.isVisible) void this.sessions.refresh();
      // A stopped server is looked for at every tick while the chat is visible, else at every
      // third: `ide.status` starts a few programs (claude --version, a bwrap test).
      if (this.serverStopped && (this.chat.isVisible || ticks % 3 === 0)) void this.lookForServer(false);
    }, SESSIONS_REFRESH_MS);
    this.updateHints();
  }

  /**
   * Stop the timers (the refresh timer and the busy indicator's time limits) and the
   * subscriptions.
   *
   * @returns Nothing.
   */
  dispose(): void {
    if (this.timer !== undefined) clearInterval(this.timer);
    this.busy.dispose();
    for (const s of this.subscriptions.splice(0)) s.dispose();
  }

  /**
   * Apply a view event to the chat view. A `ui.starting` with a string `title` and without
   * `slow: true` also brings the chat into view. In VSCode the chat then updates the status bar
   * item and the pane group: the badge, the tab strip, and the panes that wait for a server,
   * which try their session again. In the browser pane it sets the title of the browser tab. An
   * escalation request also rings the chime when the escalation sound is on.
   *
   * @param event The event.
   * @returns Nothing.
   */
  dispatch(event: ViewEvent): void {
    this.chat.dispatch(event);
    // A session request that waits is shown in the chat: make sure the chat can be seen.
    if (event.method === 'ui.starting' && typeof event.params.title === 'string' && event.params.slow !== true) void this.chat.reveal();
  }

  /**
   * Show a message in the chat's main list.
   *
   * @param level "info", "warning" or "error".
   * @param text The message.
   * @returns Nothing.
   */
  notice(level: string, text: string): void {
    this.dispatch({ method: 'ui.notice', params: { level, text } });
  }

  /**
   * Show a comment "for Claude" in the chat's main list, after the session accepted it.
   *
   * The session sends no event for a comment, so the chat would show it only when Claude takes
   * it in. The entry is marked as not read yet until then (`ui.commentSent`).
   *
   * @param comment The comment as the session returned it (`comment.add`).
   * @returns Nothing.
   */
  commentSent(comment: SentComment): void {
    this.dispatch({ method: 'ui.commentSent', params: { text: commentMessageText(comment) } });
  }

  /**
   * Run an action and report a failure in the chat and the log.
   *
   * @param what What was attempted, e.g. "interrupt"; start of the error message.
   * @param action The action.
   * @returns True if the action finished without error.
   */
  async run(what: string, action: () => Promise<unknown>): Promise<boolean> {
    try {
      await action();
      return true;
    } catch (error) {
      this.ui.log(`[calu] ${what} failed: ${errorText(error)}`);
      this.notice('error', `${what} failed: ${errorText(error)}`);
      return false;
    }
  }

  // ---------------------------------------------------------------- messages of the view

  /**
   * Do what a validated message of the chat view asks (`WEBVIEW_CONTRACT.md` lists every
   * message). Failures are shown to the user, in the chat or as a message of the platform. Only
   * logged are the failures of refreshing the usage, of detaching and of taking back a session
   * request. Nothing is thrown.
   *
   * While an action that changes the session runs (`sessionChangeBusy`), a message that would
   * start another one (`changesSession`) is dropped, and `HostUi.flash` says what still runs.
   * The webview disables those controls too; this covers a click that came before its update.
   *
   * @param message The message.
   * @returns A promise that resolves when the message was handled.
   */
  async handle(message: WebviewMessage): Promise<void> {
    const state = this.chat.state;
    const running = changesSession(message.type) ? sessionChangeBusy(state) : null;
    if (running) {
      this.ui.flash(`calu: still busy (${running}). Try again when it has finished.`);
      return;
    }
    switch (message.type) {
      case 'ready':
      case 'stateReport':
        return; // handled by the view
      case 'send': {
        const params: ChatSendParams = {
          text: message.text,
          delivery: message.delivery,
          to: message.to,
          ...(message.images.length > 0
            ? { images: message.images.map((i) => ({ data: i.data, media_type: i.mediaType })) as ChatSendParams['images'] }
            : {}),
        };
        if (!(await this.run('Sending the message', () => this.bridge.session('chat.send', params)))) {
          this.chat.send({ type: 'restoreInput', text: message.text });
        }
        return;
      }
      case 'sendQueuedNow':
        await this.run('Sending the message now', () => this.bridge.session('chat.send_now', { id: message.id }));
        return;
      case 'retractQueued': {
        let text = '';
        const ok = await this.run('Retracting the message', async () => {
          text = String((await this.bridge.session('chat.retract', { id: message.id })).text ?? '');
        });
        if (ok && text) this.chat.send({ type: 'retracted', text });
        return;
      }
      case 'decide':
        if (message.rule) {
          // Added first, with the user login; a failure is said and the decision still goes.
          const { text, duration, scope } = message.rule;
          await this.run('Adding the temporary rule (the decision is sent anyway)', async () => {
            const { rule } = await this.bridge.request('ide.rules.add', { text, duration, scope });
            this.notice('info', `Temporary rule added: ${rule.line}`);
          });
        }
        await this.decide(message.escalationId, message.decision, message.note, message.answer);
        return;
      case 'ruleAdd':
        await this.run('Adding the temporary rule', async () => {
          const { rule } = await this.bridge.request('ide.rules.add', { command: message.command });
          this.notice('info', `Temporary rule added: ${rule.line}`);
        });
        return;
      case 'rulesList':
        await this.run('Listing the temporary rules', async () => {
          const { rules } = await this.bridge.request('ide.rules.list', {});
          this.notice('info', rulesNotice(rules));
        });
        return;
      case 'ruleRemove':
        await this.run('Removing the temporary rule', async () => {
          const { rule } = await this.bridge.request('ide.rules.remove', { id: message.id });
          this.notice('info', `Temporary rule removed: ${rule.line}`);
        });
        return;
      case 'sideAsk': {
        const id = this.nextSideId++;
        const history = sideHistory(state);
        this.dispatch({ method: 'ui.sideAsk', params: { id, question: message.question } });
        try {
          const result = await this.bridge.session('side.ask', {
            question: message.question,
            history: history as Parameters<typeof this.bridge.session<'side.ask'>>[1]['history'],
          });
          this.dispatch({ method: 'ui.sideAnswer', params: { id, answer: String(result.answer ?? '') } });
        } catch (error) {
          this.dispatch({ method: 'ui.sideAnswer', params: { id, error: errorText(error) } });
        }
        return;
      }
      case 'attach':
        await this.sessions.pick();
        return;
      case 'newSession':
        await this.sessions.newSession();
        return;
      case 'switchSession':
        await this.openSession(message.sessionId);
        return;
      case 'renameSession': {
        const entry = state.sessions.list.find((s) => s.id === message.sessionId);
        if (entry) await this.sessions.rename(entry.id, entry.name);
        return;
      }
      case 'refreshSessions':
        await this.bridge.ensureStarted().catch(() => {});
        await this.sessions.refresh(true);
        return;
      case 'detach':
        await this.sessions.detach();
        return;
      case 'startServer':
        this.sessions.startServer();
        return;
      case 'retryServer':
        await this.lookForServer(true);
        return;
      case 'reattach':
        await this.reattachRemembered();
        return;
      case 'restartBridge':
        await this.bridge.restart().catch(() => {});
        return;
      case 'setModel': {
        const model = message.model === 'default' ? null : message.model;
        if (await this.run('Changing the model', () => this.bridge.session('model.set', { model }))) {
          this.dispatch({ method: 'ui.model', params: { model } });
        }
        return;
      }
      case 'setEffort':
        // For this conversation alone. The effort is fixed when a run starts, so the choice
        // applies from the conversation's next resume or fork.
        await this.run('Changing the effort', async () => {
          if (!(await this.setConversationSetting(`${this.chat.state.session.agent.harness}.effort`, message.effort))) return;
          this.notice('info', `Effort "${message.effort}" applies to this conversation from its next resume or fork. Other sessions keep the default in Settings.`);
        });
        return;
      case 'setReportVerbosity':
        // For this conversation alone. The running agent hears of it with its next checked tool
        // call, and an idle one stays idle.
        await this.run('Changing the reporting level', () =>
          this.setConversationSetting(`${this.chat.state.session.agent.harness}.report_verbosity`, message.level),
        );
        return;
      case 'setLevel':
        await this.run('Changing the supervision level', () => this.bridge.session('auto_escalate.set', flagsForLevel(message.level)));
        return;
      case 'setPermissionMode':
        // The session answers every client with `permission_mode.changed`; the header follows it.
        await this.run("Switching Claude Code's permission mode", () => this.bridge.session('permission_mode.set', { mode: message.mode }));
        return;
      case 'refreshUsage':
        await this.refreshUsage();
        return;
      case 'usagePanel':
        await this.openUsagePanel();
        return;
      case 'interrupt':
        await this.run('Interrupting', () => this.bridge.session('interrupt', {}));
        return;
      case 'setPause':
        // The session answers every client with `pause.changed`; the button follows it.
        await this.run(message.paused ? 'Pausing' : 'Resuming', () => this.bridge.session('pause.set', { paused: message.paused }));
        return;
      case 'setStatusbar':
        // The session answers every client with `statusbar.update`; the toggle and the status
        // line follow it. The notice says what the command did; a refusal says why.
        await this.run('Setting the status bar', async () => {
          const info = await this.bridge.session('statusbar.set', { command: message.command });
          this.notice('info', describeStatusbar(statusbarOf(info as Record<string, unknown>)));
        });
        return;
      case 'arcCommand':
        // ARC: the session carries the line out for its own conversation (join, part, wake,
        // nick, list, who, or a line posted as the person). Never chat text, so Claude does not
        // read it; the answer is a notice, a refusal an error notice.
        await this.run('ARC', async () => {
          const result = (await this.bridge.session('arc.command', { command: message.command })) as { ok?: boolean; text?: string };
          this.notice(result.ok === false ? 'error' : 'info', `ARC: ${result.text ?? ''}`);
        });
        return;
      case 'unlock':
        await this.unlock();
        return;
      case 'rewindBefore':
      case 'forkBefore':
        await this.forkBefore(message.turn, message.uuid, message.type === 'rewindBefore');
        return;
      case 'forkConversation':
        await this.forkConversation();
        return;
      case 'startConversation':
        await this.startConversation(message.conversationId);
        return;
      case 'cancelStart':
        await this.sessions.cancelStart();
        return;
      case 'setHonestyMode':
        await this.run('Changing the honesty mode', async () => {
          if (!(await this.setConversationSetting('honesty.mode', message.mode))) return;
          this.notice('info', `Honesty mode "${message.mode}" applies to this conversation, its resumes and its forks.`);
        });
        return;
      case 'setHonestyJudging':
        await this.run('Changing the way of judging honesty', async () => {
          if (!(await this.setConversationSetting('honesty.judging', message.judging))) return;
          this.notice('info', `Honesty is judged by "${message.judging}" in this conversation, its resumes and its forks.`);
        });
        return;
      case 'setCheckHumanEdits':
        await this.run('Changing the check of your own saves', () => this.setCheckHumanEdits(message.value));
        return;
      case 'honestyReview':
        // Answer the click at once: the chip and the menu say "starting" and a second click
        // does nothing until the request returns, which can take minutes.
        this.dispatch({ method: 'ui.reviewAsked', params: { asked: true } });
        this.notice('info', 'The honesty review is starting. The honesty chip shows its progress; you are told when it has ended.');
        try {
          await this.run('The honesty review', async () => {
            const result = await this.bridge.session('honesty.review', {});
            // Say what happened: the chip alone changes quietly, or not at all.
            if (!result.ran) this.notice('warning', `No honesty review ran${result.problem ? `: ${result.problem}` : '.'}`);
            else this.notice('info', `The honesty review ran${result.problem ? `; ${result.problem}` : ' and judged every file'}. The honesty chip shows the state now.`);
          });
        } finally {
          this.dispatch({ method: 'ui.reviewAsked', params: { asked: false } });
        }
        return;
      case 'honestyReviewStop':
        await this.run('Stopping the honesty review', async () => {
          const result = await this.bridge.session('honesty.review.stop', {});
          if (!result.stopped) this.notice('info', 'No honesty review is running.');
          else this.notice('warning', 'The honesty review was stopped. Its files stay unreviewed, and calu starts no review by itself until you choose "Review now".');
        });
        return;
      case 'honestyTrust':
        await this.trustHonesty(message);
        return;
      case 'honestyClear':
        await this.run('Clearing the mark', () => this.bridge.session('honesty.clear', { mark_id: message.markId }));
        return;
      case 'honestyGraphGet':
        await this.sendHonestyGraph();
        return;
      case 'honestyMark':
        await this.markDishonest(message.path, message.symbol);
        return;
      case 'honestyDismiss':
        await this.run('Dropping the code to judge again', () =>
          this.bridge.session('honesty.dismiss', { recheck_ids: message.recheckIds as [number, ...number[]] }),
        );
        return;
      default:
        await this.run('The action', () => this.ui.handle(message));
    }
  }

  // ---------------------------------------------------------------- attaching

  /**
   * Take over the result of `ide.attach` / `ide.start`. Rebuild the chat view (or continue it,
   * with `resumed`), ask for the usage, and bring the chat into view. Also load what the replayed
   * events do not hold: the stored honesty settings unless `resumed`, and the recorded earlier
   * turns of the conversation unless the view has them already. A continued view lacks them when
   * the connection was lost before their answer came: `turnBase` is null until then.
   *
   * @param result The result.
   * @param resumed True if `result.events` are only those after the ones the chat view has.
   * @returns Nothing.
   */
  private onAttached(result: IdeAttachResult, resumed: boolean): void {
    this.serverStopped = false;
    this.serverRetriedAt = null;
    this.ui.attached(result);
    this.dispatch({ method: 'ui.attached', params: { ...(result as unknown as Record<string, unknown>), resumed } });
    void this.refreshUsage();
    void this.chat.reveal();
    if (!resumed || this.chat.state.turnBase === null) void this.loadHistory(result.session_id);
    if (!resumed) void this.loadStoredHonesty(result.session_id);
  }

  /**
   * Attach to a session that the user chose in the session list or the picker.
   *
   *     its process is gone (`stale`)   ──► `goneSession`: a notice says why nothing happens, or
   *                                         a dialog offers to resume its conversation
   *     another session was attached    ──► a notice: that one continues its conversation. The
   *                                         bridge does this for a session that no longer runs
   *
   * @param id The session's id; one that the list does not hold is ignored.
   * @returns A promise that resolves when it is attached, the user declined or the failure was
   *   shown (never rejects).
   */
  private async openSession(id: string): Promise<void> {
    const state = this.chat.state;
    const entry = state.sessions.list.find((s) => s.id === id);
    if (!entry) return;
    if (entry.stale) {
      const running = isAttached(state) && stoppedMessage(state) === '' ? state.session.conversationId : null;
      const gone = goneSession(entry, running);
      if (gone.kind === 'says') {
        this.notice('info', gone.text);
        return;
      }
      if (!(await this.ui.confirm(gone.question, gone.detail, 'Resume'))) return;
    }
    if (!(await this.sessions.attach(id)) || this.sessions.attachedId === id) return;
    this.notice('info', `The session ${namedSession(entry)} no longer runs. The session in this chat continues its conversation.`);
  }

  /**
   * Ask the attached session for its recorded conversation and put the turns that the replayed
   * events do not cover above the transcript (`ui.history`). Until the answer was applied, the
   * chat shows "Restoring the conversation…" (`ui.busy` "history"). A failure is logged and,
   * while the session is still attached, shown as a notice in the chat.
   *
   * @param sessionId The session the attach was for; the answer is dropped if another one is
   *   attached when it arrives.
   * @returns A promise that resolves when the answer was applied (never rejects).
   */
  private async loadHistory(sessionId: string): Promise<void> {
    try {
      await this.busy.run('history', BUSY_TEXT.history, async () => {
        const history = await this.bridge.session('session.history', { limit: HISTORY_STEPS });
        if (this.sessions.attachedId !== sessionId) return;
        this.dispatch({ method: 'ui.history', params: { session_id: sessionId, history: history as unknown as Record<string, unknown> } });
      });
    } catch (error) {
      this.ui.log(`[calu] the recorded conversation was not loaded: ${errorText(error)}`);
      if (this.sessions.attachedId === sessionId) this.notice('warning', `The earlier turns of the conversation were not loaded: ${errorText(error)}`);
    }
  }

  /**
   * After the bridge started or was unlocked: check the setup, attach again to the session
   * that was attached before the bridge went away (asking only for the events the chat has not
   * seen), else to the session of the workspace if one runs, and load the session list. If the
   * bridge reports that it is locked and the chat is visible, the calu user password is asked
   * for (once per bridge). If that prompt does not unlock the bridge (cancelled, too many wrong
   * passwords, an error), nothing more is tried: no session is attached and no list is loaded.
   *
   * The remembered session is kept when it cannot be attached (requirement 88), so every
   * connect tries it first: after an unlock, a Retry, a bridge restart. If it fails for a
   * reason other than a locked bridge and no session is attached afterwards, the chat shows
   * the "reattach-failed" card (`Sessions.reattachFailure`, `buildHints`).
   *
   * While it runs, the chat says which step runs (`ui.busy` "connect"): "Checking the setup…",
   * "Waiting for the calu user password…", "Listing the sessions…"; the attach shows its own
   * text (`Sessions.attach`, `Sessions.reattach`).
   *
   * If the bridge ends while the setup is checked, nothing more is tried: an attach would start
   * a new bridge, whose start connects again, and a `calu ide` that fails at every start would
   * be started without end. The chat shows that the bridge is gone and offers its restart.
   *
   * @param mayAsk False to skip the password prompt (after "Unlock", and when a stopped server
   *   was looked for).
   * @returns A promise that resolves when all of it was tried, when the prompt did not unlock
   *   the bridge, or when the bridge ended (never rejects).
   */
  async connectWorkspace(mayAsk: boolean): Promise<void> {
    await this.busy.run('connect', BUSY_TEXT.checking, async (say) => {
      const status = await this.sessions.refreshStatus();
      this.bridge.noteStatusLocked(status?.locked === true);
      if (status?.locked && mayAsk && this.chat.isVisible && !this.askedAtStart) {
        this.askedAtStart = true;
        say(BUSY_TEXT.waitingPassword);
        if (!(await this.bridge.unlock().catch(() => false))) return;
        say(BUSY_TEXT.checking);
        await this.sessions.refreshStatus();
      }
      if (this.bridge.status !== 'running') return;
      const before = this.sessions.lastAttachedId;
      const afterSeq = before !== null && this.chat.state.session.sessionId === before ? this.chat.state.lastSeq : 0;
      // Nobody asked for this reattach. While `serve.one_session_per_directory` is on, it does
      // not resume a session that another one in its directory took over (`Sessions.reattach`).
      // The workspace's session is attached then.
      if (!(await this.sessions.reattach(afterSeq, true)) && this.bridge.status === 'running') {
        const attached = await this.sessions.attach(null, true);
        // Another conversation than the one that was asked for, e.g. by a link of the sessions list.
        if (attached && before !== null && this.sessions.attachedId !== before) this.notice('warning', OTHER_SESSION);
      }
      if (this.bridge.status !== 'running') return;
      say(BUSY_TEXT.list);
      await this.sessions.refresh();
    });
  }

  /**
   * "Restart it" on the "reattach-failed" card (requirement 88): attach the remembered session
   * again. The bridge resumes a session that no longer runs in a new session through a running
   * server (D280); that session's id then replaces the remembered one. A failure updates the
   * card's reason (`Sessions.reattachFailure`); "no-server" also shows the server help. After
   * a failure the session list on the card is loaded again (`Sessions.refresh`).
   *
   * The pane group also calls it, with `automatic`, for a pane that waited for a server
   * (`PaneGroup.retryWaiting`); nobody pressed a button then.
   *
   * @param automatic True if the editor reattaches by itself (`Sessions.reattach`); false
   *   for the person's "Restart it".
   * @returns A promise that resolves when the attempt is over (never rejects).
   */
  async reattachRemembered(automatic = false): Promise<void> {
    const remembered = this.sessions.lastAttachedId;
    const afterSeq = remembered !== null && this.chat.state.session.sessionId === remembered ? this.chat.state.lastSeq : 0;
    if (await this.sessions.reattach(afterSeq, automatic)) return;
    void this.sessions.refresh();
  }

  /**
   * Ask the calu user password now (the chat's "Unlock" button), then connect.
   *
   * @returns A promise that resolves when the prompt was answered and the result applied.
   */
  async unlock(): Promise<void> {
    try {
      if (await this.bridge.unlock()) await this.connectWorkspace(false);
    } catch (error) {
      void this.ui.notify('error', `calu: ${errorText(error)}`);
    }
  }

  // ---------------------------------------------------------------- honesty

  /**
   * Find the scope that decides `honesty.mode` for the attached session and the value stored
   * there, as calu's terminal client does: the project's own setting wins over the global one.
   *
   * @param interactive True if the user asked for a change (a needed password is then asked).
   * @returns `project`: the session's project if a value of `honesty.mode` is stored for it, else `null`
   *   (the global scope); `mode`: the stored value, or `null` if it is unknown.
   * @throws (rejects) Error if the settings cannot be read.
   */
  private async storedHonesty(interactive: boolean): Promise<{ project: string | null; mode: string | null }> {
    const mode = (rows: readonly { key: string; value: unknown }[]): string | null => {
      const value = rows.find((r) => r.key === 'honesty.mode')?.value;
      return typeof value === 'string' ? value : null;
    };
    const project = this.chat.state.session.project;
    if (project) {
      const own = await this.bridge.request('ide.settings.get', { project }, interactive);
      if (own.rows.find((r) => r.key === 'honesty.mode')?.is_set) return { project, mode: mode(own.rows) };
    }
    return { project: null, mode: mode((await this.bridge.request('ide.settings.get', { project: null }, interactive)).rows) };
  }

  /**
   * Read the stored honesty mode for the header chip (`ui.honestyStored`), then the stored
   * `honesty.check_human_edits` for the menu (`ui.checkHumanEdits`). No password prompt;
   * failures are logged only.
   *
   * @param sessionId The session the attach was for; the answer is dropped if another one is
   *   attached when it arrives.
   * @returns A promise that resolves when the answer was applied (never rejects).
   */
  private async loadStoredHonesty(sessionId: string): Promise<void> {
    try {
      const stored = await this.storedHonesty(false);
      if (this.sessions.attachedId === sessionId) this.dispatch({ method: 'ui.honestyStored', params: { mode: stored.mode } });
      const own = await this.storedCheckHumanEdits(false);
      if (this.sessions.attachedId === sessionId) this.dispatch({ method: 'ui.checkHumanEdits', params: { value: own.value } });
    } catch (error) {
      this.ui.log(`[calu] the stored honesty mode was not read: ${errorText(error)}`);
    }
  }

  /**
   * Read `honesty.check_human_edits` as it applies to the attached session's project (the
   * project's own value, else the global one, else the default).
   *
   * @param interactive True if the user asked for a change (a needed password is then asked).
   * @returns `project`: the session's project, or `null` without one (the global scope);
   *   `value`: the stored value, or `null` if it is unknown.
   * @throws (rejects) Error if the settings cannot be read.
   */
  private async storedCheckHumanEdits(interactive: boolean): Promise<{ project: string | null; value: boolean | null }> {
    const project = this.chat.state.session.project ?? null;
    const result = await this.bridge.request('ide.settings.get', { project }, interactive);
    const value = result.rows.find((r) => r.key === 'honesty.check_human_edits')?.value;
    return { project, value: typeof value === 'boolean' ? value : null };
  }

  /**
   * Store `honesty.check_human_edits` in the settings of the attached session's project (or the
   * global settings without a project), as the settings dialog does for a boolean, and show
   * the new value in the menu. The running session reads the change by itself.
   *
   * @param value True to check every save the user makes in an attached editor.
   * @returns A promise that resolves when the value was stored and a notice was shown.
   * @throws (rejects) Error if no session is attached (nothing is stored: the project would
   *   not be known), or if the setting cannot be stored (a missing password is asked for).
   */
  private async setCheckHumanEdits(value: boolean): Promise<void> {
    if (!isAttached(this.chat.state)) {
      throw new Error("Attach a session first; this changes the setting of its project. The defaults are in calu's Settings.");
    }
    const project = this.chat.state.session.project ?? null;
    await this.bridge.request('ide.settings.set', { key: 'honesty.check_human_edits', value, project });
    this.dispatch({ method: 'ui.checkHumanEdits', params: { value } });
    this.ui.settingsChanged();
    const where = project ? `the settings of the project ${project}` : "calu's global settings";
    this.notice('info', `Checking your own saves is ${value ? 'on' : 'off'} (stored in ${where}).`);
  }

  /**
   * Change a setting for the attached conversation alone (`conversation_settings.set`):
   * calu's stored settings and other sessions keep their values; resumes and forks of the
   * conversation inherit it. The session answers every client with
   * `conversation_settings.changed`, which the view follows. The value that is in force
   * already (`presentSetting`) is not sent, and `HostUi.flash` says so: the conversation keeps
   * following calu's stored settings.
   *
   * @param key "honesty.mode", "honesty.judging", or the reporting level or the effort of the
   *   session's harness (`<harness>.report_verbosity`, `<harness>.effort`).
   * @param value The new value ("default" is a value of the effort and the reporting level).
   * @returns True when the session took the change; false if the value is in force already.
   * @throws (rejects) Error if no session is attached ("Attach a session first …") or the
   *   session refused the change.
   */
  private async setConversationSetting(
    key: ConversationSettingSetParams['key'],
    value: string,
  ): Promise<boolean> {
    if (!isAttached(this.chat.state)) {
      throw new Error("Attach a session first; this changes the attached conversation. The defaults for new sessions are in calu's Settings.");
    }
    if (presentSetting(this.chat.state, key) === value) {
      this.ui.flash(`calu: "${value}" applies already; nothing was changed.`);
      return false;
    }
    await this.bridge.session('conversation_settings.set', { key, value });
    return true;
  }

  /**
   * Certify a commit or a file's present content as honest for the user (`honesty.trust`).
   *
   * Side effects: with `ask`, an input asks for the commit ("REV" or "WORKTREE REV", as `/trust`
   * in `calu attach`) or the file (`HostUi.activeFile` is suggested). A confirmation then asks;
   * only its button sends the request, and a notice in the chat says what was recorded. Errors
   * (no attached session, a rev that names no commit, an unreadable file) are shown as a notice.
   *
   * @param target The `honestyTrust` message: no fields for HEAD, `rev` and `checkout` for a
   *   commit, `path` (relative to the workspace, or absolute) for a file, `ask` to ask first.
   * @returns Nothing; cancelling does nothing.
   */
  async trustHonesty(target: Extract<WebviewMessage, { type: 'honestyTrust' }>): Promise<void> {
    let { rev, checkout, path } = target;
    if (target.ask === 'rev') {
      const typed = await this.ui.input({
        title: 'calu: trust a commit as honest',
        prompt: 'A commit id, branch or tag. For a commit of a worktree, its name first: "agent-a1b2 main".',
        value: 'HEAD',
        validate: (text) => (trustArgs(text) ? undefined : 'At most a worktree and a commit, branch or tag.'),
      });
      const words = typed === undefined ? undefined : trustArgs(typed);
      if (!words) return;
      ({ rev, checkout } = words);
    } else if (target.ask === 'file') {
      const typed = await this.ui.input({
        title: 'calu: trust a file as honest',
        prompt: 'The file, relative to the workspace. Its present content is recorded as honest.',
        value: this.ui.activeFile(),
      });
      if (!typed?.trim()) return;
      path = typed.trim();
    }
    const commit = `${rev ?? 'HEAD'}${checkout ? ` in the worktree ${checkout}` : ''}`;
    const yes = await this.ui.confirm(
      path !== undefined ? `calu: trust the present content of ${path}?` : `calu: trust ${commit}?`,
      path !== undefined
        ? 'The file as it is now is recorded as honest; a later change makes it unreviewed again.'
        : 'The commit it names now is recorded as honest; it becomes the baseline of the honesty state.',
      'Trust',
    );
    if (!yes) return;
    await this.run(path !== undefined ? `Trusting ${path}` : `Trusting ${commit}`, async () => {
      const result = await this.bridge.session(
        'honesty.trust',
        path !== undefined ? { path } : { rev: rev ?? 'HEAD', ...(checkout ? { checkout } : {}) },
      );
      const what = result.commit_id ? `Commit ${result.commit_id.slice(0, 12)} (${commit})` : (result.path ?? path ?? commit);
      const now = result.commit_id ? 'is trusted now; it is the baseline of the honesty state.' : 'is trusted now.';
      this.notice('info', result.recorded ? `${what} ${now}` : `${what} was trusted already.`);
    });
  }

  /**
   * Ask the attached session for its honesty graph (`honesty.graph`) and send the answer to
   * the chat view as `honestyGraph`. A failure is sent as the message's `error` and logged; it
   * is not shown as a notice, because the graph view shows it.
   *
   * @returns A promise that resolves when the answer was sent (never rejects).
   */
  private async sendHonestyGraph(): Promise<void> {
    const sessionId = this.sessions.attachedId;
    try {
      const graph = await this.bridge.session('honesty.graph', {});
      this.chat.send({ type: 'honestyGraph', sessionId, graph });
    } catch (error) {
      this.ui.log(`[calu] the honesty graph was not loaded: ${errorText(error)}`);
      this.chat.send({ type: 'honestyGraph', sessionId, graph: null, error: errorText(error) });
    }
  }

  /**
   * Record a unit or a whole file as dishonest for the user (`honesty.mark`).
   *
   * Side effects: an input asks for the reason in one line. Only an accepted, non-blank reason
   * sends the request. An error (no attached session, a file that is not in the project) is
   * shown as a notice.
   *
   * @param path The file, relative to the workspace.
   * @param symbol The dotted name of the unit; "" for the whole file.
   * @returns Nothing; cancelling does nothing.
   */
  private async markDishonest(path: string, symbol: string): Promise<void> {
    const what = symbol ? `${symbol} in ${path}` : path;
    const typed = await this.ui.input({
      title: 'calu: mark as dishonest',
      prompt: `What is wrong with ${what}? One sentence; the mark stays open until the code is fixed or the mark is cleared.`,
      validate: (text) => (!text.trim() ? 'A reason is needed.' : text.trim().length > MAX_MARK_REASON ? `At most ${MAX_MARK_REASON} characters.` : undefined),
    });
    const reason = typed?.trim();
    if (!reason || reason.length > MAX_MARK_REASON) return;
    await this.run(`Marking ${what} as dishonest`, () => this.bridge.session('honesty.mark', { path, symbol, reason }));
  }

  // ---------------------------------------------------------------- hints and usage

  /**
   * Recompute the setup hints and the server help of the chat view, and send them if they
   * changed.
   *
   * @returns Nothing.
   */
  updateHints(): void {
    const sessions = this.sessions;
    const attached = sessions.attachedId !== null;
    const failure = sessions.reattachFailure;
    const hints = buildHints({
      reattachFailed: failure
        ? { session: this.sessionName(failure.sessionId) ?? failure.sessionId.slice(0, 8), problem: failure.problem, detail: failure.detail }
        : null,
      caluMissing: this.bridge.status === 'missing',
      status: sessions.status,
      attached,
      noServer: sessions.noServer,
      locked: this.bridge.locked && !attached,
      serverStopped: this.serverStopped,
      serverRetriedAt: this.serverRetriedAt,
    });
    const hintsText = JSON.stringify(hints);
    if (hintsText !== this.lastHints) {
      this.lastHints = hintsText;
      this.dispatch({ method: 'ui.hints', params: { hints } });
    }
    // The empty state shows how to start the server; an attached view does not need it.
    const help = !attached && this.bridge.status === 'running' ? sessions.serverHelp() : null;
    const helpText = JSON.stringify(help);
    if (helpText !== this.lastServerHelp) {
      this.lastServerHelp = helpText;
      this.dispatch({ method: 'ui.serverHelp', params: help ? { ...help } : {} });
    }
  }

  /**
   * Ask the attached session for the usage panel (`usage.panel`): `ui.usagePanel` "asking"
   * first, then the answer or the refusal. Without an attached session nothing is asked.
   *
   * @returns A promise that resolves when the answer or the refusal was applied.
   */
  private async openUsagePanel(): Promise<void> {
    if (!isAttached(this.chat.state)) return;
    this.dispatch({ method: 'ui.usagePanel', params: { phase: 'asking' } });
    try {
      const result = await this.bridge.session('usage.panel', {});
      this.dispatch({ method: 'ui.usagePanel', params: { result: result as unknown as Record<string, unknown> } });
    } catch (error) {
      this.dispatch({ method: 'ui.usagePanel', params: { error: errorText(error) } });
    }
  }

  /**
   * Ask the attached session for its usage and put the answer into the chat view. Failures
   * are logged only.
   *
   * @returns A promise that resolves when the answer was applied.
   */
  async refreshUsage(): Promise<void> {
    if (!isAttached(this.chat.state)) return;
    this.lastUsageAt = Date.now();
    try {
      const usage = await this.bridge.session('usage.get', {});
      this.dispatch({ method: 'ui.usage', params: usage as unknown as Record<string, unknown> });
    } catch (error) {
      this.ui.log(`[calu] the usage of the session was not read: ${errorText(error)}`);
    }
  }

  // ---------------------------------------------------------------- undo, fork, decisions

  /**
   * Find the conversation's number of the turn a user message of the chat belongs to.
   *
   * @param turn The turn as the view counted it (`UserItem.turn`).
   * @param uuid Claude Code's id of the message, if known.
   * @returns The `index` of the recorded turn whose prompt has `uuid` (`session.history`); if
   *   none is found or the history cannot be read, `turn`. While the history is read, the chat
   *   shows "Finding the message in the conversation…" (`ui.busy` "fork").
   */
  private async conversationTurn(turn: number, uuid: string | undefined): Promise<number> {
    if (!uuid) return turn;
    try {
      const history = await this.busy.run('fork', BUSY_TEXT.fork, () => this.bridge.session('session.history', { limit: 1000 }));
      const found = (history.turns ?? []).find((t) => t.prompt_uuid === uuid);
      return found ? found.index : turn;
    } catch (error) {
      this.ui.log(`[calu] the recorded turns of the conversation were not read: ${errorText(error)}`);
      return turn;
    }
  }

  /**
   * Start a session that continues the attached conversation from before one of its turns. The
   * attached session stops when the new one starts, if the same server runs it and
   * `serve.one_session_per_directory` is on (the default). "Rewind" says so in its confirmation,
   * "Fork from here" only in its tooltip.
   *
   * @param turn The turn as the view counted it.
   * @param uuid Claude Code's id of the user message, if known.
   * @param rewind True for "Rewind": asks for a confirmation first and puts the message's text
   *   back into the input afterwards. False for "Fork from here".
   * @returns A promise that resolves when the session started, failed or the user cancelled.
   */
  private async forkBefore(turn: number, uuid: string | undefined, rewind: boolean): Promise<void> {
    const state = this.chat.state;
    const conversation = state.session.conversationId;
    if (!isAttached(state) || !conversation) {
      void this.ui.notify('info', 'calu: attach to a session with a conversation first.');
      return;
    }
    const message = (own(state.items, 'main') ?? []).find((i) => i.kind === 'user' && (uuid ? i.uuid === uuid : i.turn === turn));
    const number = await this.conversationTurn(turn, uuid);
    if (number < 2) {
      void this.ui.notify('info', 'calu: this is the first message of the conversation, so nothing would be kept. Start a new session instead.');
      return;
    }
    if (rewind) {
      const yes = await this.ui.confirm(
        'calu: rewind to before this message?',
        'A new session starts that continues the conversation from before that turn. Files are not ' +
          `reverted: what ${state.session.agent.name} changed since then stays on disk. The current session stops when the new one starts, ` +
          `unless serve.one_session_per_directory is off. /start ${conversation} takes its conversation up again.`,
        'Rewind',
      );
      if (!yes) return;
    }
    const started = await this.sessions.forkBefore(conversation, number, rewind);
    if (started && rewind && message?.kind === 'user') this.chat.send({ type: 'restoreInput', text: message.text });
  }

  /**
   * Start a new session from a copy of the attached conversation. Without a conversation a
   * notice is shown and nothing starts. A session of this server in the folder, the attached
   * one included, stops when the fork starts (`serve.one_session_per_directory`).
   *
   * @returns A promise that resolves when the session started or the notice or failure was
   *   shown.
   */
  async forkConversation(): Promise<void> {
    const conversation = this.chat.state.session.conversationId;
    if (!conversation) {
      void this.ui.notify('info', 'calu: attach to a session with a conversation first.');
      return;
    }
    await this.sessions.forkConversation(conversation);
  }

  /**
   * Take a conversation up again in a new session in this folder (`/start`), as `/start` of the
   * terminal clients does for a stopped session:
   *
   *     no conversation named, and this chat has none   ──► a notice, nothing starts
   *     the attached session runs                        ──► asks first; it stops if confirmed
   *     otherwise                                        ──► Sessions.resumeConversation
   *
   * A session of this server in the folder stops when the resumed one starts
   * (`serve.one_session_per_directory`).
   *
   * @param conversationId The conversation; default: the conversation of this chat (also of
   *   a session that ended).
   * @returns A promise that resolves when the session started, the failure was shown or the
   *   person declined.
   */
  async startConversation(conversationId?: string): Promise<void> {
    const state = this.chat.state;
    const conversation = conversationId ?? state.session.conversationId;
    if (!conversation) {
      void this.ui.notify('info', 'calu: this chat has no conversation to take up. /start <conversation id> names one.');
      return;
    }
    if (isAttached(state) && state.session.state !== 'stopped' && state.session.state !== 'failed') {
      const yes = await this.ui.confirm(
        `calu: take up the conversation ${conversation}?`,
        'A new session resumes it in this folder. The session attached now is running; it stops.',
        'Take it up',
      );
      if (!yes) return;
    }
    await this.sessions.resumeConversation(conversation);
  }

  /**
   * Tell whether the user cannot see the chat right now.
   *
   * @returns True if the chat is hidden or the window does not have the focus.
   */
  private chatUnseen(): boolean {
    return !this.chat.isVisible || !this.ui.focused();
  }

  /**
   * Send the user's decision on an open escalation and mark the card pending.
   *
   * @param key The escalation's state key (`EscalationView.key`).
   * @param decision "allow" or "deny".
   * @param note Optional note for Claude.
   * @param answer Optional answer to the agent's questions.
   * @returns A promise that resolves when the decision was sent or the failure was shown.
   */
  private async decide(key: string, decision: 'allow' | 'deny', note?: string, answer?: string): Promise<void> {
    const escalation = own(this.chat.state.escalations, key);
    if (!escalation || escalation.status !== 'open') return;
    this.dispatch({
      method: 'ui.decisionPending',
      params: { escalation_key: escalation.key, ...(answer !== undefined ? { answer } : {}) },
    });
    const sent = await this.run('Sending the decision', () =>
      this.bridge.session('escalation.decide', {
        escalation_id: escalation.escalationId,
        decision,
        note: note ?? null,
        answer: answer ?? null,
      }),
    );
    if (!sent) this.dispatch({ method: 'ui.decisionFailed', params: { escalation_key: escalation.key } });
  }

  /**
   * Bring this chat into view on the user's request (`ChatView.present`, else `reveal`).
   *
   * @returns A promise that resolves when the request was made.
   */
  private async present(): Promise<void> {
    await (this.chat.present ? this.chat.present() : this.chat.reveal());
  }

  /**
   * Show a notification for an escalation or a question that arrived while the chat cannot be
   * seen: "approval needed" with the step and Allow / Deny / Open, or "Claude asks" with Open.
   * Allow is offered only if the notification shows the whole step (`notifiedStep`). With several
   * chats (`HostUi.paneName`), the text starts with "calu: the session in <folder> needs you."
   * and the button is "Show". "Open" and "Show" bring this chat into view (`present`). VSCode
   * cannot withdraw a notification: Allow and Deny on one whose step was decided meanwhile, or
   * whose session is no longer shown, decide nothing and say so.
   *
   * @param params The params of `escalation.request` (already applied to the state).
   * @returns A promise that resolves after the user's choice was handled.
   */
  private async announceEscalation(params: Record<string, unknown>): Promise<void> {
    const id = typeof params.escalation_id === 'string' ? params.escalation_id : '';
    const card = Object.values(this.chat.state.escalations)
      .filter((e) => e.escalationId === id && e.status === 'open')
      .pop();
    if (!card) return;
    const folder = this.ui.paneName?.();
    const lead = folder ? `calu: the session in ${folder} needs you. ` : 'calu: ';
    const show = folder ? 'Show' : 'Open';
    if (card.questions.length > 0) {
      const question = card.questions[0].question.replace(/\s+/g, ' ').slice(0, 200);
      const choice = await this.ui.notify('info', `${lead}${this.chat.state.session.agent.name} asks: ${question}`, show);
      if (choice === show) await this.present();
      return;
    }
    const step = notifiedStep(card);
    const choice = await this.ui.notify('warning', `${lead}${folder ? 'Approval' : 'approval'} needed: ${step.text}`, ...(step.whole ? ['Allow'] : []), 'Deny', show);
    if (choice === show) await this.present();
    else if (choice !== 'Allow' && choice !== 'Deny') return;
    else if (own(this.chat.state.escalations, card.key)?.status !== 'open') this.ui.flash('calu: this step no longer waits for a decision.');
    else await this.decide(card.key, choice === 'Allow' ? 'allow' : 'deny');
  }

  // ---------------------------------------------------------------- bridge events

  /**
   * Handle one event of the attached session.
   *
   * Side effects:
   *   - Calls `ui.sessionEvent` and dispatches the event to the chat view.
   *   - When the session reports another honesty mode, reads the stored mode again
   *     (`loadStoredHonesty`): the session follows a change of the stored settings, whoever
   *     made it, and the header compares the two.
   *   - On `turn.result`, and on `usage.update` at most every `USAGE_REFRESH_MS`, asks the
   *     session for its usage (`usage.get`, via `refreshUsage`).
   *   - Shows a notification for an escalation (unless the notification mode is "off") and, in
   *     mode "all", for a finished turn. Both appear only while the person cannot see the chat.
   *     That is the case when the chat is not visible or the window lacks the focus (`chatUnseen`).
   *     With several chats (`HostUi.paneName`) the notification names the folder. Its button
   *     brings this chat into view (`present`). For an escalation the button is "Show" with
   *     several chats and "Open" with one; for a finished turn it is "Open".
   *
   * @param method The event's method.
   * @param params The event's params.
   * @returns Nothing.
   */
  private onSessionEvent(method: string, params: Record<string, unknown>): void {
    this.ui.sessionEvent(method, params);
    const honestyMode = this.chat.state.honesty?.mode;
    this.dispatch({ method, params });
    const attached = this.sessions.attachedId;
    if (attached && this.chat.state.honesty?.mode !== honestyMode) void this.loadStoredHonesty(attached);
    const mode = this.ui.notificationMode();
    if (method === 'escalation.request' && mode !== 'off' && this.chatUnseen()) void this.announceEscalation(params);
    if (method === 'turn.result') {
      void this.refreshUsage();
      if (mode === 'all' && this.chatUnseen()) {
        const folder = this.ui.paneName?.();
        const text = folder ? `calu: the turn in ${folder} finished.` : 'calu: turn finished.';
        void this.ui.notify('info', text, 'Open').then((choice) => (choice === 'Open' ? this.present() : undefined));
      }
    }
    // Claude Code reports its limits while it works: the context meter is asked again then
    // (not more often than every `USAGE_REFRESH_MS`), so that it moves during a long turn.
    if (method === 'usage.update' && Date.now() - this.lastUsageAt >= USAGE_REFRESH_MS) void this.refreshUsage();
  }

  /**
   * React to a lost connection to the session (`shared/serverLoss.ts`). A session that was
   * started again, after an escalation timed out or by another client, runs under a new id: the
   * chat follows it without a word. In all other cases, and if that fails: Nothing answers at the
   * session's address and no server runs: say "The calu server stopped" with "Start server" and
   * "Retry", beside the session's card "Resume the conversation" (`stoppedMessage`). If the
   * session's address does not answer but a server runs, that server was started again meanwhile:
   * the chat goes on with the conversation as `lookForServer` does after a longer outage. If that
   * may not be (another session took the directory over, or it is the same server and somebody
   * ended the session: `after_loss` of `ide.attach`) or fails, it shows that card alone and
   * no notification. For a session that had said before that it stopped
   * (`ViewState.link.stopped`), whatever the cause is, the stopped server is named only if
   * `ide.status` says for sure that none runs. Any other loss: offer to attach
   * again; "Attach again" tries the same session first and opens the session picker if that fails
   * for any reason.
   *
   * @param message The bridge's explanation.
   * @param cause The bridge's `cause` (untrusted; missing from an older calu).
   * @returns A promise that resolves after the user's choice was handled.
   */
  private async onLinkLost(message: string, cause: unknown): Promise<void> {
    const sessions = this.sessions;
    sessions.attachedId = null;
    const stopped = this.chat.state.link.stopped === true;
    const why = lostCause(cause, message);
    if (why === 'restarted' && sessions.lastAttachedId !== null) {
      if ((await sessions.reattach(0, true)) || sessions.attachedId !== null) return;
    }
    if (stopped || why === 'unreachable') {
      const check = serverCheck(await sessions.refreshStatus());
      void sessions.refresh();
      // The user may have resumed the conversation while the status was asked.
      if (sessions.attachedId !== null) return;
      if (check === 'running') {
        if ((await sessions.reattach(0, true, true)) || sessions.attachedId !== null) return;
        // The session's own card offers to resume it: no second one beside it.
        sessions.reattachFailure = null;
      }
      if (stopped ? check !== 'stopped' : !serverStoppedAfterLoss(why, check)) {
        this.updateHints();
        return;
      }
      this.serverStopped = true;
      this.serverRetriedAt = null;
      this.updateHints();
      const choice = await this.ui.notify('warning', 'calu: the calu server stopped; the session ended with it.', 'Start server', 'Retry');
      if (choice === 'Start server') sessions.startServer();
      else if (choice === 'Retry') await this.lookForServer(true);
      return;
    }
    this.updateHints();
    void sessions.refresh();
    const choice = await this.ui.notify('warning', `calu: the connection to the session was lost${message ? `: ${message}` : '.'}`, 'Attach again');
    if (choice !== 'Attach again') return;
    const same = sessions.lastAttachedId !== null && this.chat.state.session.sessionId === sessions.lastAttachedId;
    if (!(await sessions.reattach(same ? this.chat.state.lastSeq : 0))) await sessions.pick();
  }

  /**
   * While "The calu server stopped" is shown: ask `ide.status` whether a server runs again; if
   * one runs, or (for Retry) a session can be attached anyway, attach as at the start and drop
   * the card.
   *
   * @param retry True for the Retry button: the attach is tried even if the status cannot
   *   tell, and a failed look is shown with its time on the card. The chat shows "Looking for
   *   the calu server…" (`ui.busy` "retry") until the look is over. A look started by the
   *   timer shows no busy state until it finds a server; the connect that follows shows its own
   *   (`connectWorkspace`).
   * @returns A promise that resolves when the look is over (never rejects).
   */
  async lookForServer(retry: boolean): Promise<void> {
    if (!this.serverStopped || this.lookingForServer) return;
    if (retry) await this.busy.run('retry', BUSY_TEXT.retry, () => this.lookOnce(true));
    else await this.lookOnce(false);
  }

  /**
   * The body of `lookForServer`, after its checks.
   *
   * @param retry As for `lookForServer`.
   * @returns A promise that resolves when the look is over (never rejects).
   */
  private async lookOnce(retry: boolean): Promise<void> {
    this.lookingForServer = true;
    try {
      const check = serverCheck(await this.sessions.refreshStatus());
      if (check === 'running' || (retry && check === 'unknown')) {
        await this.connectWorkspace(false);
        if (check === 'running' || this.sessions.attachedId !== null) {
          this.serverStopped = false;
          this.serverRetriedAt = null;
        }
      }
      if (this.serverStopped && retry) this.serverRetriedAt = new Date().toLocaleTimeString();
      this.updateHints();
    } catch (error) {
      this.ui.log(`[calu] looking for the calu server failed: ${errorText(error)}`);
    } finally {
      this.lookingForServer = false;
    }
  }
}
