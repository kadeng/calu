/**
 * One password prompt and one password store for all bridges of a window (requirement 85,
 * 45923e43:agent/records/notes/vscode-multi-root-design.md, section 3).
 *
 * A window with several root folders runs one bridge (`calu ide`) per folder. Each bridge has
 * its own password flow (`host/bridgeCore.ts`), and each asks through a `PasswordClient` of
 * the same `SharedPassword`:
 *
 *     bridge 1 ── client 1 ──┐
 *     bridge 2 ── client 2 ──┼── SharedPassword ── one prompt at a time, the last password
 *     bridge 3 ── client 3 ──┘
 *
 *     client.ask():
 *       a prompt is open                          -> wait for it, return its answer
 *       a password came after this client's last  -> return it, no prompt
 *       otherwise                                 -> open the prompt; others wait for it
 *
 * So bridges that need the password at the same time cause one prompt, and each unlocks with
 * what the user entered. A cancel (`undefined`) is the answer of every client that waited.
 * When the entered password is refused, every bridge asks again. The first one opens the next
 * prompt. The others join it, or take its answer if it already came.
 *
 * Every password is numbered (its generation). A client remembers the generation it saw last,
 * so it never gets the same password twice from `ask` without a prompt in between.
 *
 * The last password is kept in a field of this object until the window closes or a bridge
 * drops it because its `ide.unlock` refused it (`forget`), as the single bridge kept it before.
 * It is never logged and never sent anywhere by this module.
 * Pure: no `vscode` import, no DOM, no I/O.
 */

/**
 * The password flow of one bridge. Its members have the contract of `PasswordDeps` in
 * `host/bridgeCore.ts`, which a `PasswordClient` is passed as.
 */
export interface PasswordClient {
  /**
   * Get a password for this bridge: the answer of the open prompt, a password this client has
   * not seen yet, or the answer of a new prompt.
   *
   * @param problem Why this bridge's previous entry was refused; shown only if this call opens
   *   the prompt.
   * @param left How many entries this bridge's round still allows; shown only with `problem`.
   * @returns The password, or `undefined` if the user cancelled the prompt.
   * @throws (rejects) What the prompt rejects with.
   */
  ask(problem: string | undefined, left: number | undefined): Promise<string | undefined>;
  /**
   * Read the held password (the last one entered or stored).
   *
   * @returns The password, or `undefined` if none is held.
   */
  stored(): Promise<string | undefined>;
  /**
   * Hold a password a bridge's `ide.unlock` accepted. The first time a held password is
   * accepted, the `onAccepted` callback of `SharedPassword` is called. A password that was
   * accepted before is left as it is, and the callback is not called again.
   *
   * @param password The accepted password.
   * @returns Resolves at once.
   */
  store(password: string): Promise<void>;
  /**
   * Tell whether a password is held that is newer than the last one this client has seen. A
   * client has seen what it got from `ask` or `stored` and a new password it stored itself.
   * When a prompt it waited for is cancelled, the password held then counts as seen too.
   * A bridge that is locked can be unlocked with an unseen password without a prompt.
   *
   * @returns True if such a password is held.
   */
  fresh(): boolean;
  /**
   * Drop the held password.
   *   - After a `stored` that returned a password (its `ide.unlock` refused it): the held
   *     password is dropped only if it is still that one; a newer entry is kept.
   *   - Without such a read: the held password is dropped, whichever it is.
   *
   * @returns Resolves at once.
   */
  forget(): Promise<void>;
  /**
   * Say whether an accepted password is to be held. Always true: the password is shared by
   * the bridges of the window in any case.
   *
   * @returns True.
   */
  offerRemember(): Promise<boolean>;
}

/** A password with its number. */
interface Numbered {
  password: string;
  generation: number;
  /** True once a bridge's `ide.unlock` accepted it (`store`). */
  accepted: boolean;
}

/** What an open prompt resolves to: the answer and the generation after it. */
interface PromptAnswer {
  password: string | undefined;
  generation: number;
}

/** The prompt and the password store that all bridges of a window share (see the module comment). */
export class SharedPassword {
  /** The last password entered or stored; `undefined` if none is held. */
  private latest: Numbered | undefined;
  /** The highest generation given out so far (0 before the first password). */
  private generation = 0;
  /** The open prompt, if one is open. */
  private open: Promise<PromptAnswer> | undefined;
  /** How many prompts were opened (read by the tests). */
  private opened = 0;

  /**
   * @param prompt Shows the password prompt (the text comes from `problem` and `left`, as in
   *   `PasswordDeps.ask`). Resolves to the entry, or `undefined` on cancel.
   * @param onAccepted Called once for each held password, when a bridge's `ide.unlock` first
   *   accepted it (the pane group then unlocks the other locked bridges with it).
   */
  constructor(
    private readonly prompt: (problem: string | undefined, left: number | undefined) => PromiseLike<string | undefined>,
    private readonly onAccepted: () => void = () => undefined,
  ) {}

  /** True while the prompt is open. */
  get promptOpen(): boolean {
    return this.open !== undefined;
  }

  /** How many prompts were opened since this object was made. */
  get promptsOpened(): number {
    return this.opened;
  }

  /**
   * Make the password flow of one bridge. Call once per bridge (a restarted bridge may keep
   * its client).
   *
   * @returns A new client that has seen no password yet.
   */
  client(): PasswordClient {
    /**
     * The newest generation this client has seen: got from `ask` or `stored`, stored itself, or
     * current when a prompt it waited for was answered or cancelled.
     */
    let seen = 0;
    /** The generation `stored` returned last; `undefined` if it returned none. */
    let read: number | undefined;
    return {
      ask: async (problem, left) => {
        if (this.open) {
          const answer = await this.open;
          seen = Math.max(seen, answer.generation);
          return answer.password;
        }
        const latest = this.latest;
        if (latest && latest.generation > seen) {
          seen = latest.generation;
          return latest.password;
        }
        const answer = await this.ask(problem, left);
        seen = Math.max(seen, answer.generation);
        return answer.password;
      },
      stored: async () => {
        const latest = this.latest;
        read = latest?.generation;
        if (latest) seen = Math.max(seen, latest.generation);
        return latest?.password;
      },
      store: async (password) => {
        if (this.latest?.password === password) {
          if (this.latest.accepted) return;
          this.latest.accepted = true;
        } else {
          this.latest = { password, generation: ++this.generation, accepted: true };
          seen = this.generation;
        }
        this.onAccepted();
      },
      fresh: () => this.latest !== undefined && this.latest.generation > seen,
      forget: async () => {
        if (this.latest && (read === undefined || this.latest.generation === read)) this.latest = undefined;
        read = undefined;
      },
      offerRemember: async () => true,
    };
  }

  /**
   * Open the prompt and register it as the open one until it is answered. A password entered
   * becomes the held password with a new generation.
   *
   * @param problem See `PasswordClient.ask`.
   * @param left See `PasswordClient.ask`.
   * @returns The answer and the generation after it.
   * @throws (rejects) What the prompt rejects with; the prompt then counts as closed.
   */
  private ask(problem: string | undefined, left: number | undefined): Promise<PromptAnswer> {
    this.opened += 1;
    const open = Promise.resolve(this.prompt(problem, left))
      .then((password): PromptAnswer => {
        if (password !== undefined) this.latest = { password, generation: ++this.generation, accepted: false };
        return { password, generation: this.generation };
      })
      .finally(() => {
        if (this.open === open) this.open = undefined;
      });
    this.open = open;
    return open;
  }
}
