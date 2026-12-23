// The busy indicator: the `ui.busy` reducer case, the pure helpers of shared/busy.ts, and what
// the setup cards, the session dropdown and its button show while a slow action runs. It also
// tests the time limit that releases a blocking action.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BUSY_LIMIT_MS, BusyTracker, busyText, busyTimeoutText, changesSession, sessionChangeBusy } from '../../src/shared/busy';
import { BUSY_CARD, sessionLabel, sessionMenu, setupCards } from '../../src/shared/chatModel';
import { applyEvents, initialViewState, type ViewEvent, type ViewState } from '../../src/shared/viewState';

/**
 * Build a state from events.
 *
 * @param events The events to apply, in order, to the initial state.
 * @returns The state after the events.
 */
function stateOf(...events: ViewEvent[]): ViewState {
  return applyEvents(initialViewState(), events);
}

/**
 * Build a `ui.busy` event.
 *
 * @param id The action's id.
 * @param text The text to show for the action; without it the event clears the action.
 * @returns The event.
 */
const busy = (id: string, text?: string): ViewEvent => ({ method: 'ui.busy', params: text === undefined ? { id } : { id, text } });
const running: ViewEvent = { method: 'bridge.status', params: { status: 'running' } };
const noSession: ViewEvent = {
  method: 'ui.hints',
  params: { hints: [{ id: 'no-session', level: 'info', message: 'No session is attached.', action: 'newSession', actionLabel: 'New session' }] },
};
const locked: ViewEvent = {
  method: 'ui.hints',
  params: { hints: [{ id: 'locked', level: 'warning', message: 'calu needs the password.', action: 'unlock', actionLabel: 'Unlock' }] },
};
const sessions: ViewEvent = {
  method: 'ui.sessions',
  params: { running: [{ id: 'here-1', name: 'refactor', directory: '/home/me/app', state: 'idle', open_escalations: 0, here: true, stale: false }] },
};
const attached: ViewEvent = {
  method: 'ui.attached',
  params: { session_id: 'here-1', initialize: { workspace: '/home/me/app' }, snapshot: { state: 'idle', claude_session_id: 'c-1' }, events: [] },
};

describe('ui.busy', () => {
  it('keeps one entry per id, newest last, and drops it without a text', () => {
    let s = stateOf(busy('connect', 'Checking the setup…'), busy('attach', 'Attaching to x…'));
    expect(busyText(s)).toBe('Attaching to x…');
    // A new text keeps the entry's place.
    s = stateOf(busy('connect', 'Checking the setup…'), busy('attach', 'Attaching to x…'), busy('connect', 'Listing the sessions…'));
    expect(s.busy.map((b) => b.id)).toEqual(['connect', 'attach']);
    expect(s.busy[0].text).toBe('Listing the sessions…');
    s = applyEvents(s, [busy('attach')]);
    expect(busyText(s)).toBe('Listing the sessions…');
    expect(stateOf(busy('nonsense', 'x')).busy).toEqual([]);
    expect(busyText(initialViewState())).toBeNull();
  });

  it('blocks the session controls for everything but the restore of the history', () => {
    expect(sessionChangeBusy(stateOf(busy('history', 'Restoring the conversation…')))).toBeNull();
    expect(sessionChangeBusy(stateOf(busy('connect', 'Checking the setup…'), busy('history', 'Restoring the conversation…')))).toBe('Checking the setup…');
    expect(sessionChangeBusy(stateOf({ method: 'ui.starting', params: { title: 'Starting a session', slow: false } }))).toBe('Starting a session…');
    expect(['attach', 'newSession', 'switchSession', 'retryServer', 'unlock', 'forkConversation'].every((t) => changesSession(t as never))).toBe(true);
    expect(changesSession('cancelStart')).toBe(false);
    expect(changesSession('detach')).toBe(false);
  });
});

describe('BusyTracker', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows an action while its work runs and clears it after the outermost run, also on failure', async () => {
    const events: Record<string, unknown>[] = [];
    const tracker = new BusyTracker((e) => events.push(e.params));
    let late: ((text: string) => void) | undefined;
    await tracker.run('connect', 'a', async (say) => {
      await tracker.run('connect', 'a', async () => undefined);
      say('b');
      late = say;
    });
    expect(events).toEqual([{ id: 'connect', text: 'a' }, { id: 'connect', text: 'a' }, { id: 'connect', text: 'b' }, { id: 'connect' }]);
    events.length = 0;
    await expect(tracker.run('attach', 'x', async () => Promise.reject(new Error('no')))).rejects.toThrow('no');
    expect(events).toEqual([{ id: 'attach', text: 'x' }, { id: 'attach' }]);
    events.length = 0;
    late?.('not running');
    expect(events).toEqual([]);
  });

  /** A tracker on vitest's fake timers that records the chat's events and its busy state. */
  function tracked(): { tracker: BusyTracker; events: ViewEvent[]; state: () => ViewState; notices: () => unknown[] } {
    vi.useFakeTimers();
    const events: ViewEvent[] = [];
    const tracker = new BusyTracker((e) => events.push(e));
    return {
      tracker,
      events,
      state: () => applyEvents(initialViewState(), events),
      notices: () => events.filter((e) => e.method === 'ui.notice').map((e) => e.params),
    };
  }

  it('shows no notice for an action that ends within the limit', async () => {
    const { tracker, state, notices } = tracked();
    const done = tracker.run('attach', 'Attaching to x…', () => new Promise<void>((resolve) => setTimeout(resolve, BUSY_LIMIT_MS - 1)));
    await vi.advanceTimersByTimeAsync(BUSY_LIMIT_MS - 1);
    await done;
    await vi.advanceTimersByTimeAsync(BUSY_LIMIT_MS);
    expect(notices()).toEqual([]);
    expect(state().busy).toEqual([]);
  });

  it('releases the controls after the limit with one notice, and ignores the late answer', async () => {
    const { tracker, events, state, notices } = tracked();
    let answer: () => void = () => undefined;
    let say: (text: string) => void = () => undefined;
    const done = tracker.run('attach', 'Attaching to x…', (s) => {
      say = s;
      return new Promise<void>((resolve) => (answer = resolve));
    });
    await vi.advanceTimersByTimeAsync(BUSY_LIMIT_MS - 1);
    expect(sessionChangeBusy(state())).toBe('Attaching to x…');
    await vi.advanceTimersByTimeAsync(1);
    expect(sessionChangeBusy(state())).toBeNull();
    expect(busyText(state())).toBeNull();
    expect(notices()).toEqual([{ level: 'warning', text: busyTimeoutText('Attaching to x…', BUSY_LIMIT_MS) }]);
    expect(busyTimeoutText('Attaching to x…', BUSY_LIMIT_MS)).toContain('No answer after 60 seconds: "Attaching to x…"');
    await vi.advanceTimersByTimeAsync(5 * BUSY_LIMIT_MS);
    expect(notices()).toHaveLength(1);
    const before = events.length;
    say('a later step');
    answer();
    await done;
    expect(events.length).toBe(before);
  });

  it('keeps a newer run of the same id when the released run answers late', async () => {
    const { tracker, state, notices } = tracked();
    let answerOld: () => void = () => undefined;
    let sayOld: (text: string) => void = () => undefined;
    const old = tracker.run('connect', 'Checking the setup…', (s) => {
      sayOld = s;
      return new Promise<void>((resolve) => (answerOld = resolve));
    });
    await vi.advanceTimersByTimeAsync(BUSY_LIMIT_MS);
    let answerNew: () => void = () => undefined;
    const newer = tracker.run('connect', 'Checking the setup again…', () => new Promise<void>((resolve) => (answerNew = resolve)));
    expect(busyText(state())).toBe('Checking the setup again…');
    sayOld('Listing the sessions…');
    answerOld();
    await old;
    expect(busyText(state())).toBe('Checking the setup again…');
    expect(sessionChangeBusy(state())).toBe('Checking the setup again…');
    answerNew();
    await newer;
    expect(state().busy).toEqual([]);
    expect(notices()).toHaveLength(1);
  });

  it('gives the restore of the history no time limit, and a held password check one', async () => {
    const { tracker, state, notices } = tracked();
    const history = tracker.hold('history', 'Restoring the conversation…');
    const password = tracker.hold('password', 'Checking the password…');
    await vi.advanceTimersByTimeAsync(BUSY_LIMIT_MS);
    expect(state().busy.map((b) => b.id)).toEqual(['history']);
    expect(notices()).toHaveLength(1);
    password.end();
    history.end();
    expect(state().busy).toEqual([]);
  });

  it('starts no release after dispose', async () => {
    const { tracker, state, notices } = tracked();
    tracker.hold('attach', 'Attaching to x…');
    tracker.dispose();
    await vi.advanceTimersByTimeAsync(2 * BUSY_LIMIT_MS);
    expect(notices()).toEqual([]);
    expect(state().busy.map((b) => b.id)).toEqual(['attach']);
  });
});

describe('what the chat shows while busy', () => {
  it('puts the busy card first, drops "no session" and disables the buttons that change the session', () => {
    const cards = setupCards(stateOf(running, noSession, locked, busy('connect', 'Checking the setup…')));
    expect(cards.map((c) => c.id)).toEqual([BUSY_CARD, 'locked']);
    expect(cards[0]).toMatchObject({ busy: true, compact: false, message: 'Checking the setup…', secondary: [] });
    expect(cards[1].primary).toMatchObject({ label: 'Unlock', disabled: true });
    // Without a slow action nothing is disabled.
    expect(setupCards(stateOf(running, noSession, locked)).every((c) => !c.primary?.disabled)).toBe(true);
  });

  it('shows a spinner while the bridge starts', () => {
    const starting: ViewEvent = { method: 'bridge.status', params: { status: 'starting' } };
    expect(setupCards(stateOf(starting))).toMatchObject([{ id: 'starting', busy: true, message: 'Starting calu…' }]);
  });

  it('shows the restore of the history as one line above an attached transcript and keeps the controls', () => {
    const cards = setupCards(stateOf(running, sessions, attached, busy('history', 'Restoring the conversation…')));
    expect(cards[0]).toMatchObject({ id: BUSY_CARD, compact: true, busy: true });
    const menu = sessionMenu(stateOf(running, sessions, attached, busy('history', 'Restoring the conversation…')));
    expect(menu.some((e) => e.kind === 'busy')).toBe(false);
    expect(menu.flatMap((e) => (e.kind === 'session' ? [e.blocked] : []))).toEqual([false]);
    const enabled = Object.fromEntries(menu.flatMap((e) => (e.kind === 'action' ? [[e.id, e.enabled]] : [])));
    expect(enabled).toMatchObject({ new: true, resume: true, fork: true });
  });

  it('names the running action in the dropdown and disables its session changes', () => {
    const s = stateOf(running, sessions, attached, busy('attach', 'Attaching to refactor…'));
    const menu = sessionMenu(s);
    expect(menu[0]).toEqual({ kind: 'busy', label: 'Attaching to refactor…' });
    expect(menu.filter((e) => e.kind === 'session').every((e) => e.kind === 'session' && e.blocked)).toBe(true);
    const enabled = Object.fromEntries(menu.flatMap((e) => (e.kind === 'action' ? [[e.id, e.enabled]] : [])));
    expect(enabled).toMatchObject({ new: false, resume: false, fork: false, rename: true, refresh: true, detach: true });
    expect(sessionLabel(s)).toMatchObject({ label: 'refactor', dot: 'connecting', title: expect.stringContaining('Attaching to refactor…') });
  });
});
