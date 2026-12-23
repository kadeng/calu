// The shell of the view calu.chat (requirement 85): its pure decisions in `shared/shellModel.ts`.
import { describe, expect, it } from 'vitest';
import type { FolderTab } from '../../src/shared/folderTabs';
import {
  keepPanes,
  keyEventInit,
  keyRoute,
  paneState,
  shellState,
  staleProperties,
  stripView,
  themeProperties,
  withPaneState,
  type KeyLike,
} from '../../src/shared/shellModel';

describe('per-pane saved state', () => {
  it('keeps one saved state per pane and leaves the others alone', () => {
    let state = shellState(undefined);
    state = withPaneState(state, 'a', { ui: { tab: 'main' } });
    state = withPaneState(state, 'b', { ui: { tab: 'x' } });
    expect(paneState(state, 'a')).toEqual({ ui: { tab: 'main' } });
    expect(paneState(state, 'b')).toEqual({ ui: { tab: 'x' } });
    expect(paneState(state, 'c')).toBeUndefined();
  });

  it("treats an older chat's own saved state and keys such as __proto__ as data", () => {
    expect(shellState({ ui: { tab: 'main' } })).toEqual({ panes: {} });
    const state = withPaneState(shellState(null), '__proto__', 1);
    expect(paneState(state, '__proto__')).toBe(1);
    expect(paneState(shellState({}), 'toString')).toBeUndefined();
  });

  it('drops the saved states of removed panes', () => {
    const state = withPaneState(withPaneState(shellState(undefined), 'a', 1), 'b', 2);
    expect(Object.keys(keepPanes(state, ['b']).panes)).toEqual(['b']);
    expect(keepPanes(state, ['a', 'b'])).toBe(state);
  });
});

describe('keyEventInit', () => {
  const ctrlShiftP: KeyLike = {
    key: 'P',
    code: 'KeyP',
    keyCode: 80,
    which: 80,
    location: 0,
    ctrlKey: true,
    shiftKey: true,
    altKey: false,
    metaKey: false,
    repeat: false,
    defaultPrevented: false,
  };

  it('copies the key, its codes, location, modifiers and repeat into a bubbling event', () => {
    expect(keyEventInit(ctrlShiftP)).toEqual({
      key: 'P',
      code: 'KeyP',
      keyCode: 80,
      which: 80,
      location: 0,
      ctrlKey: true,
      shiftKey: true,
      altKey: false,
      metaKey: false,
      repeat: false,
      bubbles: true,
      cancelable: true,
    });
  });

  it('passes on nothing the chat already handled', () => {
    expect(keyEventInit({ ...ctrlShiftP, defaultPrevented: true })).toBeUndefined();
  });
});

describe('keyRoute', () => {
  /** A press of `k` with Ctrl and no other modifier, unless `over` changes the modifiers. */
  const key = (k: string, over: Partial<KeyLike> = {}) => ({ key: k, ctrlKey: true, metaKey: false, altKey: false, shiftKey: false, ...over });

  it('leaves the editing keys to the frame: select all, copy, cut, paste, undo, redo', () => {
    for (const k of ['a', 'c', 'x', 'v', 'z', 'y', 'A', 'V']) expect(keyRoute(key(k))).toBe('frame');
    expect(keyRoute(key('v', { ctrlKey: false, metaKey: true }))).toBe('frame');
    expect(keyRoute(key('z', { shiftKey: true }))).toBe('frame');
    expect(keyRoute(key('Insert', { ctrlKey: false, shiftKey: true }))).toBe('frame');
    expect(keyRoute(key('Insert'))).toBe('frame');
    expect(keyRoute(key('Delete', { ctrlKey: false, shiftKey: true }))).toBe('frame');
  });

  it('gives find, save and print to the host alone, with shift too (the command palette)', () => {
    for (const k of ['f', 's', 'p', 'F']) expect(keyRoute(key(k))).toBe('host');
    expect(keyRoute(key('P', { shiftKey: true }))).toBe('host');
  });

  it('passes every other key on and keeps the frame default: letters, other shortcuts, alt combinations', () => {
    expect(keyRoute(key('a', { ctrlKey: false }))).toBe('both');
    expect(keyRoute(key('k'))).toBe('both');
    expect(keyRoute(key('c', { altKey: true }))).toBe('both');
    expect(keyRoute(key('Insert', { ctrlKey: false }))).toBe('both');
    expect(keyRoute(key('Delete', { ctrlKey: false }))).toBe('both');
    expect(keyRoute(key('Enter'))).toBe('both');
  });
});

describe('stripView', () => {
  const tab = (uri: string, over: Partial<FolderTab> = {}): FolderTab => ({
    uri,
    text: uri,
    path: `/w/${uri}`,
    inView: false,
    waiting: 0,
    asks: false,
    label: uri,
    ...over,
  });

  it('shows no strip with one pane', () => {
    expect(stripView([tab('a', { inView: true })], false).shown).toBe(false);
  });

  it('marks the pane in view, blinks the panes that need the user, and names the pin by what it does', () => {
    const view = stripView([tab('a', { inView: true }), tab('b', { waiting: 2, label: 'b, needs you (2 waiting)' })], true);
    expect(view.shown).toBe(true);
    expect(view.tabs).toEqual([
      { key: 'a', text: 'a', title: '/w/a', label: 'a', current: true, attention: false },
      { key: 'b', text: 'b', title: '/w/b\nNeeds you: 2 waiting', label: 'b, needs you (2 waiting)', current: false, attention: true },
    ]);
    expect(view.pin).toEqual({ pressed: true, label: 'Follow the active editor' });
    expect(stripView([tab('a'), tab('b')], false).pin).toEqual({ pressed: false, label: 'Keep this chat in view' });
  });

  it('blinks a tab that asks about its remembered session and says so in its tooltip (requirement 88)', () => {
    const label = 'b, needs you: the session could not be attached again';
    const view = stripView([tab('a', { inView: true }), tab('b', { asks: true, label })], false);
    expect(view.tabs[1]).toEqual({
      key: 'b',
      text: 'b',
      title: '/w/b\nNeeds you: the session could not be attached again',
      label,
      current: false,
      attention: true,
    });
  });
});

describe('theme copy', () => {
  it("lists only the custom properties of the shell's style", () => {
    const names = ['--vscode-foreground', 'color', '--vscode-font-family'];
    const values: Record<string, string> = { '--vscode-foreground': '#ccc', color: 'red', '--vscode-font-family': 'sans' };
    const style = { length: names.length, item: (i: number) => names[i], getPropertyValue: (n: string) => values[n] };
    expect(themeProperties(style)).toEqual([
      ['--vscode-foreground', '#ccc'],
      ['--vscode-font-family', 'sans'],
    ]);
  });

  it('names the custom properties a frame has that the shell dropped', () => {
    expect(staleProperties(['--a', '--b', 'color'], ['--a'])).toEqual(['--b']);
  });
});
