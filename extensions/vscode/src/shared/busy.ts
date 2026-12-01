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
  'unlock',
  'rewindBefore',
  'forkBefore',
  'forkConversation',
]);

/**
 * Tell whether a message of the chat starts an action that changes the attached session (and
 * so must wait while `sessionChangeBusy` names one).
 *
 * @param type The message's `type`.
 * @returns True for attach, new session, switch, Retry, Unlock, rewind and the forks.
 */
export function changesSession(type: WebviewMessage['type']): boolean {
  return SESSION_CHANGING.has(type);
}

/**
 * The host's side of `ui.busy`: it shows an action while its work runs and clears it when the
 * work ends, also when it fails. Runs of the same id may nest (e.g. a connect that a Retry
 * started inside another connect): the entry stays until the outermost run ended.
 */
export class BusyTracker {
  private readonly depth = new Map<BusyId, number>();

  /**
   * @param dispatch Applies a view event (`ui.busy`) to the chat view.
   */
  constructor(private readonly dispatch: (event: ViewEvent) => void) {}

  /**
   * Show `text` for `id` at once, run `work`, then clear `id` unless an outer run of the same
   * id still runs.
   *
   * @param id The action.
   * @param text What the chat shows meanwhile.
   * @param work The work.
   * @returns What `work` returns.
   * @throws (rejects) What `work` rejects with; the entry is cleared first.
   */
  async run<T>(id: BusyId, text: string, work: () => Promise<T>): Promise<T> {
    this.depth.set(id, (this.depth.get(id) ?? 0) + 1);
    this.dispatch({ method: 'ui.busy', params: { id, text } });
    try {
      return await work();
    } finally {
      const left = (this.depth.get(id) ?? 1) - 1;
      if (left > 0) this.depth.set(id, left);
      else {
        this.depth.delete(id);
        this.dispatch({ method: 'ui.busy', params: { id } });
      }
    }
  }

  /**
   * Change the text of a running action (a new step of it). Does nothing if `id` does not run.
   *
   * @param id The action.
   * @param text The new text.
   * @returns Nothing.
   */
  say(id: BusyId, text: string): void {
    if (this.depth.has(id)) this.dispatch({ method: 'ui.busy', params: { id, text } });
  }
}
