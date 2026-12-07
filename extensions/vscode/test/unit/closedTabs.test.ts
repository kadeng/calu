// Closing finished subagent tabs (requirement 90). The tests cover which tabs can be closed,
// the bar and the fold with closed tabs, a closed tab that comes back, "Close all finished", the
// restore menu's entries and the bounds of the remembered lists.
import { describe, expect, it } from 'vitest';
import {
  MAX_CLOSED_SESSIONS,
  MAX_CLOSED_TABS,
  TAB_FOLD_LIMIT,
  closableKeys,
  closeTabs,
  foldTabs,
  hideClosed,
  isClosable,
  pruneClosed,
  rememberClosed,
  reopenTabs,
  tabList,
  type TabView,
} from '../../src/shared/chatModel';
import { MAIN, applyEvents, initialViewState, type ViewEvent } from '../../src/shared/viewState';

/** Build a tab as `tabList` would, with `closable` from `isClosable`. */
function tab(key: string, status: TabView['status'], more: Partial<TabView> = {}): TabView {
  const base = { key, label: key, status, background: false, openEscalations: 0, held: 0, attention: false, ...more };
  return { ...base, closable: isClosable(base) };
}

describe('isClosable', () => {
  it('lets the user close a finished subagent tab without a decision or held steps', () => {
    for (const status of ['completed', 'failed', 'stopped'] as const) expect(isClosable(tab('a', status))).toBe(true);
  });

  it('never closes Main, a running subagent, or a tab with an open decision or held steps', () => {
    expect(isClosable(tab(MAIN, ''))).toBe(false);
    expect(isClosable(tab('a', 'running'))).toBe(false);
    expect(isClosable(tab('a', 'completed', { openEscalations: 1 }))).toBe(false);
    expect(isClosable(tab('a', 'stopped', { held: 2 }))).toBe(false);
  });

  it('is set by tabList from the subagents of the state', () => {
    const events: ViewEvent[] = [
      {
        method: 'agents.update',
        params: {
          agents: [
            { agent_id: 'run', description: 'Run', status: 'running' },
            { agent_id: 'done', description: 'Done', status: 'completed' },
          ],
        },
      },
    ];
    const tabs = tabList(applyEvents(initialViewState(), events), MAIN, {});
    expect(tabs.map((t) => [t.key, t.closable])).toEqual([
      [MAIN, false],
      ['run', false],
      ['done', true],
    ]);
  });
});

describe('hideClosed and the fold', () => {
  const tabs = [tab(MAIN, ''), tab('a', 'completed'), tab('b', 'running'), tab('c', 'failed')];

  it('takes the closed tabs out of the bar and lists them in tab order', () => {
    const { tabs: shown, hidden } = hideClosed(tabs, ['c', 'a']);
    expect(shown.map((t) => t.key)).toEqual([MAIN, 'b']);
    expect(hidden.map((t) => t.key)).toEqual(['a', 'c']);
  });

  it('shows a closed tab again when it needs the user: running again, an open decision, held steps', () => {
    const again = [tab(MAIN, ''), tab('a', 'running'), tab('b', 'completed', { openEscalations: 1 }), tab('c', 'stopped', { held: 1 })];
    const { tabs: shown, hidden } = hideClosed(again, ['a', 'b', 'c']);
    expect(shown.map((t) => t.key)).toEqual([MAIN, 'a', 'b', 'c']);
    expect(hidden).toEqual([]);
  });

  it('does not count closed tabs in "N finished"', () => {
    const many = [tab(MAIN, ''), ...Array.from({ length: TAB_FOLD_LIMIT + 3 }, (_, i) => tab(`f${i}`, 'completed'))];
    expect(foldTabs(hideClosed(many, []).tabs, MAIN).folded).toHaveLength(TAB_FOLD_LIMIT + 3);
    const closed = ['f0', 'f1', 'f2', 'f3'];
    const { tabs: shown, hidden } = hideClosed(many, closed);
    expect(hidden).toHaveLength(4);
    // TAB_FOLD_LIMIT - 1 subagents are left: within the limit, so nothing folds.
    expect(foldTabs(shown, MAIN)).toEqual({ shown, folded: [] });
  });
});

describe('pruneClosed', () => {
  it('forgets a closed tab that came back by itself, and keeps the others', () => {
    const tabs = [tab(MAIN, ''), tab('a', 'running'), tab('b', 'completed')];
    expect(pruneClosed(tabs, ['a', 'b'])).toEqual(['b']);
  });

  it('keeps keys whose subagent is not known yet and returns the same list when nothing changes', () => {
    const closed = ['x', 'b'];
    expect(pruneClosed([tab(MAIN, ''), tab('b', 'completed')], closed)).toBe(closed);
  });
});

describe('closing and restoring', () => {
  it('closes each key once and keeps the newest MAX_CLOSED_TABS', () => {
    expect(closeTabs(['a'], ['b', 'a', 'b'])).toEqual(['a', 'b']);
    const full = Array.from({ length: MAX_CLOSED_TABS }, (_, i) => `t${i}`);
    const next = closeTabs(full, ['new']);
    expect(next).toHaveLength(MAX_CLOSED_TABS);
    expect(next[0]).toBe('t1');
    expect(next[next.length - 1]).toBe('new');
  });

  it('"Close all finished" names every closable tab and no other', () => {
    const tabs = [tab(MAIN, ''), tab('a', 'completed'), tab('b', 'running'), tab('c', 'stopped', { openEscalations: 1 }), tab('d', 'failed')];
    expect(closableKeys(tabs)).toEqual(['a', 'd']);
  });

  it('reopens one tab or all of them', () => {
    expect(reopenTabs(['a', 'b', 'c'], ['b'])).toEqual(['a', 'c']);
    expect(reopenTabs(['a', 'b'], ['a', 'b'])).toEqual([]);
  });

  it('the restore menu lists the closed tabs with their labels, in tab order', () => {
    const tabs = [tab(MAIN, ''), tab('a', 'completed', { label: 'Lint' }), tab('b', 'failed', { label: 'Tests' })];
    expect(hideClosed(tabs, ['b', 'a']).hidden.map((t) => t.label)).toEqual(['Lint', 'Tests']);
  });
});

describe('rememberClosed', () => {
  it('stores the closed tabs per session and drops a session without closed tabs', () => {
    const one = rememberClosed({}, 's1', ['a']);
    expect(one).toEqual({ s1: ['a'] });
    expect(rememberClosed(one, 's1', [])).toEqual({});
    // A session without an entry has no closed tabs.
    expect(Object.hasOwn(one, 's2')).toBe(false);
  });

  it('keeps the newest MAX_CLOSED_SESSIONS sessions', () => {
    let store: Record<string, string[]> = {};
    for (let i = 0; i <= MAX_CLOSED_SESSIONS; i += 1) store = rememberClosed(store, `s${i}`, ['a']);
    expect(Object.keys(store)).toHaveLength(MAX_CLOSED_SESSIONS);
    expect(Object.hasOwn(store, 's0')).toBe(false);
    // Storing again makes a session the newest.
    store = rememberClosed(store, 's1', ['b']);
    store = rememberClosed(store, 'new', ['c']);
    expect(Object.hasOwn(store, 's1')).toBe(true);
    expect(Object.hasOwn(store, 's2')).toBe(false);
  });
});
