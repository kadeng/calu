/**
 * This module holds the decisions of the shell of the view `calu.chat` (`webview/shell.ts`,
 * requirement 85,
 * 45923e43:agent/records/notes/vscode-multi-root-design.md, sections 2b and 3). They say
 * what each frame keeps of the shell's saved state, how a key event is copied to the shell's
 * document, what the tab strip shows, and which of VSCode's theme properties are copied into a
 * frame.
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

/** The tooltip's second line on a tab with `FolderTab.asks` (requirement 88). */
const ASKS_TITLE = 'Needs you: the session could not be attached again';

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
 * Say who does the work of a key pressed in a frame.
 *
 *     "frame"  an editing key: select all, copy, cut, paste, undo, redo. The browser does it
 *              in the frame, on the chat's text area or selection. It is not passed on:
 *              VSCode would run its own edit command on the shell's document, which holds
 *              the tab strip and not the chat.
 *     "host"   find, save, print: VSCode's work. The key is cancelled in the frame, as
 *              VSCode cancels it in a webview's own document, and passed on.
 *     "both"   every other key: passed on, and the frame keeps its own default.
 *
 * @param event A keydown or keyup event.
 * @returns "frame" for ctrl or cmd, without alt, with a, c, x, v, z or y in either case, and
 *   for shift+insert, ctrl+insert or cmd+insert, and for shift+delete without ctrl or cmd;
 *   "host" for ctrl or cmd, without alt,
 *   with f, s or p, with or without shift (so also ctrl+shift+p); "both" otherwise.
 */
export function keyRoute(event: Pick<KeyLike, 'key' | 'ctrlKey' | 'metaKey' | 'altKey' | 'shiftKey'>): 'frame' | 'host' | 'both' {
  const command = event.ctrlKey || event.metaKey;
  if (!event.altKey) {
    if (event.key === 'Insert' && (event.shiftKey || command)) return 'frame';
    if (event.key === 'Delete' && event.shiftKey && !command) return 'frame';
  }
  if (!command || event.altKey) return 'both';
  const key = event.key.toLowerCase();
  if (['a', 'c', 'x', 'v', 'z', 'y'].includes(key)) return 'frame';
  return ['f', 's', 'p'].includes(key) ? 'host' : 'both';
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
  /**
   * True while the folder's session needs the user, or its chat asks what to do with a
   * remembered session (`FolderTab.asks`): the tab blinks.
   */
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
 *   this chat in view" while off, "Follow the active editor" while on). A tab blinks
 *   (`attention`) while decisions wait or while it `asks`; its tooltip then says so.
 */
export function stripView(tabs: readonly FolderTab[], pinned: boolean): StripView {
  return {
    shown: stripShown(tabs.length),
    tabs: tabs.map((t) => ({
      key: t.uri,
      text: t.text,
      title: t.waiting > 0 ? `${t.path}\nNeeds you: ${t.waiting} waiting` : t.asks ? `${t.path}\n${ASKS_TITLE}` : t.path,
      label: t.label,
      current: t.inView,
      attention: t.waiting > 0 || t.asks,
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
