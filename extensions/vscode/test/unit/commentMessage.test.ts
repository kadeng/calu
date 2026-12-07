// The tests cover the message of a comment "for Claude": how it is written, read back, labelled
// and shown in the chat.
import { describe, expect, it } from 'vitest';
import { commentLabel, commentMessageText, parseCommentMessage, sameComment, type SentComment } from '../../src/shared/commentMessage';
import { MAIN, applyEvent, applyEvents, initialViewState, type ViewEvent } from '../../src/shared/viewState';

/**
 * Shorthand for a reducer event.
 *
 * @returns The event.
 */
function ev(method: string, params: Record<string, unknown> = {}): ViewEvent {
  return { method, params };
}

const FILE: SentComment = { kind: 'file', path: 'src/a.py', after: { start_line: 3, end_line: 5, text: 'a\n```\nb' }, text: 'Why?\nSecond line' };
const ADDED: SentComment = {
  kind: 'diff',
  path: 'src/a.py',
  before: { start_line: 3, end_line: 2, text: '' },
  after: { start_line: 3, end_line: 3, text: 'x = 1' },
  text: 'Keep it.',
  ref: 'HEAD',
};
const REMOVED: SentComment = {
  kind: 'diff',
  path: 'b.py',
  before: { start_line: 7, end_line: 8, text: 'p\nq' },
  after: { start_line: 7, end_line: 6, text: '' },
  text: 'Why removed?',
};

// What `calu.comments.format.format_comment` returns for the three comments above.
const FILE_TEXT = '[User comment on `src/a.py`, lines 3-5]\n````\na\n```\nb\n````\n\nComment:\nWhy?\nSecond line';
const ADDED_TEXT =
  '[User comment on a diff against HEAD of `src/a.py`]\nBefore the change (no lines (insertion point before line 3)):\n```\n\n```\n\nAfter the change (line 3):\n```\nx = 1\n```\n\nComment:\nKeep it.';
const REMOVED_TEXT =
  '[User comment on a diff of `b.py`]\nBefore the change (lines 7-8):\n```\np\nq\n```\n\nAfter the change (no lines (insertion point before line 7)):\n```\n\n```\n\nComment:\nWhy removed?';

describe('commentMessageText', () => {
  it('writes the message as calu does', () => {
    expect(commentMessageText(FILE)).toBe(FILE_TEXT);
    expect(commentMessageText(ADDED)).toBe(ADDED_TEXT);
    expect(commentMessageText(REMOVED)).toBe(REMOVED_TEXT);
  });
});

describe('parseCommentMessage', () => {
  it('reads a file comment', () => {
    expect(parseCommentMessage(FILE_TEXT)).toEqual({ kind: 'file', path: 'src/a.py', lines: 'lines 3-5', linesBefore: null, ref: null, text: 'Why?\nSecond line' });
  });

  it('reads a diff comment with and without a ref', () => {
    expect(parseCommentMessage(ADDED_TEXT)).toEqual({
      kind: 'diff',
      path: 'src/a.py',
      lines: 'line 3',
      linesBefore: 'no lines (insertion point before line 3)',
      ref: 'HEAD',
      text: 'Keep it.',
    });
    expect(parseCommentMessage(REMOVED_TEXT)).toMatchObject({ kind: 'diff', path: 'b.py', ref: null, linesBefore: 'lines 7-8', text: 'Why removed?' });
  });

  it('keeps a comment text that looks like the message itself', () => {
    const text = commentMessageText({ ...FILE, text: 'See:\n\nComment:\n```\nx\n```' });
    expect(parseCommentMessage(text)?.text).toBe('See:\n\nComment:\n```\nx\n```');
  });

  it('ignores white space around the message', () => {
    expect(parseCommentMessage(`\n${FILE_TEXT}\n`)?.path).toBe('src/a.py');
  });

  it('takes no other message for a comment', () => {
    expect(parseCommentMessage('')).toBeUndefined();
    expect(parseCommentMessage('Fix it.')).toBeUndefined();
    expect(parseCommentMessage('[User comment on `a.py`, line 2]')).toBeUndefined();
    expect(parseCommentMessage('[User comment on `a.py`, line 2]\n```\nx\n```\n\nComment:\n  ')).toBeUndefined();
    // Cut short: the fence is not closed.
    expect(parseCommentMessage(FILE_TEXT.slice(0, 50))).toBeUndefined();
    expect(parseCommentMessage(ADDED_TEXT.replace('After the change', 'Later'))).toBeUndefined();
    expect(parseCommentMessage(`Note: ${FILE_TEXT}`)).toBeUndefined();
  });
});

describe('commentLabel', () => {
  it('names the file and the lines', () => {
    expect(commentLabel(parseCommentMessage(FILE_TEXT)!)).toBe('Comment on src/a.py:3-5');
    expect(commentLabel(parseCommentMessage(commentMessageText({ ...FILE, after: { start_line: 12, end_line: 12, text: 'x' } }))!)).toBe('Comment on src/a.py:12');
  });

  it('names a diff, its left side and removed lines', () => {
    expect(commentLabel(parseCommentMessage(ADDED_TEXT)!)).toBe('Comment on the diff of src/a.py:3 (against HEAD)');
    expect(commentLabel(parseCommentMessage(REMOVED_TEXT)!)).toBe('Comment on the diff of b.py:7-8 (before the change)');
  });
});

describe('sameComment', () => {
  it('compares place and text, not the quoted lines', () => {
    expect(sameComment(FILE_TEXT, commentMessageText({ ...FILE, after: { ...FILE.after, text: 'other lines' } }))).toBe(true);
    expect(sameComment(FILE_TEXT, commentMessageText({ ...FILE, text: 'Other words' }))).toBe(false);
    expect(sameComment(FILE_TEXT, commentMessageText({ ...FILE, path: 'src/b.py' }))).toBe(false);
    expect(sameComment('hello', 'hello')).toBe(false);
  });
});

describe('a comment in the chat', () => {
  it('shows an accepted comment at once, as not read yet', () => {
    const s = applyEvent(initialViewState(), ev('ui.commentSent', { text: FILE_TEXT }));
    expect(s.items[MAIN]).toMatchObject([{ kind: 'user', source: 'user', text: FILE_TEXT, pending: true, uuid: null }]);
  });

  it('shows nothing for a text that is no comment', () => {
    const s0 = initialViewState();
    expect(applyEvent(s0, ev('ui.commentSent', { text: 'Fix it.' }))).toBe(s0);
    expect(applyEvent(s0, ev('ui.commentSent', {}))).toBe(s0);
  });

  it('does not show the comment twice when Claude takes it in', () => {
    const s = applyEvents(initialViewState(), [
      ev('user.input', { text: 'Start.' }),
      ev('ui.commentSent', { text: FILE_TEXT }),
      ev('assistant.text', { text: 'Working.' }),
      ev('user.input', { text: FILE_TEXT, uuid: 'u-2' }),
    ]);
    const users = s.items[MAIN].filter((i) => i.kind === 'user');
    expect(users).toHaveLength(2);
    expect(users[1]).toMatchObject({ text: FILE_TEXT, uuid: 'u-2' });
    expect(users[1]).not.toHaveProperty('pending');
    // The entry keeps its place, before what Claude wrote in between.
    expect(s.items[MAIN].map((i) => i.kind)).toEqual(['user', 'user', 'assistant']);
  });

  it('matches each pending comment once, oldest first', () => {
    const s = applyEvents(initialViewState(), [
      ev('ui.commentSent', { text: FILE_TEXT }),
      ev('ui.commentSent', { text: FILE_TEXT }),
      ev('user.input', { text: FILE_TEXT }),
    ]);
    expect(s.items[MAIN].map((i) => (i.kind === 'user' ? i.pending === true : null))).toEqual([false, true]);
  });

  it('appends a comment of another client and any other message', () => {
    const s = applyEvents(initialViewState(), [
      ev('ui.commentSent', { text: FILE_TEXT }),
      ev('user.input', { text: ADDED_TEXT }),
      ev('user.input', { text: 'Fix it.' }),
      // Not the user's words: never taken for the pending comment.
      ev('user.input', { text: FILE_TEXT, source: 'system' }),
    ]);
    expect(s.items[MAIN]).toHaveLength(4);
    expect(s.items[MAIN][0]).toMatchObject({ pending: true });
  });

  it('does not take a pending comment for a recorded input', () => {
    const attached = applyEvent(
      initialViewState(),
      ev('ui.attached', { session_id: 's1', initialize: {}, snapshot: { session_id: 's1', state: 'running' }, events: [], complete: true }),
    );
    const pending = applyEvent(attached, ev('ui.commentSent', { text: FILE_TEXT }));
    const history = { turns: [{ index: 1, user_inputs: [FILE_TEXT], answer: 'Done.', ended_at: '2026-11-30T10:00:00Z' }] };
    const s = applyEvent(pending, ev('ui.history', { session_id: 's1', history }));
    // The recorded turn is added whole: the pending entry is not the replay of its input.
    const users = s.items[MAIN].filter((i) => i.kind === 'user');
    expect(users.map((u) => (u.kind === 'user' ? [u.stored === true, u.pending === true] : null))).toEqual([
      [true, false],
      [false, true],
    ]);
  });
});
