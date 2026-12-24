// The composer's text when another session comes into view: a resumed conversation runs in a
// new session and takes the unsent text along; every other session has a text of its own.
import { describe, expect, it } from 'vitest';
import { draftFollows, draftOwner } from '../../src/shared/drafts';
import { applyEvents, initialViewState, type ViewEvent, type ViewState } from '../../src/shared/viewState';
import { BROWSER, inPage, PAGE_TIMEOUT } from './webviewPage';

const running: ViewEvent = { method: 'bridge.status', params: { status: 'running' } };
const stopped: ViewEvent = { method: 'session.state', params: { state: 'stopped' } };
const lost: ViewEvent = { method: 'ui.link', params: { state: 'lost', message: 'gone', cause: 'unreachable' } };

/** The attach of session `id`, which holds `conversation` (null: the session does not know it yet). */
function attach(id: string, conversation: string | null): ViewEvent {
  return { method: 'ui.attached', params: { session_id: id, snapshot: { state: 'idle', workspace: '/w', conversation_id: conversation }, events: [] } };
}

/** The state after `events`, with the bridge running. */
function after(...events: ViewEvent[]): ViewState {
  return applyEvents(initialViewState(), [running, ...events]);
}

describe('whose text the composer holds', () => {
  it('goes along with the conversation, also from a session whose connection closed', () => {
    for (const before of [[attach('s1', 'C1'), stopped], [attach('s1', 'C1'), stopped, lost]]) {
      const from = draftOwner(after(...before));
      expect(from).toEqual({ key: 's1', conversation: 'C1' });
      expect(draftFollows(from, draftOwner(after(...before, attach('s2', 'C1'))), { s1: 'text' })).toBe(true);
      expect(draftFollows(from, draftOwner(after(...before, attach('s2', 'C2'))), { s1: 'text' })).toBe(false);
    }
  });

  it('stays with its session if the next one has a text already or its conversation is not known', () => {
    const from = draftOwner(after(attach('s1', 'C1')));
    expect(draftFollows(from, { key: 's2', conversation: 'C1' }, { s2: 'other' })).toBe(false);
    // A new session that does not know its conversation yet does not inherit the one before.
    const fresh = draftOwner(after(attach('s1', 'C1'), attach('s2', null)));
    expect(fresh).toEqual({ key: 's2', conversation: null });
    expect(draftFollows(from, fresh, {})).toBe(false);
    expect(draftFollows({ key: 's1', conversation: null }, fresh, {})).toBe(false);
  });
});

describe.skipIf(!BROWSER)('the composer when a conversation is resumed', () => {
  it('keeps the draft in the resumed session, and gives another conversation its own', { timeout: PAGE_TIMEOUT }, async () => {
    const event = (e: ViewEvent): unknown => ({ type: 'event', event: e });
    const seen = await inPage(
      `await import('./webview/main');
      const box = () => document.querySelector('textarea');
      const type = (text) => { box().value = text; box().dispatchEvent(new InputEvent('input', { bubbles: true })); };
      const out = [];
      send(input.start); await frame();
      type('draft before resume');
      for (const message of input.then) { send(message); await frame(); out.push(box().value); }
      return out;`,
      {
        start: { type: 'reset', state: after(attach('s1', 'C1')) },
        then: [
          event(stopped),
          event(lost),
          // The extension sends the whole state after an attach, the pane the event or the state.
          { type: 'reset', state: after(attach('s1', 'C1'), stopped, lost, attach('s2', 'C1')) },
          event(attach('s3', 'C1')),
          event(attach('s4', 'C2')),
          event(attach('s1', 'C9')),
          event(attach('s3', 'C1')),
        ],
      },
    );
    const draft = 'draft before resume';
    // s4 is another conversation; s1's text moved on, so s1 is empty; s3 has kept it.
    expect(seen).toEqual([draft, draft, draft, draft, '', '', draft]);
  });
});
