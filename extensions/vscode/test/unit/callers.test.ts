// The rows of the tree "Callers and Callees" (shared/callers.ts), and the files for which
// package.json offers its context menu entry. No VSCode, no bridge.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { moreRows, rootRows, type CallerRow, type IdeCodaluUsesResult } from '../../src/shared/callers';

/** Makes a path below /w relative, as VSCode does for a file of the workspace. */
const shorten = (path: string) => path.replace(/^\/w\//, '');

/** An answer about `Store.save`; `more` replaces lists. */
function answer(more: Partial<IdeCodaluUsesResult> = {}): IdeCodaluUsesResult {
  return { unit: { name: 'Store.save', path: '/w/store.py', line: 2 }, callers: [], unclear: [], callees: [], unresolved: [], notes: [], ...more };
}

/** A caller at line 31 of jobs.py; `more` replaces fields. */
const caller = (more = {}) => ({ path: '/w/jobs.py', line: 31, column: 4, unit: 'both', kind: 'call', text: 'store.save(record)', reason: '', ...more });

/** Reduces rows to label and children, for comparisons. */
const labels = (rows: CallerRow[]): unknown[] => rows.map((r) => (r.children ? [r.label, labels(r.children)] : r.label));

describe('rootRows', () => {
  it('shows both main groups also when they are empty, and the others only with rows', () => {
    expect(labels(rootRows(answer(), shorten))).toEqual([['Callers (0)', []], ['Callees (0)', []]]);
    const full = rootRows(
      answer({
        notes: ['Callers may be missing.'],
        callers: [caller()],
        unclear: [caller({ line: 32, reason: 'unresolved member on ?' })],
        callees: [{ name: 'dump', path: '/w/out.py', line: 7, signature: 'def dump(x):' }],
        unresolved: [{ expression: 'json.dumps', path: '/w/store.py', line: 3 }],
      }),
      shorten,
    );
    expect(labels(full)).toEqual([['Callers (1)', ['both']], ['Unclear (1)', ['both']], ['Callees (1)', ['dump']], ['Not resolved (1)', ['json.dumps']], 'Callers may be missing.']);
    expect(full.map((r) => r.closed)).toEqual([false, true, false, true, undefined]);
  });

  it('says where a caller is and opens to the callers of the function around it', () => {
    const [group] = rootRows(answer({ callers: [caller(), caller({ unit: '', kind: 'construct', line: 4 })] }), shorten);
    const [inside, top] = group.children!;
    expect(inside).toMatchObject({ description: 'jobs.py:31  store.save(record)', place: { path: '/w/jobs.py', line: 31, column: 4 }, more: { path: '/w/jobs.py', line: 31, direction: 'callers' } });
    // Nothing calls the top level of a file, so that row has no arrow.
    expect(top).toMatchObject({ label: '(top level)', description: 'jobs.py:4 (construct)  store.save(record)', more: undefined });
  });

  it('tells an unclear place from a use through another declaration', () => {
    const rows = rootRows(answer({ callers: [caller({ reason: 'Shape.draw' })], unclear: [caller({ reason: 'no type' })] }), shorten);
    expect(rows[0].children![0].tooltip).toContain('Through another declaration: Shape.draw');
    expect(rows[1].children![0].tooltip).toContain('Unclear: no type');
  });
});

describe('moreRows', () => {
  it('lists one direction, with the unclear places of callers in a closed group', () => {
    const both = answer({ callers: [caller()], unclear: [caller()], callees: [{ name: 'dump', path: '/w/out.py', line: 7, signature: '' }] });
    expect(labels(moreRows(both, 'callers', shorten))).toEqual(['both', ['Unclear (1)', ['both']]]);
    expect(labels(moreRows(both, 'callees', shorten))).toEqual(['dump']);
    expect(moreRows(both, 'callees', shorten)[0].more).toEqual({ path: '/w/out.py', line: 7, direction: 'callees' });
  });

  it('says so when there is nothing', () => {
    expect(labels(moreRows(answer(), 'callers', shorten))).toEqual(['codalu found no callers.']);
    expect(labels(moreRows(answer(), 'callees', shorten))).toEqual(['It uses nothing else in the project.']);
  });

  it('ends with the sentences that say where the answer is incomplete, also when there is nothing', () => {
    const notes = ['Callers may be missing.', '3 more are not shown.'];
    expect(labels(moreRows(answer({ notes }), 'callers', shorten))).toEqual(['codalu found no callers.', ...notes]);
    expect(labels(moreRows(answer({ notes, callers: [caller()], unclear: [caller()] }), 'callers', shorten))).toEqual(['both', ['Unclear (1)', ['both']], ...notes]);
    expect(labels(moreRows(answer({ notes: [notes[1]], callees: [{ name: 'dump', path: '/w/out.py', line: 7, signature: '' }] }), 'callees', shorten))).toEqual(['dump', notes[1]]);
  });
});

describe('the context menu entry', () => {
  it('is offered for the files codalu reads and for no other', () => {
    const { contributes } = JSON.parse(readFileSync(join(__dirname, '..', '..', 'package.json'), 'utf8'));
    const { when } = contributes.menus['editor/context'].find((m: { command: string }) => m.command === 'calu.showCallers');
    const pattern = new RegExp(/=~ \/(.*)\/$/.exec(when)![1]);
    // The source files codalu has a language adapter for; `codalu --help` names only some of them.
    for (const name of ['.py', '.pyi', '.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs', '.rs', '.kt', '.kts', '.java', '.cs', '.c', '.h', '.cc', '.cpp', '.cxx', '.hh', '.hpp', '.hxx', '.inl', '.ipp', '.cu', '.cuh']) expect(name).toMatch(pattern);
    for (const name of ['.md', '.pyx', '.json', '.scala', '.rst', '.vb', '.css']) expect(name).not.toMatch(pattern);
  });
});
