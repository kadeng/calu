import { describe, expect, it } from 'vitest';
import { MAX_CHARS, SaveBases, SaveReports, enableOffer, humanDiffParams, normaliseLineEnds } from '../../src/shared/humanDiffs';

describe('humanDiffParams', () => {
  it('sends the path relative to the folder and the texts with "\\n" line ends', () => {
    expect(humanDiffParams('/w', '/w/doc/a.md', 'a\r\n', 'b\n')).toEqual({ path: 'doc/a.md', before: 'a\n', after: 'b\n' });
  });
  it('sends nothing for a file outside the folder, an unknown before, equal texts or long texts', () => {
    expect(humanDiffParams('/w', '/elsewhere/a.md', 'a', 'b')).toBeNull();
    expect(humanDiffParams('/w', '/w/a.md', undefined, 'b')).toBeNull();
    expect(humanDiffParams('/w', '/w/a.md', 'a\r\n', 'a\n')).toBeNull();
    expect(humanDiffParams('/w', '/w/a.md', 'x'.repeat(MAX_CHARS + 1), 'b')).toBeNull();
  });
  it('normalises lone carriage returns too', () => {
    expect(normaliseLineEnds('a\rb\r\nc')).toBe('a\nb\nc');
  });
});

describe('SaveReports', () => {
  it('logs a line when the outcome changes, and not again while it stays the same', () => {
    const reports = new SaveReports();
    expect(reports.line('a.py', { enabled: false, reason: 'off' })).toContain('a.py was not recorded as a diff: off');
    expect(reports.line('b.py', { enabled: false, reason: 'off' })).toBeNull();
    expect(reports.line('b.py', { enabled: true, reason: 'not tracked by git' })).toContain('b.py was not recorded as a diff: not tracked by git');
    expect(reports.line('c.py', { enabled: true, recorded: true, file: 'agent/human-diffs/x.tmp.diff' })).toContain('c.py in agent/human-diffs/x.tmp.diff');
    expect(reports.line('d.py', { enabled: true, recorded: true, file: 'agent/human-diffs/y.tmp.diff' })).toBeNull();
  });

  it('takes every answer that is not an object as one without a reason, logged once', () => {
    const reports = new SaveReports();
    expect(reports.line('a.py', null)).toContain('no reason given');
    expect(reports.line('a.py', 'nonsense')).toBeNull();
  });

  it('says "again" only after a save that was not recorded', () => {
    const recorded = { enabled: true, recorded: true, file: 'agent/x.tmp.diff' };
    const reports = new SaveReports();
    expect(reports.line('a.py', recorded)).toBe('[calu] your saves are recorded as diffs: a.py in agent/x.tmp.diff');
    expect(reports.line('a.py', { enabled: false, reason: 'off' })).toContain('off');
    expect(reports.line('a.py', recorded)).toBe('[calu] your saves are recorded as diffs again: a.py in agent/x.tmp.diff');
  });
});

describe('enableOffer', () => {
  it('reads the offer of an ide.settings.set answer', () => {
    expect(enableOffer({ value: true, offer: { key: 'traces.enabled', text: 'Also?' } })).toEqual({ key: 'traces.enabled', text: 'Also?' });
    expect(enableOffer({ value: true })).toBeNull();
    expect(enableOffer({ value: true, offer: { key: 3 } })).toBeNull();
    expect(enableOffer(null)).toBeNull();
  });
});

describe('SaveBases', () => {
  const key = 'file:///w/doc/a.md';
  /**
   * Plays a save of `after`: returns its params, diffed against the present base, and records
   * `after` in `bases` as the new base.
   */
  const save = (bases: SaveBases, after: string) => {
    const params = humanDiffParams('/w', '/w/doc/a.md', bases.base(key), after);
    bases.saved(key, after);
    return params;
  };

  // The events below are those a real VSCode sent (test/integration has the same edits).

  /** Plays the user's first edit of a saved document: the text first, then the dirty flag. */
  const firstEdit = (bases: SaveBases, text: string) => {
    bases.clean(key, text, true);
    bases.dirtied(key, false);
  };

  it('diffs a save after a single edit against the opened text, and the next save against the saved one', () => {
    const bases = new SaveBases();
    bases.opened(key, 'v1\n', false);
    firstEdit(bases, 'v1 mine\n');
    expect(bases.base(key)).toBe('v1\n');
    bases.clean(key, 'v1 mine\n', false); // the dirty flag clears before onDidSaveTextDocument
    bases.saved(key, 'v1 mine\n');
    firstEdit(bases, 'v1 mine a\n');
    bases.dirtied(key, true); // a second key
    expect(save(bases, 'v1 mine again\n')).toEqual({ path: 'doc/a.md', before: 'v1 mine\n', after: 'v1 mine again\n' });
  });

  it('diffs an overwrite of a version Claude wrote meanwhile against the buffer\'s start', () => {
    const bases = new SaveBases();
    bases.opened(key, 'a\nb\n', false);
    firstEdit(bases, 'a mine\nb\n');
    // Claude writes "a\nb claude\n" on disk, but no change event reaches SaveBases. VSCode keeps
    // the dirty buffer and the user overwrites it, so the base stays the buffer's start.
    expect(save(bases, 'a mine\nb\n')).toEqual({ path: 'doc/a.md', before: 'a\nb\n', after: 'a mine\nb\n' });
  });

  it('diffs against Claude\'s version after a revert, a reload, and a reload without a second event', () => {
    for (const flagFollows of [true, false]) {
      const bases = new SaveBases();
      bases.opened(key, 'a\n', false);
      firstEdit(bases, 'a mine\n');
      bases.clean(key, 'claude 1\n', true); // the user reverts
      if (flagFollows) bases.clean(key, 'claude 1\n', false);
      bases.clean(key, 'claude 2\n', true); // VSCode reloads the clean document
      firstEdit(bases, 'claude 2 mine\n');
      expect(save(bases, 'claude 2 mine\n')).toEqual({ path: 'doc/a.md', before: 'claude 2\n', after: 'claude 2 mine\n' });
    }
  });

  it('keeps an unknown base unknown over a first edit', () => {
    const bases = new SaveBases();
    firstEdit(bases, 'x');
    expect(bases.base(key)).toBeUndefined();
  });

  it('has no base for a document opened dirty, closed, or too long', () => {
    const bases = new SaveBases();
    bases.opened(key, 'restored', true);
    expect(bases.base(key)).toBeUndefined();
    bases.saved(key, 'x');
    expect(bases.base(key)).toBe('x');
    bases.closed(key);
    expect(bases.base(key)).toBeUndefined();
    bases.opened(key, 'x'.repeat(MAX_CHARS + 1), false);
    expect(bases.base(key)).toBeUndefined();
  });
});
