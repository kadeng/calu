/**
 * This module is the shell of the view `calu.chat` (requirement 85,
 * 45923e43:agent/records/notes/vscode-multi-root-design.md, sections 2b and 3). The shell has one frame per root folder, each running its own copy of the chat
 * script (`webview/main.ts`), and the tab strip below them.
 *
 *     start:  fetch dist/webview.js and media/chat.css once; post shellReady
 *     host:   panes {tabs, inView, pinned} -> make the frame of the pane in view (first time
 *             only), show it, hide the others (visibility: hidden), draw the strip
 *             pane {pane, message}         -> that frame's onHostMessage handler
 *     frame:  postMessage(m)               -> pane {pane, message: m} to the host
 *             keydown/keyup not handled    -> a copy on the shell's document (VSCode's key
 *             bindings), except the editing keys such as copy and paste, which stay in the
 *             frame (`keyRoute`)
 *     strip:  click on a tab               -> showPane {pane}; click on the pin -> setPin {pinned}
 *     focus:  the shell's window gets the focus on its body -> into the frame shown
 *
 * A frame is same-origin with the shell (`srcdoc`). Before its script runs, the shell gives it
 * `acquireVsCodeApi`. The function returns an API object for that pane: `postMessage`,
 * `getState` and `setState` (one saved state per pane inside the shell's), `onHostMessage`, `isShown` and
 * `onShown`. The theme (VSCode's `--vscode-*` properties, the body's classes and data
 * attributes, VSCode's default stylesheet) is copied into each frame and copied again when it
 * changes. The decisions are in `src/shared/shellModel.ts`.
 *
 * When the module loads, it also replaces the shell document's `execCommand` with
 * `frameExecCommand`, so that the Edit menu's commands reach the frame that has the focus.
 */

import type { FolderTab } from '../src/shared/folderTabs';
import type { HostMessage, ShellHostMessage, ShellMessage, WebviewMessage } from '../src/shared/messages';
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
  type ShellState,
} from '../src/shared/shellModel';

/** The API object VSCode injects into the shell. */
interface ShellApi {
  postMessage(message: ShellMessage): void;
  getState(): unknown;
  setState(state: unknown): void;
}
declare function acquireVsCodeApi(): ShellApi;

/** The API object a frame's chat gets from `acquireVsCodeApi` (see `VsCodeApi` in main.ts). */
interface PaneApi {
  postMessage(message: WebviewMessage): void;
  getState(): unknown;
  setState(state: unknown): void;
  onHostMessage(handler: (message: HostMessage) => void): void;
  isShown(): boolean;
  onShown(handler: () => void): void;
}

/** One pane's frame. */
interface Frame {
  key: string;
  iframe: HTMLIFrameElement;
  /** The chat's handler of host messages; set when its script ran. */
  handler: ((message: HostMessage) => void) | undefined;
  /** The chat's handlers for "shown again". */
  shownHandlers: (() => void)[];
  /** True while this frame is the one shown. */
  shown: boolean;
}

/** The document a frame starts with; the shell adds the theme, the style and the script. */
const FRAME_SKELETON =
  '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1.0"><title>calu</title></head>' +
  '<body><div id="app"></div></body></html>';

const vscode = acquireVsCodeApi();
/** The nonce of this page's script; the frames' inline script and styles carry it too. */
const nonce = (document.currentScript as HTMLScriptElement | null)?.nonce ?? '';
const root = document.getElementById('shell') as HTMLElement;
const framesEl = document.getElementById('frames') as HTMLElement;
const stripEl = document.getElementById('strip') as HTMLElement;
/** The chat's script and stylesheet as text, fetched once. */
const code = Promise.all([
  fetch(root.dataset.script ?? '').then((r) => r.text()),
  fetch(root.dataset.style ?? '').then((r) => r.text()),
]);

let state: ShellState = shellState(vscode.getState());
const frames = new Map<string, Frame>();
let tabs: FolderTab[] = [];
let pinned = false;

/**
 * Save the shell's state with `vscode.setState`.
 *
 * @param next The new state.
 * @returns Nothing.
 */
function save(next: ShellState): void {
  state = next;
  vscode.setState(state);
}

/**
 * Build the API object of one pane's chat.
 *
 * @param frame The pane's frame.
 * @returns The object `acquireVsCodeApi` returns in that frame.
 */
function paneApi(frame: Frame): PaneApi {
  return {
    postMessage: (message) => vscode.postMessage({ type: 'pane', pane: frame.key, message }),
    getState: () => paneState(state, frame.key),
    setState: (value) => save(withPaneState(state, frame.key, value)),
    onHostMessage: (handler) => {
      frame.handler = handler;
    },
    isShown: () => frame.shown,
    onShown: (handler) => {
      frame.shownHandlers.push(handler);
    },
  };
}

/**
 * Copy the theme into a frame: the custom properties of the shell's `<html>` (removing those
 * the shell dropped), the body's classes and `data-*` attributes, and VSCode's default
 * stylesheet (`#_defaultStyles`) as a style element with the page's nonce.
 *
 * @param frame The frame; nothing happens before its document has a body.
 * @returns Nothing.
 */
function copyTheme(frame: Frame): void {
  const doc = frame.iframe.contentDocument;
  if (!doc?.body) return;
  const properties = themeProperties(document.documentElement.style);
  const target = doc.documentElement.style;
  const present = Array.from({ length: target.length }, (_, i) => target.item(i));
  for (const name of staleProperties(present, properties.map(([n]) => n))) target.removeProperty(name);
  for (const [name, value] of properties) target.setProperty(name, value);
  doc.body.className = document.body.className;
  for (const attr of Array.from(doc.body.attributes)) {
    if (attr.name.startsWith('data-') && !document.body.hasAttribute(attr.name)) doc.body.removeAttribute(attr.name);
  }
  for (const attr of Array.from(document.body.attributes)) {
    if (attr.name.startsWith('data-')) doc.body.setAttribute(attr.name, attr.value);
  }
  const defaults = document.getElementById('_defaultStyles')?.textContent ?? '';
  let style = doc.getElementById('_defaultStyles');
  if (!style) {
    style = doc.createElement('style');
    style.id = '_defaultStyles';
    style.setAttribute('nonce', nonce);
    doc.head.prepend(style);
  }
  if (style.textContent !== defaults) style.textContent = defaults;
}

/**
 * Pass a key event of a frame on to the shell's document, where VSCode reads its key
 * bindings, unless the chat handled it (`keyEventInit`).
 *
 * `keyRoute` says who does a key's work. An editing key (select all, copy, cut, paste, undo,
 * redo) is left to the browser in the frame and not passed on. Find, save and print are
 * cancelled in the frame and passed on. Every other key is passed on as it is.
 *
 * @param event A keydown or keyup event of a frame, at the frame's window (after the chat's
 *   own handlers).
 * @returns Nothing.
 */
function forwardKey(event: KeyboardEvent): void {
  const init = keyEventInit(event);
  if (!init) return;
  const route = keyRoute(event);
  if (route === 'frame') return;
  if (route === 'host' && event.type === 'keydown') event.preventDefault();
  document.dispatchEvent(new KeyboardEvent(event.type, init));
}

/** The shell document's own `execCommand`, for commands that are not meant for a frame. */
const shellExecCommand = document.execCommand.bind(document);

/**
 * Run an edit command where the keyboard focus is. VSCode's Edit menu and its commands
 * (select all, copy, cut, paste, undo, redo) call `execCommand` on the webview's own
 * document, which is the shell. While the focus is in a frame, the command runs in that
 * frame's document instead, so it acts on the chat's text area or selection; otherwise in
 * the shell's document. The keys themselves do not come this way: the browser does them in
 * the frame (`keyRoute`).
 *
 * @param command The command id, e.g. "paste".
 * @param showUi Passed on to `execCommand`.
 * @param value Passed on to `execCommand`.
 * @returns What `execCommand` returned.
 */
function frameExecCommand(command: string, showUi?: boolean, value?: string): boolean {
  const active = document.activeElement;
  for (const frame of frames.values()) {
    if (frame.iframe === active && frame.iframe.contentDocument) return frame.iframe.contentDocument.execCommand(command, showUi, value);
  }
  return shellExecCommand(command, showUi, value);
}
document.execCommand = frameExecCommand;

/**
 * Fill a frame once its skeleton loaded: theme, VSCode's default styles, the chat's
 * stylesheet, `acquireVsCodeApi`, the key forwarding, and last the chat's script, which then
 * runs and posts `ready`.
 *
 * @param frame The frame.
 * @returns A promise that resolves when the script was added (never rejects; a failure is
 *   written to the console).
 */
async function fill(frame: Frame): Promise<void> {
  try {
    const [script, style] = await code;
    const doc = frame.iframe.contentDocument;
    const win = frame.iframe.contentWindow as (Window & { acquireVsCodeApi?: () => PaneApi }) | null;
    if (!doc || !win || !frames.has(frame.key)) return;
    copyTheme(frame);
    const css = doc.createElement('style');
    css.setAttribute('nonce', nonce);
    css.textContent = style;
    doc.head.append(css);
    const api = paneApi(frame);
    win.acquireVsCodeApi = () => api;
    // On the window, so that they run after the chat's own handlers and see `defaultPrevented`.
    win.addEventListener('keydown', forwardKey);
    win.addEventListener('keyup', forwardKey);
    const js = doc.createElement('script');
    js.setAttribute('nonce', nonce);
    js.textContent = script;
    doc.body.append(js);
  } catch (error) {
    console.error('calu: the chat could not be loaded into its frame', error);
  }
}

/**
 * Make the frame of a pane and start loading the chat into it.
 *
 * @param key The pane's key.
 * @returns The frame.
 */
function makeFrame(key: string): Frame {
  const iframe = document.createElement('iframe');
  iframe.className = 'pane-frame';
  iframe.setAttribute('allow', 'clipboard-read; clipboard-write');
  iframe.title = 'calu chat';
  const frame: Frame = { key, iframe, handler: undefined, shownHandlers: [], shown: false };
  frames.set(key, frame);
  iframe.addEventListener('load', () => void fill(frame), { once: true });
  iframe.srcdoc = FRAME_SKELETON;
  framesEl.append(iframe);
  return frame;
}

/**
 * Show or hide a frame. A hidden frame keeps its layout and scroll position
 * (`visibility: hidden`); a frame shown again runs the chat's `onShown` handlers.
 *
 * @param frame The frame.
 * @param shown True to show it.
 * @returns Nothing.
 */
function setShown(frame: Frame, shown: boolean): void {
  const was = frame.shown;
  frame.shown = shown;
  frame.iframe.classList.toggle('hidden', !shown);
  if (shown && !was) for (const handler of frame.shownHandlers) handler();
}

/**
 * Build the pin's icon: an inline SVG drawing of a pin, 16x16, stroked with the current text
 * colour and hidden from screen readers (the button carries the label). A drawing, not an
 * emoji, so that it looks the same without an emoji font.
 *
 * @returns The `<svg>` element with the class `pin-icon`.
 */
function pinIcon(): SVGSVGElement {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'pin-icon');
  const path = document.createElementNS(ns, 'path');
  // The head, the body widening to the base, and the needle.
  path.setAttribute('d', 'M5.5 2h5M6.5 2v4.5L4.5 9.5h7L9.5 6.5V2M8 9.5V14');
  svg.append(path);
  return svg;
}

/**
 * Draw the tab strip from `tabs` and `pinned` (`stripView`): nothing with one pane; else one
 * button per folder and the pin.
 *
 * @returns Nothing.
 */
function renderStrip(): void {
  const view = stripView(tabs, pinned);
  stripEl.hidden = !view.shown;
  document.body.classList.toggle('with-strip', view.shown);
  if (!view.shown) {
    stripEl.replaceChildren();
    return;
  }
  const buttons = view.tabs.map((t) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'pane-tab';
    b.classList.toggle('current', t.current);
    b.classList.toggle('attention', t.attention);
    if (t.current) b.setAttribute('aria-current', 'true');
    b.title = t.title;
    b.setAttribute('aria-label', t.label);
    b.dataset.pane = t.key;
    const text = document.createElement('span');
    text.className = 'pane-tab-text';
    text.textContent = t.text;
    b.append(text);
    return b;
  });
  const pin = document.createElement('button');
  pin.type = 'button';
  pin.className = 'pane-pin';
  pin.classList.toggle('on', view.pin.pressed);
  pin.setAttribute('aria-pressed', String(view.pin.pressed));
  pin.setAttribute('aria-label', view.pin.label);
  pin.title = view.pin.label;
  pin.dataset.pin = 'toggle';
  pin.append(pinIcon());
  stripEl.replaceChildren(...buttons, pin);
}

/**
 * Take over the host's `panes` message: drop the frames and the saved states of removed
 * panes, make the frame of the pane in view if it has none, show it and hide the others, and
 * draw the strip.
 *
 * @param message The message.
 * @returns Nothing.
 */
function onPanes(message: Extract<ShellHostMessage, { type: 'panes' }>): void {
  tabs = message.tabs;
  pinned = message.pinned;
  const keys = tabs.map((t) => t.uri);
  for (const [key, frame] of frames) {
    if (keys.includes(key)) continue;
    frame.iframe.remove();
    frames.delete(key);
  }
  const kept = keepPanes(state, keys);
  if (kept !== state) save(kept);
  if (keys.includes(message.inView) && !frames.has(message.inView)) makeFrame(message.inView);
  for (const frame of frames.values()) setShown(frame, frame.key === message.inView);
  renderStrip();
}

window.addEventListener('message', (event: MessageEvent) => {
  // The frames call their API object; a message posted from a frame's window is not the host's.
  for (const frame of frames.values()) if (event.source !== null && event.source === frame.iframe.contentWindow) return;
  const message = event.data as ShellHostMessage;
  if (message?.type === 'panes') onPanes(message);
  else if (message?.type === 'pane') frames.get(message.pane)?.handler?.(message.message);
});

// VSCode focuses the webview's own document (e.g. "calu: Open Chat"): pass the focus into the
// chat that is shown. Focus on a strip button stays there.
window.addEventListener('focus', () => {
  if (document.activeElement && document.activeElement !== document.body) return;
  for (const frame of frames.values()) if (frame.shown) frame.iframe.contentWindow?.focus();
});

stripEl.addEventListener('click', (event) => {
  const button = (event.target as HTMLElement).closest('button');
  if (!button) return;
  if (button.dataset.pin) vscode.postMessage({ type: 'setPin', pinned: !pinned });
  else if (button.dataset.pane !== undefined) vscode.postMessage({ type: 'showPane', pane: button.dataset.pane });
});

// VSCode changes the theme on the shell's <html> style, <body> class and the default styles.
new MutationObserver(() => {
  for (const frame of frames.values()) copyTheme(frame);
}).observe(document.documentElement, { attributes: true, attributeFilter: ['style'] });
new MutationObserver(() => {
  for (const frame of frames.values()) copyTheme(frame);
}).observe(document.body, { attributes: true });
const defaultStyles = document.getElementById('_defaultStyles');
if (defaultStyles) {
  new MutationObserver(() => {
    for (const frame of frames.values()) copyTheme(frame);
  }).observe(defaultStyles, { childList: true, characterData: true, subtree: true });
}

vscode.postMessage({ type: 'shellReady' });
