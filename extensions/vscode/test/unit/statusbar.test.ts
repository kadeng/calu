// The status bar (/statusbar): the pure helpers of shared/statusbar.ts, its place in the view
// state, the slash command and the message the toggle button posts.
import { describe, expect, it } from 'vitest';
import { parseWebviewMessage } from '../../src/shared/messages';
import { resolveSlash } from '../../src/shared/slashCommands';
import {
  STATUSBAR_OFF,
  ageText,
  describeStatusbar,
  intervalText,
  statusbarLine,
  statusbarOf,
  statusbarTitle,
  toggleCommand,
  type StatusbarView,
} from '../../src/shared/statusbar';
import { applyEvent, initialViewState, type ViewEvent } from '../../src/shared/viewState';

const ev = (method: string, params: Record<string, unknown>): ViewEvent => ({ method, params });

const ON: StatusbarView = { enabled: true, every: 5, everySeconds: null, instructions: 'name the file', text: 'Fixing the parser.', at: '2026-12-01T10:00:00Z', lines: 6 };

describe('the helpers', () => {
  it('read the protocol shape and fall back to "off" for a wrong one', () => {
    expect(statusbarOf({})).toEqual(STATUSBAR_OFF);
    expect(statusbarOf({ enabled: true, every: null, every_seconds: 120, instructions: 'x', text: 't', at: '2026-12-01T10:00:00Z', lines: 3 })).toEqual({
      enabled: true,
      every: null,
      everySeconds: 120,
      instructions: 'x',
      text: 't',
      at: '2026-12-01T10:00:00Z',
      lines: 3,
    });
    expect(statusbarOf({ enabled: 'yes', every: -1, every_seconds: 'x', instructions: 3, text: null, at: '', lines: 'many' })).toEqual(STATUSBAR_OFF);
  });

  it('take whole lines up to 20, and the default of 6 for a number that is not positive', () => {
    expect(statusbarOf({ lines: 0 }).lines).toBe(6);
    expect(statusbarOf({ lines: 2.7 }).lines).toBe(2);
    expect(statusbarOf({ lines: 500 }).lines).toBe(20);
  });

  it('say the interval as interactions, minutes or seconds', () => {
    expect(intervalText(ON)).toBe('every 5 interactions');
    expect(intervalText({ ...ON, every: null, everySeconds: 120 })).toBe('every 2 min');
    expect(intervalText({ ...ON, every: null, everySeconds: 45 })).toBe('every 45 s');
    expect(describeStatusbar(ON)).toBe('Status bar on, every 5 interactions: name the file.');
    expect(describeStatusbar({ ...ON, instructions: '' })).toBe('Status bar on, every 5 interactions.');
    expect(describeStatusbar({ ...ON, instructions: 'Name the file.' })).toBe(
      'Status bar on, every 5 interactions: Name the file.',
    );
    expect(describeStatusbar(STATUSBAR_OFF)).toBe('Status bar off.');
  });

  it('let the toggle switch it off while on and on while off', () => {
    expect(toggleCommand(ON)).toBe('off');
    expect(toggleCommand(STATUSBAR_OFF)).toBe('on');
    expect(statusbarTitle(ON)).toContain('switch it off');
    expect(statusbarTitle(STATUSBAR_OFF)).toContain('/statusbar');
  });

  it('show a line only while on and with a text, with its age', () => {
    const now = Date.parse('2026-12-01T10:03:30Z');
    expect(statusbarLine(ON, now)).toEqual({ text: 'Fixing the parser.', age: '3 min ago' });
    expect(statusbarLine({ ...ON, enabled: false }, now)).toBeNull();
    expect(statusbarLine({ ...ON, text: '' }, now)).toBeNull();
    expect(statusbarLine({ ...ON, at: null }, now)).toEqual({ text: 'Fixing the parser.', age: '' });
    expect(ageText('2026-12-01T10:03:25Z', now)).toBe('just now');
    expect(ageText('2026-12-01T10:03:00Z', now)).toBe('30 s ago');
    expect(ageText('2026-12-01T07:00:00Z', now)).toBe('3 h ago');
    expect(ageText('not a time', now)).toBe('');
  });
});

describe('the view state', () => {
  it('takes the status bar from the snapshot and each statusbar.update, not from the replayed history', () => {
    const attached = applyEvent(
      initialViewState(),
      ev('ui.attached', {
        session_id: 's1',
        snapshot: { state: 'idle', workspace: '/w', statusbar: { enabled: true, every: 5, text: 'Now', at: '2026-12-01T10:00:00Z' } },
        events: [{ method: 'statusbar.update', params: { enabled: false } }],
      }),
    );
    expect(attached.statusbar.enabled).toBe(true);
    expect(attached.statusbar.text).toBe('Now');
    const next = applyEvent(attached, ev('statusbar.update', { enabled: true, every: 5, text: 'Later', at: '2026-12-01T10:05:00Z' }));
    expect(next.statusbar.text).toBe('Later');
    const off = applyEvent(next, ev('statusbar.update', { enabled: false, every: 5, text: 'Later' }));
    expect(off.statusbar.enabled).toBe(false);
    expect(initialViewState().statusbar).toEqual(STATUSBAR_OFF);
  });
});

describe('the command and the message', () => {
  it('passes the text after /statusbar to the session, and needs an attached session', () => {
    expect(resolveSlash('/statusbar 2m name the file', 's1')).toEqual({ kind: 'message', message: { type: 'setStatusbar', command: '2m name the file' } });
    expect(resolveSlash('/statusbar off', 's1')).toEqual({ kind: 'message', message: { type: 'setStatusbar', command: 'off' } });
    expect(resolveSlash('/statusbar', 's1')).toEqual({ kind: 'message', message: { type: 'setStatusbar', command: '' } });
    expect(resolveSlash('/statusbar on', null)).toEqual({ kind: 'error', text: '/statusbar needs an attached session.' });
  });

  it('accepts setStatusbar with a string command of bounded length', () => {
    expect(parseWebviewMessage({ type: 'setStatusbar', command: ' on ' })).toEqual({ type: 'setStatusbar', command: 'on' });
    expect(parseWebviewMessage({ type: 'setStatusbar', command: '' })).toEqual({ type: 'setStatusbar', command: '' });
    expect(parseWebviewMessage({ type: 'setStatusbar', command: 5 })).toBeUndefined();
    expect(parseWebviewMessage({ type: 'setStatusbar', command: 'x'.repeat(4001) })).toBeUndefined();
  });
});
