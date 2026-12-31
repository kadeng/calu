// Remembered sessions (requirement 88, 45923e43:agent/records/notes/vscode-multi-root-design.md,
// "Remembered sessions"): the pure parts. The tests cover why a reattach failed, the text of
// the "reattach-failed" card, its buttons and when the chat counts as asking.
import { describe, expect, it } from 'vitest';
import { REATTACH_CARD, asksAboutSession, setupCards } from '../../src/shared/chatModel';
import { buildHints, reattachMessage, reattachProblem } from '../../src/shared/hints';
import { applyEvents, initialViewState, type ViewEvent, type ViewState } from '../../src/shared/viewState';

/** Build a state from events. */
function stateOf(...events: ViewEvent[]): ViewState {
  return applyEvents(initialViewState(), events);
}

const running: ViewEvent = { method: 'bridge.status', params: { status: 'running' } };
const base = { caluMissing: false, status: null, attached: false, noServer: false };
const gone = { session: 'refactor', problem: 'gone' as const, detail: 'no session matches' };

describe('reattachProblem', () => {
  it('counts a needed password as no failure, and names the other errors', () => {
    expect(reattachProblem(-32010)).toBeNull();
    expect(reattachProblem(-32011)).toBe('gone');
    expect(reattachProblem(-32013)).toBe('no-server');
    expect(reattachProblem(-32014)).toBe('refused');
    expect(reattachProblem(-32017)).toBe('database');
    expect(reattachProblem(-32018)).toBe('cancelled');
    expect(reattachProblem(undefined)).toBe('other');
  });
});

describe('reattachMessage', () => {
  it('names the session and the reason in one sentence', () => {
    expect(reattachMessage(gone)).toBe('The session refactor could not be attached again: it no longer runs, and calu could not resume its conversation.');
    expect(reattachMessage({ session: '1a2b3c4d', problem: 'other', detail: 'boom.' })).toBe('The session 1a2b3c4d could not be attached again: boom.');
  });

  it('says that Restart it needs a running server when none answered', () => {
    expect(reattachMessage({ session: 'x', problem: 'no-server', detail: '' })).toBe(
      'The session x could not be attached again: it no longer runs, and no calu server answered to resume it. Start the calu server, then choose Restart it.',
    );
  });
});

describe('buildHints with a remembered session that could not be attached again', () => {
  it('puts the "reattach-failed" hint in the place of "no-session"', () => {
    const hints = buildHints({ ...base, reattachFailed: gone });
    expect(hints.map((h) => h.id)).toEqual(['reattach-failed']);
    expect(hints[0]).toMatchObject({ action: 'reattach', actionLabel: 'Restart it', message: reattachMessage(gone) });
  });

  it('shows the server help card above it when no server answered', () => {
    const hints = buildHints({ ...base, noServer: true, reattachFailed: { ...gone, problem: 'no-server' } });
    expect(hints.map((h) => h.id)).toEqual(['no-server', 'reattach-failed']);
  });

  it('leaves it out while a session is attached or after the server stopped', () => {
    expect(buildHints({ ...base, attached: true, reattachFailed: gone })).toEqual([]);
    expect(buildHints({ ...base, serverStopped: true, reattachFailed: gone }).map((h) => h.id)).toEqual(['server-stopped']);
  });
});

describe('the "reattach-failed" card', () => {
  const asking = stateOf(running, { method: 'ui.hints', params: { hints: buildHints({ ...base, reattachFailed: gone }) } });

  it('offers Restart it, New session, the session list and Resume a stored conversation…', () => {
    const card = setupCards(asking).find((c) => c.id === REATTACH_CARD);
    expect(card).toMatchObject({ level: 'warning', sessionList: true, primary: { label: 'Restart it', message: { type: 'reattach' } } });
    expect(card?.secondary).toEqual([
      { label: 'New session', message: { type: 'newSession' } },
      { label: 'Resume a stored conversation…', message: { type: 'attach' } },
    ]);
    expect(asksAboutSession(asking)).toBe(true);
  });

  it('is left out, and the chat does not count as asking, while calu connects or a session request waits', () => {
    const connecting = stateOf(running, { method: 'ui.hints', params: { hints: buildHints({ ...base, reattachFailed: gone }) } }, {
      method: 'ui.busy',
      params: { id: 'attach', text: 'Attaching to the session again…' },
    });
    expect(setupCards(connecting).some((c) => c.id === REATTACH_CARD)).toBe(false);
    expect(asksAboutSession(connecting)).toBe(false);
    const starting = stateOf(running, { method: 'ui.hints', params: { hints: buildHints({ ...base, reattachFailed: gone }) } }, {
      method: 'ui.starting',
      params: { title: 'Resuming the session', slow: false },
    });
    expect(asksAboutSession(starting)).toBe(false);
  });

  it('does not count as asking without the hint or while the bridge does not run', () => {
    expect(asksAboutSession(stateOf(running))).toBe(false);
    expect(asksAboutSession(stateOf({ method: 'ui.hints', params: { hints: buildHints({ ...base, reattachFailed: gone }) } }))).toBe(false);
  });
});
