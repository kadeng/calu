// Code questions ("Ask Claude About This"): the state of a thread and the texts it shows.
import { describe, expect, it } from 'vitest';
import {
  STARTING,
  answerMarkdown,
  ask,
  askParams,
  capped,
  closeFences,
  describePlace,
  isRunning,
  linkPlaces,
  onAnswer,
  onFailure,
  onProgress,
  symbolColumn,
  type PlaceLink,
  type QuestionThread,
} from '../../src/shared/question';

/** Make a thread about lines 3 to 5 of src/a.py. */
function thread(): QuestionThread {
  return { id: 'q1', place: { path: 'src/a.py', startLine: 3, endLine: 5, text: 'x = 1' }, exchanges: [] };
}

/** Link every place of src/ to a made-up URI; other paths are no files. */
const link: PlaceLink = (path, line) => (path.startsWith('src/') ? `file:///w/${path}${line ? `#L${line}` : ''}` : undefined);

const SETTINGS = { model: 'opus', effort: '', lookups: true };

describe('a question thread', () => {
  it('sends the first question with its place and the settings', () => {
    const t = thread();
    ask(t, 'What does this do?');
    expect(isRunning(t)).toBe(true);
    expect(askParams(t, SETTINGS)).toEqual({
      question: 'What does this do?',
      question_id: 'q1',
      path: 'src/a.py',
      start_line: 3,
      end_line: 5,
      text: 'x = 1',
      history: [],
      model: 'opus',
      lookups: true,
    });
  });

  it('leaves out an empty model and sends a set effort', () => {
    const t = thread();
    ask(t, 'Why?');
    const params = askParams(t, { model: '', effort: 'low', lookups: false });
    expect(params).not.toHaveProperty('model');
    expect(params).toMatchObject({ effort: 'low', lookups: false });
  });

  it('sends the answered exchanges as history with a follow-up, not the failed ones', () => {
    const t = thread();
    ask(t, 'What is A?');
    onAnswer(t, { question_id: 'q1', answer: 'A is a class.', model: 'claude-opus', duration_ms: 12400, cost_usd: null });
    ask(t, 'What is B?');
    onFailure(t, 'Claude Code failed.', false);
    ask(t, 'And C?');
    expect(askParams(t, SETTINGS).history).toEqual([{ question: 'What is A?', answer: 'A is a class.' }]);
    expect(askParams(t, SETTINGS).question).toBe('And C?');
  });

  it('refuses a second question while one is running', () => {
    const t = thread();
    ask(t, 'One?');
    expect(() => ask(t, 'Two?')).toThrow('no answer yet');
  });

  it('takes progress only into a running question', () => {
    const t = thread();
    expect(onProgress(t, { type: 'text', text: 'x' })).toBe(false);
    const exchange = ask(t, 'One?');
    expect(onProgress(t, { type: 'status', text: 'Reading src/a.py' })).toBe(true);
    expect(onProgress(t, { type: 'text', text: 'It returns' })).toBe(true);
    expect(onProgress(t, { type: 'other', text: 'x' })).toBe(false);
    expect(exchange).toMatchObject({ status: 'Reading src/a.py', answer: 'It returns' });
    onAnswer(t, { question_id: 'q1', answer: 'It returns 1.', model: '', duration_ms: 300, cost_usd: 0.01 });
    expect(exchange).toMatchObject({ state: 'done', answer: 'It returns 1.', status: '', note: '1 s' });
    expect(onProgress(t, { type: 'text', text: 'late' })).toBe(false);
    expect(isRunning(t)).toBe(false);
  });
});

describe('answerMarkdown', () => {
  it('shows what the session does while the answer is written', () => {
    const t = thread();
    const exchange = ask(t, 'One?');
    expect(answerMarkdown(exchange, link)).toBe(`_${STARTING}…_`);
    onProgress(t, { type: 'status', text: 'Reading src/a.py' });
    expect(answerMarkdown(exchange, link)).toBe('_Reading src/a.py…_');
    onProgress(t, { type: 'text', text: 'It returns' });
    expect(answerMarkdown(exchange, link)).toBe('It returns\n\n_Reading src/a.py…_');
  });

  it('links the places of a complete answer and names the model and the time', () => {
    const t = thread();
    const exchange = ask(t, 'One?');
    onAnswer(t, { question_id: 'q1', answer: 'See `src/a.py:4`.', model: 'claude-opus', duration_ms: 12400, cost_usd: null });
    expect(answerMarkdown(exchange, link)).toBe('See [`src/a.py:4`](file:///w/src/a.py#L4).\n\n_claude-opus · 12 s_');
  });

  it('keeps the text so far of a stopped answer and gives the reason of a failed one', () => {
    const t = thread();
    const stopped = ask(t, 'One?');
    onProgress(t, { type: 'text', text: 'It ret' });
    onFailure(t, 'ignored', true);
    expect(answerMarkdown(stopped, link)).toBe('It ret\n\n_Stopped._');
    const failed = ask(t, 'Two?');
    onFailure(t, 'Claude Code was not found.', false);
    expect(answerMarkdown(failed, link)).toBe('**No answer.** Claude Code was not found.');
    const silent = ask(t, 'Three?');
    onFailure(t, '', true);
    expect(answerMarkdown(silent, link)).toBe('_Stopped._');
  });
});

describe('closeFences', () => {
  it('leaves a text alone whose fences are closed', () => {
    for (const text of ['no code', '```py\nx = 1\n```', '~~~\nx\n~~~\ntext', '````\n```\n````', '```\nx\n`````']) {
      expect(closeFences(text), text).toBe(text);
    }
  });

  it('closes the fence a text ends in, with the fence that opened it', () => {
    expect(closeFences('See:\n```py\nx = 1')).toBe('See:\n```py\nx = 1\n```');
    expect(closeFences('~~~~\nx')).toBe('~~~~\nx\n~~~~');
    // An inner fence with an info string, or of the other kind, does not close the outer one.
    expect(closeFences('````\n```ts\nx')).toBe('````\n```ts\nx\n````');
    expect(closeFences('```\n~~~\nx')).toBe('```\n~~~\nx\n```');
    // A closed block followed by a fence line opens a new block.
    expect(closeFences('```\na\n```\n```')).toBe('```\na\n```\n```\n```');
  });

  it('keeps the status and the note of an answer out of an open code block', () => {
    const t = thread();
    const exchange = ask(t, 'One?');
    onProgress(t, { type: 'text', text: 'Like this:\n```py\nx = 1' });
    expect(answerMarkdown(exchange, link)).toBe(`Like this:\n\`\`\`py\nx = 1\n\`\`\`\n\n_${STARTING}…_`);
    onFailure(t, '', true);
    expect(answerMarkdown(exchange, link)).toBe('Like this:\n```py\nx = 1\n```\n\n_Stopped._');
    const done = ask(t, 'Two?');
    onAnswer(t, { question_id: 'q1', answer: '```\nx', model: 'm', duration_ms: 2000, cost_usd: null });
    expect(answerMarkdown(done, link)).toBe('```\nx\n```\n\n_m · 2 s_');
  });
});

describe('linkPlaces', () => {
  it('links a reference in text and one that is a whole code span', () => {
    expect(linkPlaces('In src/a.py:12 and `src/b.py`.', link)).toBe(
      'In [src/a.py:12](file:///w/src/a.py#L12) and [`src/b.py`](file:///w/src/b.py).',
    );
  });

  it('leaves fenced code, longer code spans, existing links and unknown files alone', () => {
    const text = ['```python', 'open("src/a.py:1")', '```', '`cat src/a.py:3`, [src/a.py:4](x), docs/x.md:2'].join('\n');
    expect(linkPlaces(text, link)).toBe(text);
  });

  it('leaves a reference anywhere inside a link alone', () => {
    for (const text of [
      '[see src/a.py:4](x)',
      '[see `src/a.py` here](x)',
      '[`src/a.py:4`](x)',
      '[a[0] in src/a.py:4](x_(y))',
      '[the parser](src/a.py:4)',
      '[src/a.py:4][1]',
      '`f[src/a.py:4](x)`',
      // Brackets in a code span of the link's text, and brackets nested deeper than one level.
      '[`cache[key[0]]`](src/a.py:12)',
      '[`cache[key[0]]` in src/a.py:4](x)',
      '[`list[`](src/a.py:4)',
      '[cache[key[0]]](src/a.py:12)',
      '[cache[key[0]]](<src/a.py:12>)',
      // The link's text goes over two lines.
      '[the reader of\nthe file](src/a.py:12)',
      '[src/a.py:4 and\nits tests](x)',
      '[the reader in `src/a.py` of\nthe file](src/a.py:12)',
    ]) {
      expect(linkPlaces(text, link), text).toBe(text);
    }
  });

  it('links a reference in ordinary parentheses or brackets, also beside a link', () => {
    const place = '[src/a.py:12](file:///w/src/a.py#L12)';
    expect(linkPlaces('see (src/a.py:12) and [see src/a.py:4](x)', link)).toBe(`see (${place}) and [see src/a.py:4](x)`);
    expect(linkPlaces('[src/a.py:12] and [note] (src/a.py:12)', link)).toBe(`[${place}] and [note] (${place})`);
    expect(linkPlaces('[cache[key[0]]](src/a.py:4), src/a.py:12', link)).toBe(`[cache[key[0]]](src/a.py:4), ${place}`);
    expect(linkPlaces('[the\nfile](src/a.py:4) (src/a.py:12)', link)).toBe(`[the\nfile](src/a.py:4) (${place})`);
  });

  it('keeps a code block closed only by a fence that matches the opening one', () => {
    const nested = (outer: string, inner: string): string => [outer, inner, 'src/a.py:1', inner, 'src/a.py:2', outer].join('\n');
    for (const text of [nested('````', '```'), nested('~~~', '```'), nested('```', '```py')]) {
      expect(linkPlaces(text, link), text).toBe(text);
      expect(linkPlaces(`${text}\nsrc/a.py:3`, link), text).toBe(`${text}\n[src/a.py:3](file:///w/src/a.py#L3)`);
    }
  });
});

describe('symbolColumn', () => {
  it('finds the name as a whole word before a longer word that contains it', () => {
    expect(symbolColumn('replant(); plant()', 'plant')).toBe(11);
    expect(symbolColumn('    def plant(self):', 'Decoys.plant')).toBe(8);
  });

  it('falls back to the first occurrence and reports a missing name', () => {
    expect(symbolColumn('replant()', 'plant')).toBe(2);
    expect(symbolColumn('x = 1', 'plant')).toBeUndefined();
    expect(symbolColumn('x = 1', ' ')).toBeUndefined();
    expect(symbolColumn('a.$b(c)', '$b')).toBe(2);
  });
});

describe('capped and describePlace', () => {
  it('cuts a list and says so', () => {
    expect(capped([1, 2, 3], 2)).toEqual({ items: [1, 2], truncated: true });
    expect(capped([1, 2], 2)).toEqual({ items: [1, 2], truncated: false });
  });

  it('names one line or a range', () => {
    expect(describePlace(thread().place)).toBe('src/a.py, lines 3-5');
    expect(describePlace({ path: 'src/a.py', startLine: 7, endLine: 7, text: '' })).toBe('src/a.py, line 7');
  });
});
