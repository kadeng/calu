/**
 * The chat message of the honesty menu's entry "Ask Claude to fix the marks" (pure: no `vscode`,
 * no DOM).
 *
 * The webview sends the text like a typed chat message (`send`, delivery "queued"). It shows
 * in the chat as the user's message and waits in the queue while Claude works.
 */

/** The message lists at most this many marks; the rest is counted ("and N more"). */
export const MAX_FIX_MARKS = 20;
/** Longest reason of one mark in the message, in characters. */
export const MAX_FIX_REASON = 400;
/** The label of the menu entry. */
export const FIX_MARKS_LABEL = 'Ask Claude to fix the marks';

/** What the message needs of an open honesty mark (`HonestyMarkInfo` fits). */
export interface FixMark {
  /** Path of the file, relative to the project. */
  path: string;
  /** Dotted name of the unit; "" or missing for the whole file. */
  symbol?: string;
  /** Why the unit is marked. */
  reason: string;
}

/**
 * Join the lines of a text and shorten it.
 *
 * @param text Any text.
 * @param max Most characters of the result.
 * @returns The text with every run of white space as one space, trimmed; above `max`
 *   characters, the first `max - 1` and "…".
 */
function oneLine(text: string, max: number): string {
  const line = text.replace(/\s+/g, ' ').trim();
  return line.length > max ? `${line.slice(0, max - 1)}…` : line;
}

/**
 * Write the chat message that asks Claude to fix the open honesty marks.
 *
 * The message has a first line with the number of marks, one line per mark (file, unit,
 * reason) for at most `MAX_FIX_MARKS` marks, a line "and N more" if marks were left out, and
 * one sentence with the request.
 *
 * @param marks The open marks, in the order of the menu.
 * @returns The message, or `null` if there is no mark.
 *
 * @example
 * fixMarksMessage([{ path: 'src/a.py', symbol: 'load', reason: 'It also writes a cache.' }])
 * // The honesty check has 1 open mark:
 * //
 * // - src/a.py, load: It also writes a cache.
 * //
 * // For each mark, make the name, the documentation and the code agree: …
 */
export function fixMarksMessage(marks: readonly FixMark[]): string | null {
  if (marks.length === 0) return null;
  const lines = marks.slice(0, MAX_FIX_MARKS).map((mark) => {
    const unit = oneLine(mark.symbol ?? '', 200) || 'whole file';
    const reason = oneLine(mark.reason, MAX_FIX_REASON) || 'no reason recorded';
    return `- ${oneLine(mark.path, 400) || 'unknown file'}, ${unit}: ${reason}`;
  });
  const more = marks.length - lines.length;
  if (more > 0) lines.push(`- and ${more} more (not listed here)`);
  return [
    `The honesty check has ${marks.length} open mark${marks.length === 1 ? '' : 's'}:`,
    '',
    ...lines,
    '',
    'For each mark, make the name, the documentation and the code agree: change the code, or change the name and the documentation, ' +
      'whichever is right for that unit (neither is preferred), and say for each mark which of the two you chose.',
  ].join('\n');
}
