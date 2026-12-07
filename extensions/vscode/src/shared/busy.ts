/**
 * The busy indicator of the chat (no DOM, no `vscode`): the words the chat shows while a slow
 * action runs, and which clicks wait until it is over.
 *
 *     click ──► host dispatches `ui.busy {id, text}` at once ──► ViewState.busy
 *           ──► request(s) to the bridge (seconds for a long session)
 *           ──► host dispatches `ui.busy {id}` (success or failure; a failure is a notice)
 *
 *     ViewState.busy, ViewState.starting
 *       ──► busyText()          the newest action's text, for the spinner line
 *       ──► sessionChangeBusy() the text of an action that changes the attached session; while
 *                               there is one, the session controls are disabled and the host
 *                               ignores a second click on them (`changesSession`)
 *
 * A blocking action that has not ended after `BUSY_LIMIT_MS` stops blocking: `BusyTracker`
 * clears its entry and shows a notice; the request itself is not cancelled.
 *
 * Reading the recorded conversation ("history") is shown, but it blocks nothing. It is not a
 * click of the user. Its answer is dropped if another session is attached meanwhile.
 */

import type { WebviewMessage } from './messages';
import type { BusyId, ViewEvent, ViewState } from './viewState';

/** The texts of the slow actions (see `BUSY_IDS` in `viewState.ts`). */
export const BUSY_TEXT = {
  /** `ide.status`: the bridge checks the machine (it starts a few programs). */
  checking: 'Checking the setup…',
  /** The password prompt is open (or about to open) for the connection at start. */
  waitingPassword: 'Waiting for the calu user password…',
  /** `ide.unlock` with an entered password: the bridge logs in to the database. */
  password: 'Checking the password and connecting to the database…',
  /** `ide.attach` without a session: the bridge asks the database for this folder's session. */
  findSession: "Connecting to the database and looking for this folder's session…",
  /** `ide.attach` of the session that was attached before. */
  reattach: 'Attaching to the session again…',
  /** `ide.sessions` for the picker or after an attach. */
  list: 'Listing the sessions…',
  /** `ide.status` after "Retry" on "The calu server stopped". */
  retry: 'Looking for the calu server…',
  /** `session.history` before "Rewind" or "Fork from here". */
  fork: 'Finding the message in the conversation…',
  /** `session.history` after an attach. */
  history: 'Restoring the conversation…',
} as const;

/**
 * Build the text for attaching to one session.
 *
 * @param name The session's display name; `undefined` if it is not known.
 * @returns "Attaching to <name>…", or "Attaching to the session…" without a name.
 */
export function attachText(name: string | undefined): string {
  return name ? `Attaching to ${name}…` : 'Attaching to the session…';
}

/**
 * Return the text of the newest slow action.
 *
 * @param state The view state.
 * @returns The text of the last entry of `state.busy`, or `null` while none runs.
 */
export function busyText(state: Pick<ViewState, 'busy'>): string | null {
  return state.busy.length > 0 ? state.busy[state.busy.length - 1].text : null;
}

/** Busy ids that do not block the session controls (see the module comment). */
const NOT_BLOCKING: readonly BusyId[] = ['history'];

/**
 * Return what keeps the session controls disabled: a session request that waits for the server
 * (`state.starting`), else the newest slow action other than reading the history.
 *
 * @param state The view state.
 * @returns The text to show for it (e.g. "Starting a session…"), or `null` if the controls can
 *   be used.
 */
export function sessionChangeBusy(state: Pick<ViewState, 'busy' | 'starting'>): string | null {
  if (state.starting) return `${state.starting.title}…`;
  const blocking = state.busy.filter((b) => !NOT_BLOCKING.includes(b.id));
  return blocking.length > 0 ? blocking[blocking.length - 1].text : null;
}

/** The messages of the chat whose action changes the attached session or connects anew. */
const SESSION_CHANGING: ReadonlySet<WebviewMessage['type']> = new Set<WebviewMessage['type']>([
  'attach',
  'newSession',
  'switchSession',
  'retryServer',
  'reattach',
  'unlock',
  'rewindBefore',
  'forkBefore',
  'forkConversation',
  'startConversation',
]);

/**
 * Tell whether a message of the chat starts an action that changes the attached session (and
 * so must wait while `sessionChangeBusy` names one).
 *
 * @param type The message's `type`.
 * @returns True for attach, new session, switch, Retry, "Restart it" (`reattach`), Unlock,
 *   rewind, the forks and `/start` (`startConversation`).
 */
export function changesSession(type: WebviewMessage['type']): boolean {
  return SESSION_CHANGING.has(type);
}

/**
 * How long a blocking action may keep the session controls disabled (ms). After that its entry
 * leaves the busy state and the chat says so (`BusyTracker`); the action itself goes on.
 */
export const BUSY_LIMIT_MS = 60_000;

/**
 * Build the notice for an action that did not answer within the limit.
 *
 * @param text The action's text at that moment (e.g. "Attaching to refactor…").
 * @param limitMs The limit in ms.
 * @returns The notice's text.
 */
export function busyTimeoutText(text: string, limitMs: number): string {
  const seconds = Math.round(limitMs / 1000);
  return (
    `No answer after ${seconds} seconds: "${text}". The session controls can be used again. ` +
    'The request was not cancelled; if its answer still comes, it is handled then.'
  );
}

/** The timer functions of `BusyTracker`; tests pass their own. */
export interface BusyTimers {
  /**
   * Call `fn` once after `ms`.
   *
   * @param fn The callback.
   * @param ms The delay in ms.
   * @returns A handle for `clear`.
   */
  set(fn: () => void, ms: number): unknown;
  /**
   * Cancel a timer of `set`; a timer that already fired or was cancelled is ignored.
   *
   * @param handle The handle `set` returned.
   * @returns Nothing.
   */
  clear(handle: unknown): void;
}

/** The global `setTimeout` and `clearTimeout`, looked up at each call (so fake timers apply). */
const GLOBAL_TIMERS: BusyTimers = {
  set: (fn, ms) => setTimeout(fn, ms),
  clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

/** A running action as `BusyTracker.hold` returns it. */
export interface BusyHandle {
  /**
   * Change the text of this action (a new step of it). Does nothing once the action ended or
   * was released by the time limit, so a late step never changes a newer entry of the same id.
   *
   * @param text The new text.
   * @returns Nothing.
   */
  say(text: string): void;
  /**
   * End this run of the action. The entry is cleared when its last run ended, unless the time
   * limit released it before. Calling it again does nothing.
   *
   * @returns Nothing.
   */
  end(): void;
}

/** One entry of `ui.busy` and the runs that share it. */
interface Entry {
  /** The current text. */
  text: string;
  /** Number of runs of this entry that have not ended. */
  runs: number;
  /** The time limit's timer; undefined for an action that blocks nothing. */
  timer: unknown;
}

/**
 * The host's side of `ui.busy`: it shows an action while its work runs and clears it when the
 * work ends, also when it fails. Runs of the same id may nest (e.g. a connect that a Retry
 * started inside another connect): the entry stays until the outermost run ended.
 *
 * A blocking action (every id but `history`) that still runs after `limitMs` is released: its
 * entry is cleared, so the session controls work again, and the chat gets one warning notice
 * (`busyTimeoutText`). The work is not cancelled. When it ends later, nothing is dispatched for
 * it. A run of the same id started after the release has an entry of its own, and the old run
 * does not touch it.
 */
export class BusyTracker {
  /** The shown entry of each id. A released entry is no longer in it. */
  private readonly entries = new Map<BusyId, Entry>();

  /**
   * @param dispatch Applies a view event (`ui.busy`, and `ui.notice` at a release) to the chat.
   * @param timers The timer functions; the global ones by default.
   * @param limitMs How long a blocking action may run before it is released.
   */
  constructor(
    private readonly dispatch: (event: ViewEvent) => void,
    private readonly timers: BusyTimers = GLOBAL_TIMERS,
    private readonly limitMs: number = BUSY_LIMIT_MS,
  ) {}

  /**
   * Show `text` for `id` at once, run `work`, then end this run (see `hold` and `end`).
   *
   * @param id The action.
   * @param text What the chat shows meanwhile.
   * @param work The work. It gets the run's `say`, to show a new step of the action.
   * @returns What `work` returns.
   * @throws (rejects) What `work` rejects with; the run is ended first.
   */
  async run<T>(id: BusyId, text: string, work: (say: (text: string) => void) => Promise<T>): Promise<T> {
    const handle = this.hold(id, text);
    try {
      return await work((next) => handle.say(next));
    } finally {
      handle.end();
    }
  }

  /**
   * Show `text` for `id` at once and keep it until the returned handle's `end`. If an entry of
   * `id` is shown, this run joins it (its text changes to `text`, its time limit stays);
   * otherwise a new entry starts, with a timer of `limitMs` unless `id` blocks nothing.
   *
   * @param id The action.
   * @param text What the chat shows meanwhile.
   * @returns The handle of this run.
   */
  hold(id: BusyId, text: string): BusyHandle {
    let entry = this.entries.get(id);
    if (entry) {
      entry.runs += 1;
      entry.text = text;
    } else {
      const created: Entry = { text, runs: 1, timer: undefined };
      if (!NOT_BLOCKING.includes(id)) created.timer = this.timers.set(() => this.release(id, created), this.limitMs);
      this.entries.set(id, created);
      entry = created;
    }
    this.dispatch({ method: 'ui.busy', params: { id, text } });
    const own = entry;
    let ended = false;
    return {
      say: (next) => {
        if (ended || this.entries.get(id) !== own) return;
        own.text = next;
        this.dispatch({ method: 'ui.busy', params: { id, text: next } });
      },
      end: () => {
        if (ended) return;
        ended = true;
        own.runs -= 1;
        if (own.runs > 0) return;
        if (own.timer !== undefined) this.timers.clear(own.timer);
        if (this.entries.get(id) !== own) return;
        this.entries.delete(id);
        this.dispatch({ method: 'ui.busy', params: { id } });
      },
    };
  }

  /**
   * Stop every time limit's timer, so that none fires after the chat is gone. The entries stay.
   *
   * @returns Nothing.
   */
  dispose(): void {
    for (const entry of this.entries.values()) {
      if (entry.timer !== undefined) this.timers.clear(entry.timer);
      entry.timer = undefined;
    }
  }

  /**
   * The time limit of `entry` passed: clear it and tell the chat. Does nothing if `entry` is no
   * longer the shown entry of `id`.
   *
   * @param id The action.
   * @param entry The entry whose timer fired.
   * @returns Nothing.
   */
  private release(id: BusyId, entry: Entry): void {
    entry.timer = undefined;
    if (this.entries.get(id) !== entry) return;
    this.entries.delete(id);
    this.dispatch({ method: 'ui.busy', params: { id } });
    this.dispatch({ method: 'ui.notice', params: { level: 'warning', text: busyTimeoutText(entry.text, this.limitMs) } });
  }
}
