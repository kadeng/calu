/**
 * One chat pane per root folder of the workspace (requirement 85,
 * agent/records/notes/vscode-multi-root-design.md). The functions decide which folders get a
 * pane, which panes start and stop when the folders change, which pane is in view, which one
 * follows the active editor, and the tab of each folder with its attention state.
 *
 *     workspace folders ── paneFolders ──► the first MAX_PANES folders with a file: URI
 *     running panes + folders ── folderChanges ──► panes to start, panes to stop
 *     in view + folders ── frontAfterChange ──► the pane in view, the pin
 *     active editor's folder ── followEditor ──► the pane to bring into view, or none
 *     panes + open decisions ── paneTabs ──► one tab per folder (tabNames for the text)
 *
 * Folders are named by their URI as a string; the caller makes it with `Uri.toString()`.
 * Pure: no `vscode` import, no DOM, no I/O.
 */

/** Most root folders that get a pane of their own (design section 1). */
export const MAX_PANES = 8;

/** A root folder of the workspace. */
export interface FolderRef {
  /** The folder's URI as a string; it names the folder's pane. */
  uri: string;
  /** The folder's name as VSCode shows it. */
  name: string;
  /** The folder's path on its machine (the tab's tooltip; its parent tells equal names apart). */
  path: string;
}

/** Which pane is in view, and whether it stays there. */
export interface FrontState {
  /** URI of the folder whose pane is in view; `undefined` without panes. */
  front: string | undefined;
  /** True while the pane in view does not follow the active editor. */
  pinned: boolean;
}

/** One tab of the strip below the chats; the shell renders it (`webview/shell.ts`). */
export interface FolderTab {
  /** URI of the folder; it names the pane. */
  uri: string;
  /** The tab's text: the folder's name, with its parent's name if another folder has the same name. */
  text: string;
  /** The folder's full path (the tooltip). */
  path: string;
  /** True on the tab of the pane in view. */
  inView: boolean;
  /** How many decisions the folder's session waits for (open escalations, questions included). */
  waiting: number;
  /**
   * True while the pane is not in view and its chat asks what to do with a remembered session
   * that could not be attached again (requirement 88). The tab is marked as for `waiting`.
   */
  asks: boolean;
  /** The tab's accessible label: the text, and that the session needs the user. */
  label: string;
}

/**
 * Choose the folders that get a pane: those with a `file:` URI, in workspace order, the first
 * `MAX_PANES` of them.
 *
 * @param folders The workspace's root folders in order.
 * @returns `panes`: the folders with a pane; `dropped`: the `file:` folders beyond the limit
 *   (a notice names them).
 */
export function paneFolders(folders: readonly FolderRef[]): { panes: FolderRef[]; dropped: FolderRef[] } {
  const local = folders.filter((f) => f.uri.startsWith('file:'));
  return { panes: local.slice(0, MAX_PANES), dropped: local.slice(MAX_PANES) };
}

/**
 * Compare the running panes with the folders that should have one.
 *
 * @param running URIs of the folders whose pane runs now.
 * @param panes The folders that should have a pane (`paneFolders(...).panes`).
 * @returns `start`: the folders of `panes` without a running pane, in the order of `panes`;
 *   `stop`: the URIs of `running` that are not in `panes`, in the order of `running`.
 */
export function folderChanges(running: readonly string[], panes: readonly FolderRef[]): { start: FolderRef[]; stop: string[] } {
  const wanted = new Set(panes.map((p) => p.uri));
  const have = new Set(running);
  return { start: panes.filter((p) => !have.has(p.uri)), stop: running.filter((uri) => !wanted.has(uri)) };
}

/**
 * Decide which pane is in view after the folders changed (or after a reload restored the
 * state).
 *
 * @param state The state before the change.
 * @param panes The URIs of the panes now, in order.
 * @returns The same state if its pane still exists. Otherwise the first pane comes into view
 *   and the pin is dropped; without panes, `front` is `undefined`.
 */
export function frontAfterChange(state: FrontState, panes: readonly string[]): FrontState {
  if (state.front !== undefined && panes.includes(state.front)) return state;
  return { front: panes[0], pinned: false };
}

/** What `followEditor` decides from. */
export interface FollowInput {
  /** The pane in view and the pin. */
  state: FrontState;
  /** The URIs of the panes. */
  panes: readonly string[];
  /**
   * URI of the root folder that holds the active editor's file. `undefined` if no editor is
   * active or its file is outside every root folder.
   */
  editorFolder: string | undefined;
  /**
   * The root folder of the editor that was active before, as `editorFolder` was then (the last
   * defined value). A pane the user chose with a tab stays in view while the editor stays in
   * that folder.
   */
  lastEditorFolder: string | undefined;
}

/**
 * Decide whether the active editor brings another pane into view (design section 3,
 * "Following the active editor"). The answer only chooses which chat the calu view shows: it
 * never opens or reveals the view, and never moves the keyboard focus.
 *
 * Rules, in this order:
 *
 *     the pane in view is pinned                         -> undefined
 *     no editor, or its file is in no pane's folder       -> undefined
 *     the editor stays in the folder it was in before     -> undefined (a tab the user chose holds)
 *     the editor's folder is in view already              -> undefined
 *     otherwise                                           -> the editor's folder
 *
 * @param input The facts.
 * @returns URI of the folder whose pane is to come into view, or `undefined` to change
 *   nothing.
 */
export function followEditor(input: FollowInput): string | undefined {
  const { state, panes, editorFolder, lastEditorFolder } = input;
  if (state.pinned || editorFolder === undefined || !panes.includes(editorFolder)) return undefined;
  if (editorFolder === lastEditorFolder || editorFolder === state.front) return undefined;
  return editorFolder;
}

/**
 * Tell whether the chats show the tab strip.
 *
 * @param paneCount How many folders have a pane.
 * @returns True with two or more panes; one pane or none shows no strip (as before requirement 85).
 */
export function stripShown(paneCount: number): boolean {
  return paneCount >= 2;
}

/**
 * Return the last part of a path.
 *
 * @param path A path with "/" or "\" separators.
 * @returns The part after the last separator, trailing separators ignored; "" for a root.
 */
function baseName(path: string): string {
  const parts = path.split(/[\\/]+/).filter((p) => p !== '');
  return parts[parts.length - 1] ?? '';
}

/**
 * Return the name of a path's parent directory.
 *
 * @param path A path with "/" or "\" separators.
 * @returns The name of the directory that holds the last part; "" if there is none.
 */
function parentName(path: string): string {
  const parts = path.split(/[\\/]+/).filter((p) => p !== '');
  return parts[parts.length - 2] ?? '';
}

/**
 * Choose the text of each folder's tab.
 *
 * Example: folders "app" (/w/client/app), "app" (/w/server/app), "docs" (/w/docs) ->
 * "client/app", "server/app", "docs".
 *
 * @param panes The folders with a pane.
 * @returns One text per folder, in the same order: its name; if another folder has the same
 *   name, its parent directory's name, "/", and its name. A folder without a parent keeps its
 *   name.
 */
export function tabNames(panes: readonly FolderRef[]): string[] {
  const count = new Map<string, number>();
  for (const p of panes) count.set(p.name, (count.get(p.name) ?? 0) + 1);
  return panes.map((p) => {
    if ((count.get(p.name) ?? 0) < 2) return p.name;
    const parent = parentName(p.path);
    return parent && baseName(p.path) ? `${parent}/${p.name}` : p.name;
  });
}

/**
 * Build the tabs of all panes, whether or not the strip is shown (`stripShown`).
 *
 * @param panes The folders with a pane, in order.
 * @param inView URI of the folder of the pane in view.
 * @param waiting How many decisions each folder's session waits for, by URI; a missing
 *   folder counts as 0.
 * @param asking The URIs of the folders whose chat asks what to do with a remembered session
 *   (`asksAboutSession`); default none.
 * @returns One tab per folder in the order of `panes`. The text comes from `tabNames`. `asks`
 *   is true for a folder in `asking` that is not in view. The label is the text, followed by
 *   ", needs you (N waiting)" when N > 0. Otherwise it is followed by ", needs you: the session
 *   could not be attached again" when `asks`.
 */
export function paneTabs(
  panes: readonly FolderRef[],
  inView: string | undefined,
  waiting: Readonly<Record<string, number>>,
  asking: readonly string[] = [],
): FolderTab[] {
  const names = tabNames(panes);
  return panes.map((p, index) => {
    const count = Math.max(0, waiting[p.uri] ?? 0);
    const text = names[index];
    const asks = p.uri !== inView && asking.includes(p.uri);
    return {
      uri: p.uri,
      text,
      path: p.path,
      inView: p.uri === inView,
      waiting: count,
      asks,
      label: count > 0 ? `${text}, needs you (${count} waiting)` : asks ? `${text}, ${ASKS_TEXT}` : text,
    };
  });
}

/** What the label and tooltip of a tab with `FolderTab.asks` say after the folder's name. */
export const ASKS_TEXT = 'needs you: the session could not be attached again';

/**
 * Find the folders whose session started to need the user.
 *
 * @param before Waiting decisions per folder URI before a change.
 * @param after Waiting decisions per folder URI after it.
 * @returns The URIs with 0 (or none) before and more than 0 after, in the order of `after`.
 */
export function newlyWaiting(before: Readonly<Record<string, number>>, after: Readonly<Record<string, number>>): string[] {
  return Object.keys(after).filter((uri) => (after[uri] ?? 0) > 0 && (before[uri] ?? 0) <= 0);
}

/** What `panesToRetry` needs to know about one pane. */
export interface PaneLink {
  /** The folder's URI. */
  uri: string;
  /** True while a session is attached in the pane. */
  attached: boolean;
  /** True if the pane's remembered session was not attached again because no server answered. */
  waitsForServer: boolean;
}

/**
 * Name the panes that try their remembered session again by themselves (requirement 88: a
 * stopped session may resume without asking when a server runs). A pane that attached a
 * session since the last look shows that a server answers again. The panes that failed
 * because no server answered then try once more. They do not try again while nothing new
 * attaches, so a pane whose retry fails is not asked in a loop.
 *
 * @param panes The panes now.
 * @param attachedBefore The URIs of the panes that had a session attached at the last look.
 * @returns The URIs of the panes with `waitsForServer` and no session attached, if at least
 *   one pane is attached now and was not before; else none.
 */
export function panesToRetry(panes: readonly PaneLink[], attachedBefore: ReadonlySet<string>): string[] {
  if (!panes.some((p) => p.attached && !attachedBefore.has(p.uri))) return [];
  return panes.filter((p) => p.waitsForServer && !p.attached).map((p) => p.uri);
}
