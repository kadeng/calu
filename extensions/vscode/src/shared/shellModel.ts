/**
 * The decisions of the shell of the view `calu.chat` (`webview/shell.ts`, requirement 85,
 * agent/records/notes/vscode-multi-root-design.md, sections 2b and 3): what each frame keeps
 * of the shell's saved state, how a key event is copied to the shell's document, what the tab
 * strip shows, and which of VSCode's theme properties are copied into a frame.
 *
 *     frame setState(s)  ── withPaneState ──► shell's vscode.setState({panes: {key: s, ...}})
 *     frame getState()   ── paneState     ──► s
 *     frame keydown (not handled by the chat) ── keyEventInit ──► new parent.KeyboardEvent
 *     host panes {tabs, inView, pinned} ── stripView ──► the strip's buttons
 *     shell <html> style ── themeProperties ──► style.setProperty in each frame
 *
 * Pure: no `vscode` import, no DOM, no I/O.
 */

import { stripShown, type FolderTab } from './folderTabs';

/** What the shell saves with `vscode.setState`: one saved state per pane, by pane key. */
export interface ShellState {
  panes: Record<string, unknown>;
}

/**
 * Read the shell's saved state defensively (an older version saved the chat's own state).
 *
 * @param saved What `vscode.getState()` returned.
 * @returns The state; `{panes: {}}` for anything that is not of this shape.
 */
export function shellState(saved: unknown): ShellState {
  const panes = (saved as { panes?: unknown } | undefined)?.panes;
  if (!panes || typeof panes !== 'object' || Array.isArray(panes)) return { panes: Object.create(null) as Record<string, unknown> };
  return { panes: Object.assign(Object.create(null) as Record<string, unknown>, panes) };
}

/**
 * Return the saved state of one pane.
 *
 * @param state The shell's state.
 * @param key The pane's key.
 * @returns What the pane's chat saved last, or `undefined` if it saved nothing.
 */
export function paneState(state: ShellState, key: string): unknown {
  return Object.hasOwn(state.panes, key) ? state.panes[key] : undefined;
}

/**
 * Replace the saved state of one pane.
 *
 * @param state The shell's state; not changed.
 * @param key The pane's key.
 * @param value What the pane's chat saves.
 * @returns A new state with `value` for `key` and the other panes as they were.
 */
export function withPaneState(state: ShellState, key: string, value: unknown): ShellState {
  const panes = Object.assign(Object.create(null) as Record<string, unknown>, state.panes);
  panes[key] = value;
  return { panes };
}

/**
 * Drop the saved states of panes that no longer exist.
 *
 * @param state The shell's state; not changed.
 * @param keys The keys of the panes now.
 * @returns The same object if nothing is dropped, else a new state with only those keys.
 */
export function keepPanes(state: ShellState, keys: readonly string[]): ShellState {
  const stale = Object.keys(state.panes).filter((k) => !keys.includes(k));
  if (stale.length === 0) return state;
  const panes = Object.create(null) as Record<string, unknown>;
  for (const k of Object.keys(state.panes)) if (keys.includes(k)) panes[k] = state.panes[k];
  return { panes };
}

/** The members of a key event that the copy keeps. */
export interface KeyLike {
  key: string;
  code: string;
  keyCode: number;
  which: number;
  location: number;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  metaKey: boolean;
  repeat: boolean;
  defaultPrevented: boolean;
}

/** The init dictionary of the copied event; `keyCode` and `which` are read by Chromium. */
export interface KeyCopyInit {
  key: string;
  code: string;
  keyCode: number;
  which: number;
  location: number;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  metaKey: boolean;
  repeat: boolean;
  bubbles: true;
  cancelable: true;
}

/**
 * Decide whether a frame's key event goes to the shell's document, and with which members
 * (design section 2b: VSCode reads key bindings from the webview's own document only).
 *
 * @param event A keydown or keyup event of a frame, after the chat's own handlers ran.
 * @returns The init of the copy, or `undefined` if the chat handled the event
 *   (`defaultPrevented`), so that its own shortcuts are not done twice.
 */
export function keyEventInit(event: KeyLike): KeyCopyInit | undefined {
  if (event.defaultPrevented) return undefined;
  return {
    key: event.key,
    code: event.code,
    keyCode: event.keyCode,
    which: event.which,
    location: event.location,
    ctrlKey: event.ctrlKey,
    shiftKey: event.shiftKey,
    altKey: event.altKey,
    metaKey: event.metaKey,
    repeat: event.repeat,
    bubbles: true,
    cancelable: true,
  };
}

/**
 * Tell whether VSCode does a key's work itself in a webview and keeps the browser from doing
 * it: select all, copy, cut, paste (also shift+insert), undo, redo, find, save and print.
 * VSCode cancels these keys in the webview's own document and runs an edit command on that
 * document instead. A frame must cancel them too, or its browser default would do the work a
 * second time (design section 2b; the shell passes the edit command into the frame in view).
 *
 * @param event A keydown event.
 * @returns True for ctrl or cmd, without alt, with one of a, c, x, v, z, y, f, s, p in either
 *   case, and for shift+insert.
 */
export function hostHandlesKey(event: Pick<KeyLike, 'key' | 'ctrlKey' | 'metaKey' | 'altKey' | 'shiftKey'>): boolean {
  if (event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey && event.key === 'Insert') return true;
  if (!(event.ctrlKey || event.metaKey) || event.altKey) return false;
  return ['a', 'c', 'x', 'v', 'z', 'y', 'f', 's', 'p'].includes(event.key.toLowerCase());
}

/** One button of the strip. */
export interface StripTab {
  /** The pane's key, sent with `showPane` on a click. */
  key: string;
  /** The visible text. */
  text: string;
  /** The tooltip: the folder's path, and that the session needs the user. */
  title: string;
  /** The accessible label (`FolderTab.label`). */
  label: string;
  /** True for the pane in view (`aria-current`). */
  current: boolean;
  /** True while the folder's session needs the user (the tab blinks). */
  attention: boolean;
}

/** What the strip shows. */
export interface StripView {
  /** False with fewer than two panes: no strip at all. */
  shown: boolean;
  tabs: StripTab[];
  /** The pin button. */
  pin: { pressed: boolean; label: string };
}

/**
 * Build what the strip shows from the host's `panes` message.
 *
 * @param tabs The panes' tabs, in order.
 * @param pinned True while the pane in view is pinned.
 * @returns `shown` from `stripShown`; one button per tab; the pin's state and label ("Keep
 *   this chat in view" while off, "Follow the active editor" while on).
 */
export function stripView(tabs: readonly FolderTab[], pinned: boolean): StripView {
  return {
    shown: stripShown(tabs.length),
    tabs: tabs.map((t) => ({
      key: t.uri,
      text: t.text,
      title: t.waiting > 0 ? `${t.path}\nNeeds you: ${t.waiting} waiting` : t.path,
      label: t.label,
      current: t.inView,
      attention: t.waiting > 0,
    })),
    pin: { pressed: pinned, label: pinned ? 'Follow the active editor' : 'Keep this chat in view' },
  };
}

/** The part of `CSSStyleDeclaration` that `themeProperties` reads. */
export interface StyleLike {
  readonly length: number;
  item(index: number): string;
  getPropertyValue(name: string): string;
}

/**
 * List the custom properties of a style (VSCode's `--vscode-*` colours and fonts on the
 * shell's `<html>`), to copy into a frame with `style.setProperty`.
 *
 * @param style The shell's `document.documentElement.style`.
 * @returns `[name, value]` for every property whose name starts with "--", in order.
 */
export function themeProperties(style: StyleLike): [string, string][] {
  const out: [string, string][] = [];
  for (let i = 0; i < style.length; i++) {
    const name = style.item(i);
    if (name.startsWith('--')) out.push([name, style.getPropertyValue(name)]);
  }
  return out;
}

/**
 * Find the custom properties a frame has that the shell no longer has (a theme change can
 * drop some).
 *
 * @param frame The names the frame has now.
 * @param shell The names `themeProperties` returned for the shell.
 * @returns The names to remove from the frame, in the order of `frame`.
 */
export function staleProperties(frame: readonly string[], shell: readonly string[]): string[] {
  const keep = new Set(shell);
  return frame.filter((name) => name.startsWith('--') && !keep.has(name));
}
