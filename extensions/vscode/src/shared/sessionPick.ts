/**
 * Model of the session QuickPick (no `vscode` import): which entries it shows, in which order,
 * and what choosing one does.
 *
 *     ide.sessions ──buildSessionPicks──►  New session…
 *                                          ── Running in this workspace ──   -> ide.attach
 *                                          ── Other running sessions ──      -> ide.attach
 *                                          ── Stored conversations ──        -> ide.start resume | fork
 *                                          Show older conversations…         -> the list again, longer
 */

import type { IdeSessionsResult, RunningSession, StoredConversation } from '../bridgeProtocol';
import { sessionTitle, type SessionEntry } from './viewState';

/** What choosing an entry does. */
export type SessionChoice =
  | { kind: 'new' }
  | { kind: 'attach'; sessionId: string }
  /** Resume the stored conversation, or (via the entry's button) fork it. */
  | { kind: 'stored'; conversationId: string }
  /** Show the list again with older stored conversations. */
  | { kind: 'older' };

/** One row of the QuickPick: an entry or a separator line. */
export type SessionPick =
  | { separator: true; label: string }
  | {
      separator: false;
      label: string;
      /** Shown after the label, dimmed. */
      description: string;
      /** Second line. */
      detail: string;
      choice: SessionChoice;
      /** True for the session that is attached now. */
      current: boolean;
    };

/**
 * Format an age for a list.
 *
 * @param seconds Seconds (negative values count as 0).
 * @returns "just now" below a minute, else e.g. "5 min ago", "3 h ago", "2 d ago".
 */
export function formatAge(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

/**
 * Shorten a text to one line.
 *
 * @param text Any text.
 * @param limit Maximum length.
 * @returns The text with white space runs as single spaces, cut to `limit` characters with "…".
 */
export function oneLine(text: string, limit = 100): string {
  const flat = text.replace(/\s+/g, ' ').trim();
  return flat.length <= limit ? flat : `${flat.slice(0, limit - 1)}…`;
}

/**
 * Build the row of a running session.
 *
 * @param s The session.
 * @param attachedId Id of the attached session, or null.
 * @returns The row: label = name or directory name; description = coding agent, state, open
 *   escalations, "stale" and "attached" marks; detail = directory and short id.
 */
function runningPick(s: RunningSession, attachedId: string | null): SessionPick {
  const marks = [
    s.agent ?? '',
    s.state,
    s.open_escalations > 0 ? `${s.open_escalations} waiting for a decision` : '',
    s.stale ? 'stale (its process seems gone)' : '',
    s.id === attachedId ? 'attached' : '',
  ].filter(Boolean);
  return {
    separator: false,
    label: sessionTitle({ id: s.id, name: s.name ?? '', directory: s.directory }),
    description: marks.join(' · '),
    detail: `${s.directory} · ${s.id.slice(0, 8)}`,
    choice: { kind: 'attach', sessionId: s.id },
    current: s.id === attachedId,
  };
}

/** What the chat says to a choice of a session whose process is gone. */
export type GoneSession =
  /** Nothing can be done with it: a notice says why. */
  | { kind: 'says'; text: string }
  /** Its conversation can be resumed: a dialog asks. */
  | { kind: 'asks'; question: string; detail: string };

/**
 * Name a session of the list for a sentence.
 *
 * @param entry The session.
 * @returns Its title and the first 8 characters of its id, which tell sessions of one folder apart.
 */
export function namedSession(entry: SessionEntry): string {
  return `${sessionTitle(entry)} (${entry.id.slice(0, 8)})`;
}

/**
 * Decide what to say when the user chooses a session whose process is gone (`stale`).
 *
 * @param entry The session.
 * @param running The conversation of the attached session while that session runs, else `null`.
 * @returns "says" if it has no conversation, or if the attached session runs that conversation
 *   already; else "asks", with what a resume does.
 */
export function goneSession(entry: SessionEntry, running: string | null): GoneSession {
  const gone = `The session ${namedSession(entry)} seems to be gone: its process no longer reports to calu.`;
  if (entry.conversation === null) return { kind: 'says', text: `${gone} It has no conversation to resume.` };
  if (entry.conversation === running) return { kind: 'says', text: `${gone} The session in this chat continues its conversation.` };
  return {
    kind: 'asks',
    question: `calu: resume the conversation of ${namedSession(entry)}?`,
    detail:
      `${gone} A new session takes its conversation up in ${entry.directory}, unless another session runs it already. ` +
      'A session of the same server that runs in that folder stops then, unless serve.one_session_per_directory is off.',
  };
}

/**
 * Build the row of a stored conversation.
 *
 * @param c The conversation.
 * @returns The row: label = its name, if it has one, and its last user input (one line), or
 *   "(no user input)" without either; description = its coding agent, turns and age; detail =
 *   the conversation's id and whether it was started without calu.
 */
function storedPick(c: StoredConversation): SessionPick {
  return {
    separator: false,
    label: [c.name ? oneLine(c.name) : '', oneLine(c.last_input)].filter(Boolean).join(': ') || '(no user input)',
    description: `${c.agent ? `${c.agent} · ` : ''}${c.turns} turn${c.turns === 1 ? '' : 's'} · ${formatAge(c.age_s)}`,
    detail: `${c.conversation_id}${c.outside ? ' · started without calu' : ''}`,
    choice: { kind: 'stored', conversationId: c.conversation_id },
    current: false,
  };
}

/**
 * Drop VSCode's icon references (`$(name)`, codicons) from a row's text, for a picker that
 * draws no icons, such as the browser pane's.
 *
 * @param text A row's label, description or detail.
 * @returns The text without each `$(name)`. A name starts with a letter and holds letters,
 *   digits and dashes. Runs of spaces become one, and the ends are trimmed.
 */
export function withoutCodicons(text: string): string {
  return text.replace(/\$\([a-z][a-z0-9-]*\)/gi, '').replace(/ {2,}/g, ' ').trim();
}

/**
 * Build the rows of the session QuickPick.
 *
 * @param sessions The result of `ide.sessions` (members may be missing).
 * @param attachedId Id of the attached session, or null.
 * @returns "New session…" first; then the running sessions of the workspace, the other running
 *   sessions, and the stored conversations that no running session uses, each group under a
 *   separator and omitted when empty. "Show older conversations…" is last if there are more.
 */
export function buildSessionPicks(sessions: Partial<IdeSessionsResult>, attachedId: string | null): SessionPick[] {
  const running = Array.isArray(sessions.running) ? sessions.running.filter((s) => s && typeof s.id === 'string') : [];
  const stored = Array.isArray(sessions.stored)
    ? sessions.stored.filter((c) => c && typeof c.conversation_id === 'string' && !c.running)
    : [];
  const picks: SessionPick[] = [
    {
      separator: false,
      label: '$(add) New session…',
      description: '',
      detail: 'Start a session in this workspace folder',
      choice: { kind: 'new' },
      current: false,
    },
  ];
  const here = running.filter((s) => s.here);
  const elsewhere = running.filter((s) => !s.here);
  if (here.length > 0) picks.push({ separator: true, label: 'Running in this workspace' }, ...here.map((s) => runningPick(s, attachedId)));
  if (elsewhere.length > 0) picks.push({ separator: true, label: 'Other running sessions' }, ...elsewhere.map((s) => runningPick(s, attachedId)));
  if (stored.length > 0) picks.push({ separator: true, label: 'Stored conversations (resume or fork)' }, ...stored.map(storedPick));
  if (sessions.more === true) {
    picks.push({
      separator: false,
      label: 'Show older conversations…',
      description: '',
      detail: 'List more of the stored conversations of this folder',
      choice: { kind: 'older' },
      current: false,
    });
  }
  return picks;
}

/** Most characters of a session's name (calu's limit). */
export const MAX_SESSION_NAME = 80;

/**
 * Name a session that is cut from another one.
 *
 * @param how "fork" (a copy that continues beside the original) or "rewind" (the conversation
 *   from before one of its turns).
 * @param from The display name of the session it is cut from (its name, or its directory's
 *   last segment).
 * @returns "fork of <from>" or "rewind of <from>", cut to `MAX_SESSION_NAME` characters with
 *   "…"; "" if `from` is empty.
 *
 * @example derivedSessionName("rewind", "parser work") === "rewind of parser work"
 */
export function derivedSessionName(how: 'fork' | 'rewind', from: string): string {
  const base = from.trim();
  if (!base) return '';
  const name = `${how} of ${base}`;
  return name.length <= MAX_SESSION_NAME ? name : `${name.slice(0, MAX_SESSION_NAME - 1)}…`;
}

/**
 * Check a session name entered by the user.
 *
 * @param name The text of the input box.
 * @returns `undefined` if the name is acceptable (at most 80 characters after trimming; empty
 *   removes the name), else the message to show.
 */
export function validateSessionName(name: string): string | undefined {
  return name.trim().length > 80 ? 'A session name has at most 80 characters.' : undefined;
}
