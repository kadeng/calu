/**
 * Setup hints of the chat view (no `vscode` import): what is missing for the chat to work and
 * which button fixes it. The host computes them and sends them with `ui.hints`.
 *
 *     calu not found            -> "calu-missing"   button: Install calu
 *     claude not found          -> "claude-missing" button: How to install (opens the docs)
 *     password not given yet    -> "locked"         button: Unlock (asks the calu user password)
 *     database not reachable    -> "database"       button: Open settings (Setup card); left out
 *                                                   while "locked" is shown
 *     no session attached and
 *       the server stopped       -> "server-stopped" button: Start server (setupCards adds Retry,
 *                                                   chatModel.ts)
 *     no session attached and the server not stopped
 *       ide.start or the reattach failed with
 *         -32013 (no server answered) -> "no-server" button: Start calu server; one of the next
 *                                                   two follows it
 *       the remembered session could not be attached again
 *                                 -> "reattach-failed" button: Restart it (setupCards adds
 *                                                   New session and the session list)
 *       else                      -> "no-session"    button: New session
 *
 * Remembered sessions (requirement 88, 45923e43:agent/records/notes/vscode-multi-root-design.md,
 * "Remembered sessions"): a tab keeps the id of its last attached session until the user
 * detaches. When that session cannot be attached again, the chat asks with the
 * "reattach-failed" card instead of the plain "no-session" card.
 */

import { BridgeError, type IdeStatusResult } from '../bridgeProtocol';
import { CLAUDE_DOCS_URL } from './bootstrap';
import { serverStoppedMessage } from './serverLoss';
import type { SetupHint } from './viewState';

/**
 * Why the remembered session could not be attached again:
 *
 *     "gone"       it no longer runs and the bridge resumed nothing (error -32011)
 *     "no-server"  it no longer runs and no calu server answered the resume (-32013)
 *     "refused"    the calu server did not resume it (-32014)
 *     "database"   calu's database could not be asked (-32017)
 *     "cancelled"  the user cancelled the resume (-32018)
 *     "other"      any other error
 */
export type ReattachProblem = 'gone' | 'no-server' | 'refused' | 'database' | 'cancelled' | 'other';

/**
 * Classify the error of a failed reattach (requirement 88).
 *
 * @param code The bridge's error code, or `undefined` for an error without one.
 * @returns The problem; `null` for -32010 (a password is needed): a locked bridge has not
 *   failed yet, it tries again after the unlock.
 */
export function reattachProblem(code: number | undefined): ReattachProblem | null {
  switch (code) {
    case BridgeError.NEEDS_PASSWORD:
      return null;
    case BridgeError.NO_SESSION:
      return 'gone';
    case BridgeError.NO_SERVER:
      return 'no-server';
    case BridgeError.SERVER_REFUSED:
      return 'refused';
    case BridgeError.NO_DATABASE:
      return 'database';
    case BridgeError.START_CANCELLED:
      return 'cancelled';
    default:
      return 'other';
  }
}

/** A remembered session that could not be attached again, as `buildHints` names it. */
export interface ReattachFailed {
  /** The session's name if the session list knows it, else the first 8 characters of its id. */
  session: string;
  /** Why it failed. */
  problem: ReattachProblem;
  /** The bridge's error text. */
  detail: string;
}

/**
 * Write the message of the "reattach-failed" card: the session and the reason in one
 * sentence; for "no-server" a second sentence says that "Restart it" needs a running server.
 *
 * @param failed The failure.
 * @returns The message, e.g. "The session refactor could not be attached again: it no longer
 *   runs, and no calu server answered to resume it. Start the calu server, then choose
 *   Restart it."
 */
export function reattachMessage(failed: ReattachFailed): string {
  const detail = failed.detail.trim().replace(/\.+$/, '');
  const reasons: Record<ReattachProblem, string> = {
    gone: 'it no longer runs, and calu could not resume its conversation',
    'no-server': 'it no longer runs, and no calu server answered to resume it',
    refused: `the calu server did not resume it${detail ? ` (${detail})` : ''}`,
    database: `calu's database could not be asked${detail ? ` (${detail})` : ''}`,
    cancelled: 'resuming it was cancelled',
    other: detail || 'the reason is unknown',
  };
  const lead = `The session ${failed.session} could not be attached again: ${reasons[failed.problem]}.`;
  return failed.problem === 'no-server' ? `${lead} Start the calu server, then choose Restart it.` : lead;
}

/** Inputs of `buildHints`. */
export interface HintInput {
  /** True if no calu command was found on the machine. */
  caluMissing: boolean;
  /** The last `ide.status`, or null if it was not asked yet or failed. */
  status: IdeStatusResult | null;
  /** True if a session is attached. */
  attached: boolean;
  /**
   * True if an `ide.start` or an attempt to attach the remembered session again failed because
   * no server answered (error -32013), and no session was attached since.
   */
  noServer: boolean;
  /** True if calu's user login needs its password and it was not given yet (default false). */
  locked?: boolean;
  /**
   * True while the link was lost because the calu server stopped (`serverStoppedAfterLoss`)
   * and no server was found since (default false).
   */
  serverStopped?: boolean;
  /** Local time of the last Retry that found no server ("14:02:11"); null or missing before it. */
  serverRetriedAt?: string | null;
  /**
   * The remembered session that the last attempt could not attach again; null or missing if
   * there is none (requirement 88).
   */
  reattachFailed?: ReattachFailed | null;
}

/**
 * Compute the setup hints, most important first.
 *
 * @param input What is known about the machine and the session.
 * @returns The hints. With calu missing, only that hint. While a session is attached, the
 *   "server-stopped", "no-server", "reattach-failed" and "no-session" hints are left out; with
 *   "server-stopped" the other three are left out as well. With `reattachFailed`, the
 *   "reattach-failed" hint (message `reattachMessage`, action "reattach", label "Restart it")
 *   takes the place of "no-session"; "no-server" comes before either of the two, not instead of
 *   it. The "database" hint is left out while `locked` is true.
 */
export function buildHints(input: HintInput): SetupHint[] {
  if (input.caluMissing) {
    return [
      {
        id: 'calu-missing',
        level: 'error',
        message:
          'calu is not installed on this machine. The extension can install it as root in a terminal, ' +
          'which asks for your sudo password.',
        action: 'install',
        actionLabel: 'Install calu',
      },
    ];
  }
  const hints: SetupHint[] = [];
  const findings = input.status?.findings ?? [];
  const claude = findings.find((f) => f.name === 'claude');
  if (claude && !claude.ok && claude.level === 'missing') {
    hints.push({
      id: 'claude-missing',
      level: 'error',
      message:
        `Claude Code (\`claude\`) was not found on this machine${claude.message ? ` (${claude.message})` : ''}. The extension does not ` +
        'install Claude Code: follow the instructions, then run `claude` once in a terminal in the project folder.',
      action: 'openLink',
      actionLabel: 'How to install Claude Code',
      href: CLAUDE_DOCS_URL,
      short: 'Claude Code not found',
      actionShort: 'Guide',
    });
  }
  if (input.locked) {
    hints.push({
      id: 'locked',
      level: 'warning',
      message:
        'calu needs the calu user password once to list and attach to sessions. It is kept in memory until this window closes.',
      action: 'unlock',
      actionLabel: 'Unlock',
    });
  }
  if (input.status && !input.status.database.reachable && !input.locked) {
    hints.push({
      id: 'database',
      level: 'error',
      message: `calu's database is not reachable: ${input.status.database.problem || 'unknown problem'}.`,
      action: 'openSettings',
      actionLabel: 'Open settings',
    });
  }
  if (!input.attached && input.serverStopped) {
    hints.push({
      id: 'server-stopped',
      level: 'warning',
      message: serverStoppedMessage(input.serverRetriedAt ?? null),
      action: 'startServer',
      actionLabel: 'Start server',
    });
  } else if (!input.attached) {
    if (input.noServer) {
      hints.push({
        id: 'no-server',
        level: 'warning',
        message:
          'No calu server answered. Start `calu serve` in a terminal; it runs the sessions and keeps running ' +
          'after VSCode closes.',
        action: 'startServer',
        actionLabel: 'Start calu server',
      });
    }
    if (input.reattachFailed) {
      hints.push({
        id: 'reattach-failed',
        level: 'warning',
        message: reattachMessage(input.reattachFailed),
        action: 'reattach',
        actionLabel: 'Restart it',
      });
      return hints;
    }
    hints.push({
      id: 'no-session',
      level: 'info',
      message: 'No session is attached. Start a new session, or attach to a running one.',
      action: 'newSession',
      actionLabel: 'New session',
    });
  }
  return hints;
}

/**
 * Tell from the findings of `ide.status` whether a program is installed.
 *
 * @param status The last `ide.status`, or null.
 * @param name The finding's name, e.g. "tmux".
 * @returns True if a finding with that name exists and is ok; false otherwise (also when the
 *   status is unknown).
 */
export function findingOk(status: IdeStatusResult | null, name: string): boolean {
  return status?.findings?.some((f) => f.name === name && f.ok === true) === true;
}
