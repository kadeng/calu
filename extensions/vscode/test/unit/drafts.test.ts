// The composer's text when another session comes into view: a resumed conversation runs in a
// new session and takes the unsent text along; every other session has a text of its own.
// More tests check that attached images are not lost, that a subagent's question does not change
// the tab while the user writes, and that a high menu leaves its button free. The tests of the
// page run in a headless browser (`inPage`) and are skipped without one.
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

describe.skipIf(!BROWSER)('typing while a new session starts', () => {
  it('goes to the new session, and Enter sends nothing to the old one', { timeout: PAGE_TIMEOUT }, async () => {
    const event = (e: ViewEvent): unknown => ({ type: 'event', event: e });
    const starting: ViewEvent = { method: 'ui.starting', params: { title: 'Starting a session', slow: false } };
    const seen = (await inPage(
      `await import('./webview/main');
      const box = () => document.querySelector('textarea');
      const type = (text) => { box().value = text; box().dispatchEvent(new InputEvent('input', { bubbles: true })); };
      const enter = () => box().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
      send(input.start); await frame();
      type('for the old one');
      send(input.starting); await frame();
      const out = [box().value];
      type('for the new one'); enter(); await frame();
      out.push(box().value);
      send(input.attached); await frame();
      out.push(box().value);
      enter(); await frame();
      send(input.back); await frame();
      out.push(box().value);
      return { out, sent: posted.filter((m) => m.type === 'send').map((m) => m.text) };`,
      {
        start: { type: 'reset', state: after(attach('s1', 'C1')) },
        starting: event(starting),
        attached: { type: 'reset', state: after(attach('s1', 'C1'), starting, attach('s2', null)) },
        back: event(attach('s1', 'C1')),
      },
    )) as { out: string[]; sent: string[] };
    expect(seen.out).toEqual(['for the old one', 'for the new one', 'for the new one', '']);
    expect(seen.sent).toEqual(['for the new one']);
  });
});

/** Page code: `drop()` attaches an image, `images()` counts the thumbnails, `enter()` presses Enter. */
const IMAGES = `
  await import('./webview/main');
  const box = () => document.querySelector('textarea');
  const enter = async () => { box().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })); await frame(); };
  const images = () => document.querySelectorAll('.thumb').length;
  const drop = async () => {
    const data = new DataTransfer();
    data.items.add(new File([new Uint8Array([1, 2, 3])], 'a.png', { type: 'image/png' }));
    document.querySelector('.composer').dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: data }));
    for (let i = 0; i < 20 && images() === 0; i++) await frame();
  };
  const sent = () => posted.filter((m) => m.type === 'send').map((m) => [m.to, m.text, m.images.length]);
  send(input.start); await frame();`;

describe.skipIf(!BROWSER)('the images of a message', () => {
  it('stay in the composer while a session starts, and go to the new session', { timeout: PAGE_TIMEOUT }, async () => {
    const starting: ViewEvent = { method: 'ui.starting', params: { title: 'Starting a session', slow: false } };
    const seen = await inPage(
      `${IMAGES}
      await drop();
      send(input.starting); await frame();
      await enter();
      const out = [images(), sent()];
      send(input.attached); await frame();
      out.push(images());
      await enter();
      return [...out, images(), sent()];`,
      {
        start: { type: 'reset', state: after(attach('s1', 'C1')) },
        starting: { type: 'event', event: starting },
        attached: { type: 'reset', state: after(attach('s1', 'C1'), starting, attach('s2', null)) },
      },
    );
    expect(seen).toEqual([1, [], 1, 0, [['main', '', 1]]]);
  });

  it('are not dropped on the way to a subagent: nothing is sent until they are removed', { timeout: PAGE_TIMEOUT }, async () => {
    const agents: ViewEvent = { method: 'agents.update', params: { agents: [{ agent_id: 'a1', description: 'Job', background: true, status: 'running' }] } };
    const seen = await inPage(
      `${IMAGES}
      await drop();
      document.querySelector('[role="tab"][data-tab="a1"]').click(); await frame();
      box().value = 'look'; box().dispatchEvent(new InputEvent('input', { bubbles: true }));
      await enter();
      const out = [images(), box().value, document.querySelector('.hint').textContent, sent()];
      document.querySelector('[data-action="removeImage"]').click(); await frame();
      await enter();
      return [...out, box().value, sent()];`,
      { start: { type: 'reset', state: after(attach('s1', 'C1'), agents) } },
    );
    expect(seen).toEqual([1, 'look', 'Images can only be sent to the main agent. Remove them, or switch to Main.', [], '', [['a1', 'look', 0]]]);
  });
});

describe.skipIf(!BROWSER)('a step of a subagent that asks while the user writes', () => {
  it('leaves the tab while the composer has the keyboard, and comes into view when it has not', { timeout: PAGE_TIMEOUT }, async () => {
    const ask = (n: number): ViewEvent => ({ method: 'escalation.request', params: { escalation_id: `e${n}`, agent_id: 'a1', tool_name: 'Bash', tool_input: { command: 'make' }, reason: 'why', rendered: '' } });
    const agent: ViewEvent = { method: 'agent.update', params: { agent_id: 'a1', description: 'Job', status: 'running' } };
    const first = after(attach('s1', 'C1'), agent, ask(1));
    const second = applyEvents(first, [ask(2)]);
    expect(first.focus?.tab).toBe('a1');
    const tabs = await inPage(
      `await import('./webview/main');
      const box = () => document.querySelector('textarea');
      const tab = () => document.querySelector('[role="tab"][aria-selected="true"]')?.dataset.tab;
      send(input.start); await frame();
      box().focus(); box().value = 'half a sen'; box().dispatchEvent(new InputEvent('input', { bubbles: true }));
      send(input.first); await frame();
      const out = [tab(), box().value, box().disabled];
      box().value = ''; box().dispatchEvent(new InputEvent('input', { bubbles: true }));
      send(input.second); await frame();
      out.push(tab());
      box().blur();
      send(input.third); await frame();
      return [...out, tab()];`,
      { start: { type: 'reset', state: after(attach('s1', 'C1'), agent) }, first: { type: 'event', event: ask(1) }, second: { type: 'event', event: ask(2) }, third: { type: 'event', event: ask(3) } },
    );
    expect(second.focus?.seq).toBeGreaterThan(first.focus?.seq ?? 0);
    expect(tabs).toEqual(['main', 'half a sen', false, 'main', 'a1']);
  });
});

describe.skipIf(!BROWSER)('a menu that is higher than the room below its button', () => {
  it('scrolls and leaves the button free, so that a double click chooses nothing', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `const { openPopup } = await import('./webview/popup');
      const style = document.createElement('style');
      style.textContent = '.popup { position: fixed; overflow-y: auto; } .popup button { display: block; height: 40px; }';
      document.head.append(style);
      const out = [];
      for (const top of [20, Math.round(innerHeight / 2), innerHeight - 40]) {
        const button = document.createElement('button');
        button.style.cssText = 'position: fixed; left: 10px; height: 20px; width: 80px; top: ' + top + 'px';
        document.body.append(button);
        const menu = document.createElement('div');
        for (let i = 0; i < 60; i++) menu.append(document.createElement('button'));
        openPopup('menu', menu, { anchor: button });
        const box = document.querySelector('.popup').getBoundingClientRect();
        const at = button.getBoundingClientRect();
        out.push([box.bottom <= at.top || box.top >= at.bottom, box.top >= 0 && box.bottom <= innerHeight, box.height > 100]);
      }
      return out;`,
    );
    expect(seen).toEqual([[true, true, true], [true, true, true], [true, true, true]]);
  });
});
