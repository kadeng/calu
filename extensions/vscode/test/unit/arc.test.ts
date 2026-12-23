import { describe, expect, it } from 'vitest';
import { MAX_LINE, memberDetail, messageParts, parseArcToHost, type ArcMessageRow } from '../../src/shared/arc';
import { BROWSER, PAGE_TIMEOUT, inPage } from './webviewPage';

const at = '2026-12-04T10:02:00+00:00';
const time = (): string => '10:02';

/**
 * Build a message row from the member "frontend" with a fixed id and time.
 *
 * @param kind The message's kind; a direct message (`msg`) goes to "backend", any other kind has
 *   no recipient.
 * @param sender Whether an agent or a person sent it.
 * @param text The message's text.
 * @returns The row.
 */
function message(kind: ArcMessageRow['kind'], sender: ArcMessageRow['sender'], text: string): ArcMessageRow {
  return { id: 1, at, nick: 'frontend', sender, kind, text, to: kind === 'msg' ? 'backend' : '' };
}

describe('parseArcToHost', () => {
  it('takes the three shapes of the view', () => {
    expect(parseArcToHost({ type: 'ready' })).toEqual({ type: 'ready' });
    expect(parseArcToHost({ type: 'channel', channel: '#dev' })).toEqual({ type: 'channel', channel: '#dev' });
    expect(parseArcToHost({ type: 'line', channel: '#dev', line: 'hi' })).toEqual({ type: 'line', channel: '#dev', line: 'hi' });
  });

  it('drops anything else, and a line that is too long', () => {
    for (const raw of [null, 'line', {}, { type: 'line', line: 'hi' }, { type: 'line', channel: 1, line: 'x' }, { type: 'channel' }, { type: 'run' }]) {
      expect(parseArcToHost(raw)).toBeUndefined();
    }
    expect(parseArcToHost({ type: 'line', channel: '', line: 'x'.repeat(MAX_LINE + 1) })).toBeUndefined();
  });
});

describe('messageParts', () => {
  it('shows a said line with the nick in brackets and its text as it is', () => {
    expect(messageParts(message('say', 'agent', '<img src=x> pushed'), time)).toEqual({
      time: '10:02',
      nick: '<frontend>',
      text: '<img src=x> pushed',
      classes: ['agent'],
    });
  });

  it('shows a line in the third person and an event after a star', () => {
    expect(messageParts(message('me', 'user', 'waves'), time)).toEqual({
      time: '10:02',
      nick: '',
      text: '* frontend waves',
      classes: ['person', 'me'],
    });
    expect(messageParts(message('join', 'agent', 'joined'), time)).toEqual({
      time: '10:02',
      nick: '',
      text: '* frontend joined',
      classes: ['agent', 'event'],
    });
  });

  it('shows a direct message with its recipient, marked as direct', () => {
    expect(messageParts(message('msg', 'agent', 'rebase first'), time)).toEqual({
      time: '10:02',
      nick: '<frontend → backend>',
      text: 'rebase first',
      classes: ['agent', 'direct'],
    });
  });
});

describe('memberDetail', () => {
  it('says where an agent is and when it wakes; nothing for a person', () => {
    expect(memberDetail({ nick: 'b', kind: 'agent', state: 'idle', where: 'calu on box', wake: 'mention' })).toBe('calu on box · wake mention');
    expect(memberDetail({ nick: 'b', kind: 'agent', state: 'not running', where: '', wake: 'all' })).toBe('wake all');
    expect(memberDetail({ nick: 'k', kind: 'user', state: 'you', where: '', wake: 'off' })).toBe('');
  });
});

describe.skipIf(!BROWSER)('the ARC view while ARC is switched off', () => {
  it('keeps the answer to a line, and says that ARC is off until it is on again', { timeout: PAGE_TIMEOUT }, async () => {
    const snapshot = { enabled: false, user: 'kim', channel: '#dev', topic: 'the build', channels: [], messages: [], members: [] };
    const seen = await inPage(
      `await import('./webview/arc/main');
      const look = () => [...document.querySelectorAll('.arc-chat [role=status]')].filter((node) => !node.hidden).map((node) => node.textContent);
      send({ type: 'snapshot', snapshot: input });
      const off = look();
      send({ type: 'answer', text: '#dev  2 members', error: false, toLine: true });
      send({ type: 'snapshot', snapshot: input });
      const answered = look();
      send({ type: 'snapshot', snapshot: { ...input, enabled: true } });
      return { off, answered, on: look() };`,
      snapshot,
    );
    const notice = 'ARC is switched off (the setting arc.enabled): channels can be read, not written.';
    expect(seen).toEqual({ off: ['', notice], answered: ['#dev  2 members', notice], on: ['#dev  2 members'] });
  });
});
