// The chat message of the honesty menu's entry "Ask Claude to fix the marks".
import { describe, expect, it } from 'vitest';
import { MAX_FIX_MARKS, MAX_FIX_REASON, fixMarksMessage, type FixMark } from '../../src/shared/honestyFix';
import { MAX_TEXT, parseWebviewMessage } from '../../src/shared/messages';

/**
 * Make `count` marks with different files.
 *
 * @param count How many marks to make.
 * @returns The marks.
 */
function marks(count: number): FixMark[] {
  return Array.from({ length: count }, (_, n) => ({ path: `src/m${n + 1}.py`, symbol: `unit_${n + 1}`, reason: `Reason ${n + 1}.` }));
}

describe('fixMarksMessage', () => {
  it('gives no message without a mark', () => {
    expect(fixMarksMessage([])).toBeNull();
  });

  it('lists file, unit and reason of each mark, then the request', () => {
    const text = fixMarksMessage([
      { path: 'src/a.py', symbol: 'Store.load', reason: 'It also writes a cache.' },
      { path: 'src/b.py', symbol: '', reason: 'The module comment names a function that is gone.' },
    ]);
    expect(text).toBe(
      [
        'The honesty check has 2 open marks:',
        '',
        '- src/a.py, Store.load: It also writes a cache.',
        '- src/b.py, whole file: The module comment names a function that is gone.',
        '',
        'For each mark, make the name, the documentation and the code agree: change the code, or change the name and the documentation, ' +
          'whichever is right for that unit (neither is preferred), and say for each mark which of the two you chose.',
      ].join('\n'),
    );
  });

  it('says "1 open mark" for one', () => {
    expect(fixMarksMessage(marks(1))?.split('\n')[0]).toBe('The honesty check has 1 open mark:');
  });

  it('keeps each mark on one line and cuts a long reason', () => {
    const text = fixMarksMessage([{ path: 'a.py', symbol: 'f', reason: `first\n\n  second ${'x'.repeat(2 * MAX_FIX_REASON)}` }]) ?? '';
    const line = text.split('\n')[2];
    expect(line.startsWith('- a.py, f: first second xxx')).toBe(true);
    expect(line.endsWith('…')).toBe(true);
    expect(line.length).toBe('- a.py, f: '.length + MAX_FIX_REASON);
    expect(text.split('\n')).toHaveLength(5);
  });

  it('says so when a mark has no reason', () => {
    expect(fixMarksMessage([{ path: 'a.py', symbol: 'f', reason: ' ' }])).toContain('- a.py, f: no reason recorded');
  });

  it('lists at most MAX_FIX_MARKS marks and counts the rest', () => {
    const exact = (fixMarksMessage(marks(MAX_FIX_MARKS)) ?? '').split('\n');
    expect(exact.filter((l) => l.startsWith('- '))).toHaveLength(MAX_FIX_MARKS);
    expect(exact.some((l) => l.includes('more'))).toBe(false);

    const many = (fixMarksMessage(marks(MAX_FIX_MARKS + 7)) ?? '').split('\n');
    expect(many[0]).toBe(`The honesty check has ${MAX_FIX_MARKS + 7} open marks:`);
    expect(many.filter((l) => l.startsWith('- src/'))).toHaveLength(MAX_FIX_MARKS);
    expect(many[2 + MAX_FIX_MARKS]).toBe('- and 7 more (not listed here)');
    expect(many.join('\n')).not.toContain(`src/m${MAX_FIX_MARKS + 1}.py`);
  });

  it('fits the chat message the host accepts', () => {
    const long = Array.from({ length: 500 }, () => ({ path: 'p'.repeat(2000), symbol: 's'.repeat(2000), reason: 'r'.repeat(5000) }));
    const text = fixMarksMessage(long) ?? '';
    expect(text.length).toBeLessThan(MAX_TEXT);
    expect(parseWebviewMessage({ type: 'send', text, delivery: 'queued', to: 'main', images: [] })).toEqual({ type: 'send', text, delivery: 'queued', to: 'main', images: [] });
  });
});
