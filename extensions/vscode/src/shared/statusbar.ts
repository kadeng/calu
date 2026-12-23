/**
 * The status bar of the attached session, without DOM or `vscode`. It says what the chat shows
 * and what the toggle button sends.
 *
 *     /statusbar <text> or the toggle ──► setStatusbar {command} ──► host: statusbar.set
 *     session ──► statusbar.update (each new setting, each new status text) ──► ViewState.statusbar
 *     ViewState.statusbar ──► statusbarLine()   the line above the composer
 *                         ──► statusbarTitle()  the toggle button's tooltip
 *                         ──► toggleCommand()   what a click on the toggle sends
 *
 * The session parses the command and runs the schedule (`calu.statusbar` in Python): the chat
 * only passes the text on and shows the answers. A status text is an answer to a side question
 * and never part of the conversation.
 */

/** The status bar as the chat shows it (`StatusbarInfo` of the protocol). */
export interface StatusbarView {
  /** Whether the session asks for status updates. */
  enabled: boolean;
  /** Interactions between two updates; `null` when the interval is a time. */
  every: number | null;
  /** Seconds between two updates; `null` when the interval is a count. */
  everySeconds: number | null;
  /** The user's own instructions; "" for none. */
  instructions: string;
  /** The newest status text; "" before the first one. */
  text: string;
  /** When the newest status text arrived (ISO time); `null` before the first one. */
  at: string | null;
  /** How many lines of text the bar shows at most (the setting `statusbar.lines`); more scrolls. */
  lines: number;
}

/** The status bar of a session that never switched it on. */
export const STATUSBAR_OFF: StatusbarView = { enabled: false, every: 10, everySeconds: null, instructions: '', text: '', at: null, lines: 6 };

/**
 * Read the status bar from `statusbar.update` params or the snapshot's `statusbar`.
 *
 * @param p The params as the session sends them (untrusted shape).
 * @returns The status bar. A field of the wrong type takes its value from `STATUSBAR_OFF`. `lines`
 *   is kept between 1 and 20.
 */
export function statusbarOf(p: Record<string, unknown>): StatusbarView {
  const count = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : null);
  return {
    enabled: p.enabled === true,
    every: p.every === null ? null : (count(p.every) ?? STATUSBAR_OFF.every),
    everySeconds: count(p.every_seconds),
    instructions: typeof p.instructions === 'string' ? p.instructions : '',
    text: typeof p.text === 'string' ? p.text : '',
    at: typeof p.at === 'string' && p.at ? p.at : null,
    lines: Math.min(Math.max(Math.floor(count(p.lines) ?? STATUSBAR_OFF.lines), 1), 20),
  };
}

/**
 * Say the interval in words.
 *
 * @param s The status bar.
 * @returns For example "every 10 interactions", "every 2 min" or "every 45 s".
 */
export function intervalText(s: StatusbarView): string {
  const seconds = s.everySeconds;
  if (seconds === null) return `every ${s.every ?? STATUSBAR_OFF.every} interactions`;
  return seconds % 60 === 0 ? `every ${seconds / 60} min` : `every ${seconds} s`;
}

/**
 * Describe the settings in one sentence, for the notice after `/statusbar`.
 *
 * @param s The status bar.
 * @returns "Status bar off." or, for example, "Status bar on, every 5 interactions: name the file."
 *   No period is added after instructions that already end with ".", "!" or "?".
 */
export function describeStatusbar(s: StatusbarView): string {
  if (!s.enabled) return 'Status bar off.';
  const custom = s.instructions ? `: ${s.instructions}` : '';
  const end = /[.!?]$/.test(custom) ? '' : '.';
  return `Status bar on, ${intervalText(s)}${custom}${end}`;
}

/**
 * Return the command a click on the toggle button sends.
 *
 * @param s The status bar as the chat knows it.
 * @returns "off" while it is on, "on" while it is off. The session keeps the interval and the
 *   instructions for both.
 */
export function toggleCommand(s: StatusbarView): 'on' | 'off' {
  return s.enabled ? 'off' : 'on';
}

/**
 * Return the toggle button's tooltip.
 *
 * @param s The status bar.
 * @returns What a click does, and the interval while it is on.
 */
export function statusbarTitle(s: StatusbarView): string {
  return s.enabled
    ? `Status bar on (${intervalText(s)}): click to switch it off`
    : 'Status bar: a short summary of what the agent is doing, asked beside the work on a schedule (/statusbar)';
}

/**
 * Say how long ago a time was, in the largest whole unit.
 *
 * @param at An ISO time.
 * @param now The time now, in milliseconds since the epoch.
 * @returns "just now" under 10 seconds (also for a time in the future), else for example
 *   "45 s ago", "3 min ago" or "2 h ago"; "" if `at` is not a valid time.
 */
export function ageText(at: string, now: number): string {
  const then = Date.parse(at);
  if (Number.isNaN(then)) return '';
  const seconds = Math.floor((now - then) / 1000);
  if (seconds < 10) return 'just now';
  if (seconds < 60) return `${seconds} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  return `${Math.floor(seconds / 3600)} h ago`;
}

/**
 * Return what the status line above the composer shows.
 *
 * @param s The status bar.
 * @param now The time now, in milliseconds since the epoch.
 * @returns `null` while the status bar is off or has no text yet; otherwise the newest text and
 *   how old it is (`ageText`; "" without a time).
 */
export function statusbarLine(s: StatusbarView, now: number): { text: string; age: string } | null {
  if (!s.enabled || !s.text) return null;
  return { text: s.text, age: s.at ? ageText(s.at, now) : '' };
}
