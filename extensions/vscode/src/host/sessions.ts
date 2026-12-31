/**
 * Choosing, starting, renaming and leaving sessions: the shared part of the VSCode extension
 * (`src/sessions.ts`) and the browser pane of `calu web` (`pane/`). Neither starts a session as
 * a child process; both ask the bridge:
 *
 *     pick()        the platform's session picker fed by ide.sessions
 *                     running session      ──► ide.attach {session}
 *                     stored conversation  ──► ide.start {kind: "resume" | "fork", conversation_id}
 *                     New session…         ──► newSession()
 *     resumeConversation()                   ──► ide.start {kind: "resume", conversation_id}
 *     forkBefore()  user message of the chat ──► ide.start {kind: "resume", fork_before_turn}
 *     forkConversation()                     ──► ide.start {kind: "fork"}
 *     newSession()  ide.agents: one choice ──► ide.start {kind: "new"}, nothing is asked
 *                               several    ──► pickAgent ──► ide.start {kind: "new", harness, model}
 *     ide.start waits ──► `ui.starting {title, slow}`: the chat shows progress with "Cancel"
 *                     (cancelStart() ──► ide.start.cancel) and, after `SLOW_START_MS`, that no
 *                     server may be running, with "Start calu server"
 *     ide.start error -32013 (no server answered) ──► showServerHelp()
 *     ide.sessions for pick(), every ide.attach ──► `ui.busy` "list" / "attach" while it runs
 *                     (the chat shows a spinner with "Listing the sessions…", "Attaching to …")
 *
 * Every successful attach or start is reported with `onAttached(result)`; the caller turns it
 * into the `ui.attached` view event. The list of running sessions is reported with `ui.sessions`.
 * What differs between the platforms (the picker, input boxes, messages, the server terminal,
 * the server command) is `SessionsUi`.
 *
 * No `vscode` and no Node.js import.
 */

import {
  BridgeError,
  type AgentChoice,
  type IdeAttachResult,
  type IdeSessionsResult,
  type IdeStartParams,
  type IdeStatusResult,
} from '../bridgeProtocol';
import { BUSY_TEXT, BusyTracker, attachText } from '../shared/busy';
import { reattachProblem, type ReattachProblem } from '../shared/hints';
import type { ServerHelp } from '../shared/serverCommand';
import { buildSessionPicks, derivedSessionName, validateSessionName, type SessionChoice, type SessionPick } from '../shared/sessionPick';
import { sessionTitle, type ViewEvent } from '../shared/viewState';
import { errorCode, errorText, type BridgeCore } from './bridgeCore';

/** Milliseconds a session request waits before the chat says that no server may be running. */
export const SLOW_START_MS = 3000;

/** "Show older conversations…" asks for this many times as many as the list had. */
const OLDER_FACTOR = 5;

/** Milliseconds `reattach` waits before the chat says that the session is being resumed. */
export const RESUME_NOTICE_MS = 1000;

/** An input box (or its browser equivalent). */
export interface InputOptions {
  /** Title of the box. */
  title: string;
  /** The question. */
  prompt: string;
  /** Start value. */
  value?: string;
  /** Masked input (passwords). */
  password?: boolean;
  /**
   * Check the text while it is typed.
   *
   * @param text The current text.
   * @returns A problem to show (the box cannot be accepted then), or `undefined`.
   */
  validate?: (text: string) => string | undefined;
}

/** What the session commands need from the platform. */
export interface SessionsUi {
  /** Append a line to the log. */
  log(line: string): void;
  /** Show an error message (not modal). */
  error(text: string): void;
  /** Show an information message (not modal). */
  info(text: string): void;
  /**
   * Ask for a text.
   *
   * @param options The box.
   * @returns The text, or `undefined` if cancelled.
   */
  input(options: InputOptions): Promise<string | undefined>;
  /**
   * Let the user choose among the rows of `buildSessionPicks`.
   *
   * @param picks The rows (separators included).
   * @returns The chosen row's choice and whether "fork" was chosen for a stored conversation;
   *   `undefined` if cancelled.
   */
  pickSession(picks: SessionPick[]): Promise<{ choice: SessionChoice; fork: boolean } | undefined>;
  /**
   * Let the user choose what a new session runs on.
   *
   * @param agents The choices, at least two; the first is the default.
   * @returns The chosen one; `undefined` if cancelled.
   */
  pickAgent(agents: AgentChoice[]): Promise<AgentChoice | undefined>;
  /**
   * Build the command that starts the calu server on this machine.
   *
   * @param status The last `ide.status`, or null.
   * @returns The command with its tool, detach hint and note.
   */
  serverHelp(status: IdeStatusResult | null): ServerHelp;
  /**
   * Run the server command where the user can type its passwords (VSCode: an integrated
   * terminal). A platform without a terminal shows the command instead.
   *
   * @param help The command.
   * @returns Nothing.
   */
  startServer(help: ServerHelp): void;
  /**
   * Show how to start the server, with ways to run or copy the command.
   *
   * @param reason First sentence of the message.
   * @param help The command.
   * @returns Resolves after the user's choice was handled.
   */
  showServerHelp(reason: string, help: ServerHelp): Promise<void>;
  /**
   * Show that something runs while `work` runs (VSCode: the status bar's progress entry).
   *
   * @param title What runs, e.g. "Starting a session".
   * @param work The work.
   * @returns What `work` returns.
   */
  progress<T>(title: string, work: () => Promise<T>): Promise<T>;
}

/**
 * Session commands (see the module comment). Create one per chat: one for each root folder of a
 * VSCode window, one for a browser tab.
 */
export class Sessions {
  /** Id of the attached session, or null. */
  attachedId: string | null = null;
  private last: string | null = null;
  /**
   * The address and token of the last `attachEndpoint`, while that session is the one to
   * attach to again: such a session may be found neither by a local socket nor in the
   * database, so `reattach` uses them. Kept in memory only (the token is a secret).
   */
  private endpoint: { sessionId: string; address: string; token: string } | null = null;
  /** The last answer of `ide.status`, or null if it was not asked yet or failed. */
  status: IdeStatusResult | null = null;
  /**
   * True if the last `ide.start`, or the last reattach that tried to resume a session, failed
   * because no server answered.
   */
  noServer = false;
  /**
   * The remembered session's last failed attempt to attach again (requirement 88): its id,
   * why it failed (`reattachProblem`) and the bridge's error text. Null while no attempt
   * failed, after a successful attach or start, after a locked bridge's attempt (not a failure
   * yet), and after `detach()`.
   */
  reattachFailure: { sessionId: string; problem: ReattachProblem; detail: string } | null = null;
  private refreshing: Promise<void> | undefined;

  /**
   * @param bridge The bridge (started on demand).
   * @param dispatch Applies a view event (`ui.sessions`, `ui.serverHelp`, `ui.detached`,
   *   `ui.starting`, `ui.notice`) to the chat view.
   * @param onAttached Called with the result of every successful `ide.attach` / `ide.start`.
   *   `resumed` is true if the result holds only the events after those the chat view has
   *   (`reattach`), so the transcript is continued instead of rebuilt.
   * @param onChanged Called when `status`, `noServer`, `attachedId` or `reattachFailure` may
   *   have changed (the caller recomputes the setup hints).
   * @param ui The platform's dialogs, picker and server help.
   * @param sessionName Returns the display name of a running session by its id (its name, else
   *   its directory's last segment), or `undefined` if the session is not known.
   * @param remember Stores the id of the last attached session (or null) where the next
   *   start finds it; called whenever `lastAttachedId` changes.
   * @param busy Shows the slow actions in the chat (`ui.busy` "list" and "attach"); default: a
   *   tracker of its own on `dispatch`.
   * @param open Attaches to a session that the user chose in the picker (`ChatHost.openSession`,
   *   which also speaks for a session that no longer runs); default: `attach`.
   */
  constructor(
    protected readonly bridge: BridgeCore,
    protected readonly dispatch: (event: ViewEvent) => void,
    private readonly onAttached: (result: IdeAttachResult, resumed: boolean) => void,
    private readonly onChanged: () => void,
    protected readonly ui: SessionsUi,
    private readonly sessionName: (sessionId: string) => string | undefined = () => undefined,
    private readonly remember: (sessionId: string | null) => void = () => undefined,
    private readonly busy: BusyTracker = new BusyTracker(dispatch),
    private readonly open: (sessionId: string) => Promise<unknown> = (id) => this.attach(id),
  ) {}

  /**
   * Id of the session that was attached last and was not left on purpose: the one to attach
   * to again after the bridge was restarted or the view was reloaded (requirement 88).
   * Replaced by every successful attach or start, also by the id of a session that resumed
   * it. Kept across a failed `reattach()`, a lost link and a bridge exit; cleared only by
   * `detach()`. `attachedId` is the session that is attached now. Side effect of setting it:
   * `remember` stores it.
   *
   * @returns The id, or null.
   */
  get lastAttachedId(): string | null {
    return this.last;
  }
  set lastAttachedId(id: string | null) {
    if (id === this.last) return;
    this.last = id;
    this.remember(id);
  }

  /**
   * Show the session picker and do what the user chooses (see the module comment).
   *
   * @returns A promise that resolves when the choice was handled or the pick was cancelled.
   *   Failures are shown to the user; the promise does not reject.
   */
  async pick(): Promise<void> {
    await this.pickFrom(undefined);
  }

  /**
   * Show the picker with a number of stored conversations, and again with more of them if the
   * user asks for older ones.
   *
   * @param limit How many stored conversations to ask for; `undefined` for the bridge's default.
   * @returns As `pick`.
   */
  private async pickFrom(limit: number | undefined): Promise<void> {
    let sessions: IdeSessionsResult;
    try {
      // The chat says "Listing the sessions…" until the picker opens.
      sessions = await this.busy.run('list', BUSY_TEXT.list, async () => {
        await this.bridge.ensureStarted();
        return this.bridge.request('ide.sessions', limit === undefined ? {} : { limit });
      });
    } catch (error) {
      this.dispatch({ method: 'ui.sessions', params: { error: errorText(error) } });
      this.ui.error(`calu: the sessions could not be listed: ${errorText(error)}`);
      return;
    }
    this.dispatch({ method: 'ui.sessions', params: { running: sessions.running } });
    const chosen = await this.ui.pickSession(buildSessionPicks(sessions, this.attachedId));
    if (!chosen) return;
    if (chosen.choice.kind === 'older') await this.pickFrom(sessions.stored.length * OLDER_FACTOR);
    else if (chosen.choice.kind === 'new') await this.newSession();
    else if (chosen.choice.kind === 'attach') await this.open(chosen.choice.sessionId);
    else if (chosen.fork) {
      const id = chosen.choice.conversationId;
      await this.fork(id, sessions.stored.find((c) => c.conversation_id === id)?.name ?? '');
    } else await this.resumeConversation(chosen.choice.conversationId);
  }

  /**
   * Take a stored conversation up again in a new session in the workspace. A session of this
   * server that runs in the workspace stops then (`serve.one_session_per_directory`).
   *
   * @param conversationId The coding agent's id of the conversation.
   * @returns True if the session started and is attached; failures are shown to the user.
   */
  resumeConversation(conversationId: string): Promise<boolean> {
    return this.start({ kind: 'resume', conversation_id: conversationId }, 'Resuming the conversation');
  }

  /**
   * Start a new session in the workspace. The only question asked is which coding agent and
   * model it runs on, and only if calu's settings leave a choice. The first message is typed
   * into the chat's input like every other one, and a name is given later with "Rename
   * session". This way the user learns where the chat input is. A session of this server that
   * runs in the workspace stops when the new one starts (`serve.one_session_per_directory`).
   *
   * @returns True if the session started and is attached; false if the user cancelled the
   *   choice or the start failed (the failure was shown).
   */
  async newSession(): Promise<boolean> {
    const title = 'Starting a session';
    this.dispatch({ method: 'ui.starting', params: { title, slow: false } });
    let agents: AgentChoice[] = [];
    try {
      await this.bridge.ensureStarted();
      ({ agents } = await this.bridge.request('ide.agents', {}));
    } catch (error) {
      // An older calu does not know the request. Whatever else is wrong, `ide.start` meets it
      // too and reports it; only a password the user did not give is not asked for twice.
      this.ui.log(`[calu] the coding agents could not be listed: ${errorText(error)}`);
      if (errorCode(error) === BridgeError.NEEDS_PASSWORD) {
        this.dispatch({ method: 'ui.starting', params: {} });
        this.ui.error(`calu: the session was not started: ${errorText(error)}`);
        return false;
      }
    }
    if (agents.length < 2) return this.start({ kind: 'new' }, title);
    this.dispatch({ method: 'ui.starting', params: {} });
    const agent = await this.ui.pickAgent(agents);
    if (!agent) return false;
    return this.start({ kind: 'new', harness: agent.harness, model: agent.model }, `Starting a session on ${agent.name}`);
  }

  /**
   * Start a new session that continues a conversation from before one of its turns (the chat's
   * "Rewind to before this message" and "Fork from here"). The stored conversation it was cut
   * from stays as it is, and files are not reverted. A session of this server that runs in the
   * workspace, also the one it was cut from, stops when the new one starts, unless
   * `serve.one_session_per_directory` is off.
   *
   * @param conversationId The coding agent's id of the conversation.
   * @param turn Number of the first turn the new session does not keep (at least 2).
   * @param rewind True for "Rewind" (the session is named "rewind of <name>"), false for
   *   "Fork from here" ("fork of <name>"); `<name>` is the attached session's.
   * @returns True if the session started and is attached; failures are shown to the user.
   */
  forkBefore(conversationId: string, turn: number, rewind: boolean): Promise<boolean> {
    return this.start(
      { kind: 'resume', conversation_id: conversationId, fork_before_turn: turn, ...this.derivedName(rewind ? 'rewind' : 'fork') },
      rewind ? 'Rewinding the conversation' : 'Forking the conversation',
    );
  }

  /**
   * Build the `name` parameter of a session that is cut from the attached one.
   *
   * @param how "fork" or "rewind".
   * @returns `{name: "fork of <name>"}` (see `derivedSessionName`), or `{}` if no session is
   *   attached or it is not known by name.
   */
  private derivedName(how: 'fork' | 'rewind'): { name?: string } {
    const from = this.attachedId ? this.sessionName(this.attachedId) : undefined;
    return from ? { name: derivedSessionName(how, from) } : {};
  }

  /**
   * Start a new session from a copy of a whole conversation; the original conversation stays as
   * it is. A session of this server that runs in the workspace stops then
   * (`serve.one_session_per_directory`).
   *
   * @param conversationId The coding agent's id of the conversation.
   * @returns True if the session started and is attached; failures are shown to the user.
   */
  forkConversation(conversationId: string): Promise<boolean> {
    return this.start({ kind: 'fork', conversation_id: conversationId, ...this.derivedName('fork') }, 'Forking the conversation');
  }

  /**
   * Take back the session request that waits for the server (the chat's "Cancel"). The
   * waiting `start()` then ends without a message.
   *
   * @returns A promise that resolves when the bridge answered (failures are logged only).
   */
  async cancelStart(): Promise<void> {
    try {
      await this.bridge.request('ide.start.cancel', {}, false);
    } catch (error) {
      this.ui.log(`[calu] the session request was not taken back: ${errorText(error)}`);
    }
  }

  /**
   * After the bridge started again: attach to the session that was attached before, asking
   * only for the events this view has not seen. Nothing is asked of the user and no error is
   * shown: the caller falls back to the session of the workspace. A session attached by
   * `attachEndpoint` is asked at its address with its token again.
   *
   * A session that no longer runs (its `calu serve` was stopped) is resumed by the bridge
   * through the running server (D280): the result then names another session, whose
   * transcript is loaded whole. While the bridge waits longer than `RESUME_NOTICE_MS`, the
   * chat shows "Resuming the session". Before that, and while it runs, the chat shows
   * "Attaching to the session again…" (`ui.busy` "attach").
   *
   * An `automatic` reattach is one the editor makes by itself, not a person's action. For
   * such a reattach the bridge does not resume a stopped session while another session runs
   * in its directory, if `serve.one_session_per_directory` is on there. The resume would stop that
   * other session, and two windows on one folder would stop each other's session.
   *
   * @param afterSeq Sequence number of the last event the chat view applied for that session.
   * @param automatic True if the editor reattaches by itself; false for a person's action.
   * @param afterLoss True if it does so because the attached session went away: a session that
   *   somebody ended while its server went on then stays ended.
   * @returns True if that session, or the session that resumed it, is attached. False if
   *   there was none, or if the attempt failed for any reason. Examples: the session is gone and
   *   could not be resumed (e.g. no server runs), an automatic reattach may not resume it, the
   *   bridge is locked or does not start, the database cannot be asked. `reattachFailure` then
   *   says why (null for a locked bridge).
   */
  async reattach(afterSeq: number, automatic = false, afterLoss = false): Promise<boolean> {
    const session = this.lastAttachedId;
    if (!session) return false;
    return this.busy.run('attach', BUSY_TEXT.reattach, () => this.reattachSession(session, afterSeq, automatic, afterLoss));
  }

  /**
   * The body of `reattach`, for one session.
   *
   * @param session Id of the session that was attached before.
   * @param afterSeq Sequence number of the last event the chat view applied for that session.
   * @param automatic As for `reattach`; sent as `ide.attach {automatic: true}`.
   * @param afterLoss As for `reattach`; sent as `ide.attach {after_loss: true}`.
   * @returns True if that session, or the session that resumed it, is attached. False
   *   otherwise: `lastAttachedId` stays, `reattachFailure` records why (null for a locked
   *   bridge, `reattachProblem`), `noServer` becomes true for "no-server" and false
   *   for "refused" (a server answered), and `onChanged` is called.
   */
  private async reattachSession(session: string, afterSeq: number, automatic: boolean, afterLoss: boolean): Promise<boolean> {
    const notice = setTimeout(
      () => this.dispatch({ method: 'ui.starting', params: { title: 'Resuming the session', slow: false } }),
      RESUME_NOTICE_MS,
    );
    try {
      await this.bridge.ensureStarted();
      const where = {
        ...(this.endpoint?.sessionId === session ? { address: this.endpoint.address, token: this.endpoint.token } : {}),
        ...(automatic ? { automatic: true } : {}),
        ...(afterLoss ? { after_loss: true } : {}),
      };
      let result = await this.bridge.request('ide.attach', { session, after_seq: afterSeq, ...where }, false);
      // Another session id: the bridge resumed the conversation in a new session, whose
      // events start anew. A replay with a gap cannot continue the transcript either: take
      // the whole session again.
      const same = result.session_id === session;
      const resumed = same && afterSeq > 0 && result.complete === true;
      if (same && afterSeq > 0 && !resumed) result = await this.bridge.request('ide.attach', { session, after_seq: 0, ...where }, false);
      clearTimeout(notice);
      this.attached(result, resumed);
      return true;
    } catch (error) {
      clearTimeout(notice);
      this.dispatch({ method: 'ui.starting', params: {} });
      this.ui.log(`[calu] the session ${session.slice(0, 8)} was not attached again: ${errorText(error)}`);
      // The remembered id stays (requirement 88); only the user's "Detach" clears it.
      const problem = reattachProblem(errorCode(error));
      this.reattachFailure = problem ? { sessionId: session, problem, detail: errorText(error) } : null;
      if (problem === 'no-server') this.noServer = true;
      else if (problem === 'refused') this.noServer = false;
      this.onChanged();
      return false;
    }
  }

  /**
   * Attach to a running session.
   *
   * With `null`, not `quiet`, and several sessions in the workspace, it opens the session
   * picker (`pick`) and waits for the person's choice.
   *
   * @param session Id or id prefix of the session; null = the session of the workspace.
   * @param quiet True for the attempt at start-up: no password prompt, no picker, and no error
   *   message when no session matches, several match or the database cannot be asked.
   * @returns True if the attach succeeded. False if it failed; a session attached before may
   *   then still be attached. If several sessions matched `null`: true if any session is attached
   *   afterwards (after the picker, unless `quiet`). While `ide.attach` runs, the chat shows
   *   "Attaching to <name>…", or for `null` that the database is asked for this folder's
   *   session (`ui.busy` "attach").
   */
  async attach(session: string | null, quiet = false): Promise<boolean> {
    try {
      const text = session === null ? BUSY_TEXT.findSession : attachText(this.sessionName(session));
      const result = await this.busy.run('attach', text, async () => {
        await this.bridge.ensureStarted();
        return this.bridge.request('ide.attach', { session, after_seq: 0 }, !quiet);
      });
      this.attached(result);
      return true;
    } catch (error) {
      const code = errorCode(error);
      if (code === BridgeError.AMBIGUOUS_SESSION && session === null) {
        // Several sessions run in the workspace: let the user choose.
        if (!quiet) await this.pick();
        return this.attachedId !== null;
      }
      const expected: (number | undefined)[] = [
        BridgeError.NO_SESSION,
        BridgeError.AMBIGUOUS_SESSION,
        BridgeError.NO_DATABASE,
        BridgeError.NEEDS_PASSWORD,
      ];
      if (!(quiet && expected.includes(code))) this.ui.error(`calu: not attached: ${errorText(error)}`);
      this.ui.log(`[calu] attach failed: ${errorText(error)}`);
      return false;
    }
  }

  /**
   * Attach to a session at an explicit address with a client token (`ide.attach {address,
   * token}`): no local socket and no database is asked. For a session reached through a
   * forwarded port, and for the integration tests, which serve a scripted session without a
   * database.
   *
   * @param address The session's WebSocket address, e.g. "ws://127.0.0.1:40123".
   * @param token A client token the session accepts.
   * @returns A promise that resolves when the session is attached.
   * @throws (rejects) The bridge's error if the address cannot be reached (-32011) or the
   *   session refuses the token (its own code); nothing is shown to the user.
   */
  async attachEndpoint(address: string, token: string): Promise<void> {
    const result = await this.busy.run('attach', attachText(undefined), async () => {
      await this.bridge.ensureStarted();
      return this.bridge.request('ide.attach', { session: null, after_seq: 0, address, token }, false);
    });
    this.attached(result);
    this.endpoint = { sessionId: result.session_id, address, token };
  }

  /**
   * Detach from the attached session; the session keeps running.
   *
   * @returns A promise that resolves when the bridge detached (failures are logged only).
   */
  async detach(): Promise<void> {
    try {
      await this.bridge.request('ide.detach', {});
    } catch (error) {
      this.ui.log(`[calu] detach: ${errorText(error)}`);
    }
    this.lastAttachedId = null;
    this.reattachFailure = null;
    this.endpoint = null;
    this.markDetached();
    void this.refresh();
  }

  /**
   * Record that no session is attached any more and tell the chat view (`ui.detached`). `detach`
   * uses it; after a lost link or a bridge exit, `ChatHost` sets `attachedId` itself.
   *
   * @returns Nothing.
   */
  markDetached(): void {
    this.attachedId = null;
    this.dispatch({ method: 'ui.detached', params: {} });
    this.onChanged();
  }

  /**
   * Ask for a new name of a session and store it (`ide.session.rename`).
   *
   * @param sessionId The session; default: the attached one.
   * @param currentName The name shown as the input's start value.
   * @returns A promise that resolves when the name was stored or the user cancelled. Failures
   *   are shown to the user.
   */
  async rename(sessionId: string | null = this.attachedId, currentName = ''): Promise<void> {
    if (!sessionId) {
      this.ui.info('calu: attach to a session first.');
      return;
    }
    const name = await this.ui.input({
      title: 'calu: rename session',
      prompt: 'Name of the session (at most 80 characters; empty removes the name)',
      value: currentName,
      validate: validateSessionName,
    });
    if (name === undefined) return;
    try {
      await this.bridge.request('ide.session.rename', { session_id: sessionId, name: name.trim() });
    } catch (error) {
      this.ui.error(`calu: the session was not renamed: ${errorText(error)}`);
    }
    await this.refresh();
  }

  /**
   * Load the running sessions and report them with `ui.sessions`. Concurrent calls share one
   * request. Does nothing while the bridge does not run (it is not started for this).
   *
   * @param interactive True if the user asked for the list: a needed password is then asked
   *   for. False (timer, after an attach): the need is reported as the list's `error`.
   * @returns A promise that resolves when the list was reported (never rejects).
   */
  refresh(interactive = false): Promise<void> {
    if (this.bridge.status !== 'running') return Promise.resolve();
    this.refreshing ??= this.bridge
      .request('ide.sessions', {}, interactive)
      .then(
        (sessions) => this.dispatch({ method: 'ui.sessions', params: { running: sessions.running } }),
        (error: unknown) => this.dispatch({ method: 'ui.sessions', params: { error: errorText(error) } }),
      )
      .finally(() => {
        this.refreshing = undefined;
      });
    return this.refreshing;
  }

  /**
   * Run the environment check (`ide.status`) and remember its answer. No password prompt is
   * shown (the check never needs one).
   *
   * @returns The answer, or null if the request failed (logged).
   */
  async refreshStatus(): Promise<IdeStatusResult | null> {
    try {
      await this.bridge.ensureStarted();
      this.status = await this.bridge.request('ide.status', {}, false);
    } catch (error) {
      this.ui.log(`[calu] status: ${errorText(error)}`);
      this.status = null;
    }
    this.onChanged();
    return this.status;
  }

  /**
   * Build the server command (`SessionsUi.serverHelp` with the last `ide.status`).
   *
   * @returns The command with its tool, detach hint and note.
   */
  serverHelp(): ServerHelp {
    return this.ui.serverHelp(this.status);
  }

  /**
   * Run the server command (`SessionsUi.startServer`) and put its help into the chat view.
   *
   * @returns The help whose command was run.
   */
  startServer(): ServerHelp {
    const help = this.serverHelp();
    this.ui.startServer(help);
    this.dispatch({ method: 'ui.serverHelp', params: { ...help } });
    this.ui.log(`[calu] server command: ${help.command}`);
    return help;
  }

  /**
   * Show how to start the server and put the same help into the chat view's state.
   *
   * @param reason First sentence of the message, e.g. the bridge's error text.
   * @returns A promise that resolves after the user's choice was handled.
   */
  async showServerHelp(reason: string): Promise<void> {
    const help = this.serverHelp();
    this.dispatch({ method: 'ui.serverHelp', params: { ...help } });
    await this.ui.showServerHelp(reason, help);
  }

  /**
   * Ask where to cut a stored conversation of the workspace, then start a fork of it, named
   * "fork of <name>", or "fork of <folder>" after the workspace folder if it has no name.
   *
   * @param conversationId The conversation to fork.
   * @param conversationName Its name (`StoredConversation.name`), "" for none.
   * @returns A promise that resolves when the fork started, failed or was cancelled.
   */
  private async fork(conversationId: string, conversationName: string): Promise<void> {
    const turn = await this.ui.input({
      title: 'calu: fork conversation',
      prompt: 'Fork before which turn? (a turn number; leave empty to keep the whole conversation)',
      validate: (value) => (value.trim() === '' || /^[1-9]\d*$/.test(value.trim()) ? undefined : 'Enter a turn number, or nothing.'),
    });
    if (turn === undefined) return;
    const directory = this.bridge.initializeResult?.workspace ?? '';
    const name = derivedSessionName('fork', sessionTitle({ id: conversationId, name: conversationName, directory }));
    // calu takes the turn with the kind "resume" only (`ide.start`).
    const cut = turn.trim() ? { kind: 'resume' as const, fork_before_turn: Number(turn.trim()) } : { kind: 'fork' as const };
    await this.start({ ...cut, conversation_id: conversationId, name }, 'Forking the conversation');
  }

  /**
   * Ask the server for a session (`ide.start`) and attach to it. While the request waits, the
   * chat view shows it (`ui.starting`: at once, and after `SLOW_START_MS` with the hint that no
   * server may be running) and the platform shows progress. On error -32013 (no server
   * answered) the server help is shown, on any other the error; `noServer` says which it was. A
   * request the user took back (`cancelStart`) ends without an error message (a log line only)
   * and leaves `noServer` as it was.
   *
   * @param params The params of `ide.start`.
   * @param title What is being done, e.g. "Starting a session" (shown while waiting).
   * @returns True if the session started and is attached.
   */
  private async start(params: IdeStartParams, title: string): Promise<boolean> {
    this.dispatch({ method: 'ui.starting', params: { title, slow: false } });
    const slow = setTimeout(() => this.dispatch({ method: 'ui.starting', params: { title, slow: true } }), SLOW_START_MS);
    try {
      await this.bridge.ensureStarted();
      const result = await this.ui.progress(title, () => this.bridge.request('ide.start', params));
      this.noServer = false;
      clearTimeout(slow);
      this.attached(result);
      return true;
    } catch (error) {
      clearTimeout(slow);
      this.dispatch({ method: 'ui.starting', params: {} });
      if (errorCode(error) === BridgeError.START_CANCELLED) {
        this.ui.log('[calu] the request for a session was cancelled.');
        return false;
      }
      this.ui.log(`[calu] start failed: ${errorText(error)}`);
      this.noServer = errorCode(error) === BridgeError.NO_SERVER;
      this.onChanged();
      if (this.noServer) {
        await this.showServerHelp(`${errorText(error)}`);
      } else {
        this.ui.error(`calu: the session was not started: ${errorText(error)}`);
      }
      return false;
    }
  }

  /**
   * Record a successful attach and report it. Then it asks for the list of running sessions
   * (`refresh`, which reports it with `ui.sessions`).
   *
   * @param result The result of `ide.attach` / `ide.start`.
   * @param resumed True if the result holds only the events after those the chat view has
   *   (`reattach`), so the transcript is continued instead of rebuilt.
   * @returns Nothing.
   */
  private attached(result: IdeAttachResult, resumed = false): void {
    this.attachedId = result.session_id;
    this.lastAttachedId = result.session_id;
    this.reattachFailure = null;
    this.noServer = false;
    this.onAttached(result, resumed);
    this.onChanged();
    void this.refresh();
  }
}
