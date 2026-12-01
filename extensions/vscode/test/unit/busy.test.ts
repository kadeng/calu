// The busy indicator: the `ui.busy` reducer case, the pure helpers of shared/busy.ts and what
// the setup cards, the session dropdown and its button show while a slow action runs.
import { describe, expect, it } from 'vitest';
import { BusyTracker, busyText, changesSession, sessionChangeBusy } from '../../src/shared/busy';
import { BUSY_CARD, sessionLabel, sessionMenu, setupCards } from '../../src/shared/chatModel';
import { applyEvents, initialViewState, type ViewEvent, type ViewState } from '../../src/shared/viewState';

/** Build a state from events. */
function stateOf(...events: ViewEvent[]): ViewState {
  return applyEvents(initialViewState(), events);
}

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
  it('shows an action while its work runs and clears it after the outermost run, also on failure', async () => {
    const events: Record<string, unknown>[] = [];
    const tracker = new BusyTracker((e) => events.push(e.params));
    await tracker.run('connect', 'a', async () => {
      await tracker.run('connect', 'a', async () => undefined);
      tracker.say('connect', 'b');
    });
    expect(events).toEqual([{ id: 'connect', text: 'a' }, { id: 'connect', text: 'a' }, { id: 'connect', text: 'b' }, { id: 'connect' }]);
    events.length = 0;
    await expect(tracker.run('attach', 'x', async () => Promise.reject(new Error('no')))).rejects.toThrow('no');
    expect(events).toEqual([{ id: 'attach', text: 'x' }, { id: 'attach' }]);
    events.length = 0;
    tracker.say('attach', 'not running');
    expect(events).toEqual([]);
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
