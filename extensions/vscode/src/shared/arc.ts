/**
 * The ARC view's data and messages, without `vscode`
 * (45923e43:agent/records/notes/arc-design.md, 6.4).
 *
 * ARC is calu's agent relay chat: channels in calu's database in which the main agents of
 * sessions and people exchange short lines. The view shows what the bridge's
 * `ide.arc.snapshot` returns and sends a typed line with `ide.arc.line`
 * (`calu.ide.arcview`). This module holds the shapes of both, the messages between the view's
 * script and the extension host, and what a message line shows.
 *
 *     webview ── {type: 'line', channel, line} ─────────► host ── ide.arc.line ──► calu ide
 *             ── {type: 'channel', channel} ────────────►      ── ide.arc.snapshot ──►
 *             ◄─ {type: 'snapshot', snapshot} ───────────
 *             ◄─ {type: 'answer', text, error, toLine?} ─
 */

/** A channel in the list (`ArcClient.snapshot`, `Snapshot.as_json`). */
export interface ArcChannelRow {
  name: string;
  topic: string;
  members: number;
  /** Messages after the person's last look; 0 where the person is no member. */
  unread: number;
}

/** One message of the channel in view. */
export interface ArcMessageRow {
  id: number;
  /** ISO 8601 time. */
  at: string;
  nick: string;
  /** "agent" or "user" (a person), from the stored row, never from the text. */
  sender: 'agent' | 'user';
  /** "say", "me" and "msg" (a direct message) are lines a member wrote; the others are events. */
  kind: 'say' | 'me' | 'msg' | 'join' | 'part' | 'topic' | 'nick' | 'notice';
  text: string;
  /** The recipient's nick of a direct message (`msg`); "" otherwise. */
  to: string;
}

/** One member of the channel in view. */
export interface ArcMemberRow {
  nick: string;
  kind: 'agent' | 'user';
  /** An agent's session state ("idle", "running", "not running", ...); "you" or a name for a person. */
  state: string;
  /** An agent's project or directory and host, "" if no run of its conversation is known; "" for a person. */
  where: string;
  wake: string;
}

/** The result of `ide.arc.snapshot`. */
export interface ArcSnapshot {
  enabled: boolean;
  user: string;
  channel: string | null;
  topic: string;
  channels: ArcChannelRow[];
  messages: ArcMessageRow[];
  members: ArcMemberRow[];
}

/** The result of `ide.arc.line`. */
export type ArcLineResult = { ok: true; answer: string; channel: string | null } | { ok: false; message: string };

/** A message of the view's script to the extension host. */
export type ArcToHost = { type: 'ready' } | { type: 'channel'; channel: string } | { type: 'line'; channel: string; line: string };

/**
 * A message of the extension host to the view's script. An answer with `toLine` true answers
 * the line the person sent last: what it did, or why it was refused; the view puts a refused
 * line back into the input. An answer without it says why the channels cannot be read; with an
 * empty text and `error` false it clears that reason, because they can be read again.
 */
export type ArcToView =
  | { type: 'snapshot'; snapshot: ArcSnapshot }
  | { type: 'answer'; text: string; error: boolean; toLine?: boolean };

/** The longest line the view sends; the bridge refuses longer ones. */
export const MAX_LINE = 2000;

/**
 * Check a message from the view's script.
 *
 * @param raw Whatever the webview posted.
 * @returns The message, or `undefined` for anything that is not one of `ArcToHost`'s shapes
 *   (a line longer than `MAX_LINE` included).
 */
export function parseArcToHost(raw: unknown): ArcToHost | undefined {
  if (typeof raw !== 'object' || raw === null) return undefined;
  const message = raw as Record<string, unknown>;
  switch (message.type) {
    case 'ready':
      return { type: 'ready' };
    case 'channel':
      return typeof message.channel === 'string' ? { type: 'channel', channel: message.channel } : undefined;
    case 'line':
      if (typeof message.channel !== 'string' || typeof message.line !== 'string') return undefined;
      if (message.line.length > MAX_LINE) return undefined;
      return { type: 'line', channel: message.channel, line: message.line };
    default:
      return undefined;
  }
}

/** What one message line shows, in parts the view puts into elements as text. */
export interface MessageParts {
  /** The local time, "HH:MM". */
  time: string;
  /** "<nick>" for a line a member said, "<nick → recipient>" for a direct message; "" otherwise. */
  nick: string;
  /** The rest: the text, or "* nick text" for a line in the third person and an event. */
  text: string;
  /** CSS classes: "person" or "agent", and "me", "direct" or "event" where it applies. */
  classes: string[];
}

/**
 * Split a message into what its line shows.
 *
 * @param message The message.
 * @param timeOf Formats the time (tests pass a fixed one; the view uses the locale's).
 * @returns The parts.
 */
export function messageParts(message: ArcMessageRow, timeOf: (iso: string) => string): MessageParts {
  const classes = [message.sender === 'user' ? 'person' : 'agent'];
  if (message.kind === 'me') classes.push('me');
  else if (message.kind === 'msg') classes.push('direct');
  else if (message.kind !== 'say') classes.push('event');
  if (message.kind === 'say') {
    return { time: timeOf(message.at), nick: `<${message.nick}>`, text: message.text, classes };
  }
  if (message.kind === 'msg') {
    return { time: timeOf(message.at), nick: `<${message.nick} → ${message.to}>`, text: message.text, classes };
  }
  return { time: timeOf(message.at), nick: '', text: `* ${message.nick} ${message.text}`, classes };
}

/**
 * Describe a member for the member list.
 *
 * @param member The member.
 * @returns The second line under the nick: for an agent its place and its wake setting
 *   ("calu on box · wake mention"), or only the wake setting if the place is not known; for a
 *   person "".
 */
export function memberDetail(member: ArcMemberRow): string {
  if (member.kind !== 'agent') return '';
  return [member.where, `wake ${member.wake}`].filter(Boolean).join(' · ');
}
