/**
 * The chat message of a comment "for Claude" (pure: no `vscode`, no DOM).
 *
 * A session gives Claude a comment as a user message with a fixed form (`format_comment` in
 * `calu.comments.format`). For a comment in an editor:
 *
 *     [User comment on `src/a.py`, lines 3-5]
 *     ```
 *     the selected lines
 *     ```
 *
 *     Comment:
 *     the user's text
 *
 * A comment in a diff starts with "[User comment on a diff against HEAD of `src/a.py`]" and
 * quotes the lines before and after the change.
 *
 * The session sends no event of its own for a comment. Claude Code reports the message when
 * Claude takes it in (`user.input`). calu's record keeps it as an input of the turn.
 *
 * - `commentMessageText` writes that message from the `Comment` the session returned, so the
 *   chat can show the comment at once.
 * - `parseCommentMessage` reads it back, so the chat shows a comment as a comment wherever the
 *   message comes from: the entry shown at once, the event, or the recorded history.
 */

/** A range of lines of one version of a file (`Excerpt` of the protocol fits). */
export interface CommentExcerpt {
  /** First line, 1-based. */
  start_line: number;
  /** Last line, inclusive; `start_line - 1` for no lines. */
  end_line: number;
  /** The lines. */
  text: string;
}

/** A comment as the session returns it (`Comment` of the protocol fits). */
export interface SentComment {
  kind: 'diff' | 'file';
  /** Path relative to the project, "/" separators. */
  path: string;
  /** The selected lines (after the change, for a diff comment). */
  after: CommentExcerpt;
  /** For a diff comment: the lines before the change. */
  before?: CommentExcerpt | null;
  /** The user's text. */
  text: string;
  /** For a diff comment: the version of the left side, e.g. "HEAD". */
  ref?: string | null;
}

/** What `parseCommentMessage` reads from a comment's message. */
export interface CommentMessage {
  kind: 'diff' | 'file';
  /** Path relative to the project. */
  path: string;
  /**
   * The lines the comment is on, as the message names them: "line 3", "lines 3-5" or "no lines
   * (insertion point before line 3)". For a diff comment: the lines after the change.
   */
  lines: string;
  /** For a diff comment: the lines before the change, in the same form; else `null`. */
  linesBefore: string | null;
  /** For a diff comment: the version of the left side if the message names one; else `null`. */
  ref: string | null;
  /** The user's text. */
  text: string;
}

/**
 * Name the lines of an excerpt as `format_comment` does.
 *
 * @param excerpt The excerpt.
 * @returns "line N", "lines N-M" or "no lines (insertion point before line N)".
 */
function linesLabel(excerpt: CommentExcerpt): string {
  if (excerpt.end_line === excerpt.start_line - 1) return `no lines (insertion point before line ${excerpt.start_line})`;
  if (excerpt.start_line === excerpt.end_line) return `line ${excerpt.start_line}`;
  return `lines ${excerpt.start_line}-${excerpt.end_line}`;
}

/**
 * Put a text into a Markdown code fence that the text cannot close (`calu.markdown.fence`).
 *
 * @param text The text.
 * @returns The opening fence line, the text without one trailing newline, the closing fence
 *   line. The fence is one backtick longer than the longest run of backticks in the text, and
 *   at least three.
 */
function fence(text: string): string {
  const longest = Math.max(0, ...(text.match(/`+/g) ?? []).map((run) => run.length));
  const marker = '`'.repeat(Math.max(3, longest + 1));
  return `${marker}\n${text.endsWith('\n') ? text.slice(0, -1) : text}\n${marker}`;
}

/**
 * Write the user message a session gives Claude for a comment (`format_comment` of calu).
 *
 * @param comment The comment as the session returned it.
 * @returns The message. `parseCommentMessage` reads it back.
 *
 * @example
 * commentMessageText({ kind: 'file', path: 'a.py', after: { start_line: 2, end_line: 2, text: 'x = 1' }, text: 'Why 1?' })
 * // "[User comment on `a.py`, line 2]\n```\nx = 1\n```\n\nComment:\nWhy 1?"
 */
export function commentMessageText(comment: SentComment): string {
  let header: string;
  let body: string;
  if (comment.kind === 'diff' && comment.before) {
    header = `[User comment on a diff${comment.ref ? ` against ${comment.ref}` : ''} of \`${comment.path}\`]`;
    body =
      `Before the change (${linesLabel(comment.before)}):\n${fence(comment.before.text)}\n\n` +
      `After the change (${linesLabel(comment.after)}):\n${fence(comment.after.text)}`;
  } else {
    header = `[User comment on \`${comment.path}\`, ${linesLabel(comment.after)}]`;
    body = fence(comment.after.text);
  }
  return `${header}\n${body}\n\nComment:\n${comment.text}`;
}

/** The three forms of a lines label, as a pattern source. */
const LINES = 'line \\d+|lines \\d+-\\d+|no lines \\(insertion point before line \\d+\\)';
/** The first line of a file comment: path and lines. */
const FILE_HEADER = new RegExp(`^\\[User comment on \`(.+)\`, (${LINES})\\]$`);
/** The first line of a diff comment: the optional ref and the path. */
const DIFF_HEADER = /^\[User comment on a diff(?: against (.+?))? of `(.+)`\]$/;
/** The line above the fence of a diff side. */
const SIDE = new RegExp(`^(Before|After) the change \\((${LINES})\\):$`);

/**
 * Find the end of a code fence.
 *
 * @param lines The message's lines.
 * @param open Index of the opening fence line.
 * @returns The index after the closing fence line (the next line equal to the opening one), or
 *   -1 if `lines[open]` is no fence of three or more backticks or the fence is not closed.
 */
function afterFence(lines: readonly string[], open: number): number {
  const marker = lines[open] ?? '';
  if (!/^`{3,}$/.test(marker)) return -1;
  const close = lines.indexOf(marker, open + 1);
  return close < 0 ? -1 : close + 1;
}

/**
 * Read a user message as a comment, if it has the form a session gives a comment.
 *
 * @param text The text of a user message.
 * @returns The comment's place and text, or `undefined` if the message has another form, also
 *   if it was cut short before the user's text or that text is blank. A cut inside the user's
 *   text is not noticed: the comment then has the shortened text.
 *
 * @example
 * parseCommentMessage('[User comment on `a.py`, line 2]\n```\nx = 1\n```\n\nComment:\nWhy 1?')
 * // { kind: 'file', path: 'a.py', lines: 'line 2', linesBefore: null, ref: null, text: 'Why 1?' }
 */
export function parseCommentMessage(text: string): CommentMessage | undefined {
  const lines = text.trim().split('\n');
  let at: number;
  let found: Omit<CommentMessage, 'text'>;
  const diff = DIFF_HEADER.exec(lines[0]);
  if (diff) {
    const before = SIDE.exec(lines[1] ?? '');
    if (!before || before[1] !== 'Before') return undefined;
    at = afterFence(lines, 2);
    if (at < 0 || lines[at] !== '') return undefined;
    const after = SIDE.exec(lines[at + 1] ?? '');
    if (!after || after[1] !== 'After') return undefined;
    at = afterFence(lines, at + 2);
    found = { kind: 'diff', path: diff[2], lines: after[2], linesBefore: before[2], ref: diff[1] ?? null };
  } else {
    const file = FILE_HEADER.exec(lines[0]);
    if (!file) return undefined;
    at = afterFence(lines, 1);
    found = { kind: 'file', path: file[1], lines: file[2], linesBefore: null, ref: null };
  }
  if (at < 0 || lines[at] !== '' || lines[at + 1] !== 'Comment:') return undefined;
  const own = lines.slice(at + 2).join('\n').trim();
  return own ? { ...found, text: own } : undefined;
}

/**
 * Shorten a lines label for the label of a comment.
 *
 * @param lines "line N", "lines N-M" or "no lines (insertion point before line N)".
 * @returns ":N", ":N-M" or ", before line N".
 */
function place(lines: string): string {
  const range = /^lines? (\d+(?:-\d+)?)$/.exec(lines);
  if (range) return `:${range[1]}`;
  const before = /before line (\d+)/.exec(lines);
  return before ? `, before line ${before[1]}` : '';
}

/**
 * Write the small label the chat shows above a comment.
 *
 * @param comment The comment (`parseCommentMessage`).
 * @returns "Comment on src/a.py:3-5" for a file comment; "Comment on the diff of src/a.py:3-5"
 *   for a diff comment, with " (against HEAD)" if the message names the left side. For a diff
 *   comment on removed lines the place is that of the lines before the change, with
 *   " (before the change)".
 */
export function commentLabel(comment: CommentMessage): string {
  if (comment.kind === 'file') return `Comment on ${comment.path}${place(comment.lines)}`;
  const removed = comment.lines.startsWith('no lines') && comment.linesBefore !== null && !comment.linesBefore.startsWith('no lines');
  const where = removed ? `${place(comment.linesBefore ?? '')} (before the change)` : place(comment.lines);
  return `Comment on the diff of ${comment.path}${where}${comment.ref ? ` (against ${comment.ref})` : ''}`;
}

/**
 * Say whether two messages are the same comment.
 *
 * @param a The text of a user message.
 * @param b The text of another one.
 * @returns True if both have the form of a comment and agree in kind, path, lines, lines before
 *   the change, ref and the user's text. The quoted lines are not compared.
 */
export function sameComment(a: string, b: string): boolean {
  const first = parseCommentMessage(a);
  const second = parseCommentMessage(b);
  if (!first || !second) return false;
  return (
    first.kind === second.kind &&
    first.path === second.path &&
    first.lines === second.lines &&
    first.linesBefore === second.linesBefore &&
    first.ref === second.ref &&
    first.text === second.text
  );
}
