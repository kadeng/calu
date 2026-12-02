/**
 * One chat pane per root folder of the workspace (requirement 85,
 * agent/records/notes/vscode-multi-root-design.md): which folders get a pane, which panes start
 * and stop when the folders change, which pane is in front, which one follows the active
 * editor, and the tab of each folder with its attention state.
 *
 *     workspace folders ── paneFolders ──► the first MAX_PANES folders with a file: URI
 *     running panes + folders ── folderChanges ──► panes to start, panes to stop
 *     front + folders ── frontAfterChange ──► the pane in front, the pin
 *     active editor's folder ── followEditor ──► the pane to bring to the front, or none
 *     panes + open escalations ── folderTabs ──► one tab per folder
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
}

/** Which pane is in front, and whether it stays there. */
export interface FrontState {
  /** URI of the folder whose pane is in front; `undefined` without panes. */
  front: string | undefined;
  /** True while the pane in front does not follow the active editor. */
  pinned: boolean;
}

/** One tab of the strip below a pane's text area. */
export interface FolderTab {
  /** URI of the folder. */
  uri: string;
  /** The folder's name, the tab's text. */
  name: string;
  /** True on the tab of the pane that shows the strip. */
  own: boolean;
  /** How many decisions the folder's session waits for. */
  waiting: number;
  /** The tab's accessible label: the name, and that the session needs the user. */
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
 * Decide which pane is in front after the folders changed.
 *
 * @param state The state before the change.
 * @param panes The folders with a pane now.
 * @returns The same state if its pane still exists. Otherwise the first pane comes to the
 *   front and the pin is dropped; without panes, `front` is `undefined`.
 */
export function frontAfterChange(state: FrontState, panes: readonly FolderRef[]): FrontState {
  if (state.front !== undefined && panes.some((p) => p.uri === state.front)) return state;
  return { front: panes[0]?.uri, pinned: false };
}

/** What `followEditor` decides from. */
export interface FollowInput {
  /** The pane in front and the pin. */
  state: FrontState;
  /** The folders with a pane. */
  panes: readonly FolderRef[];
  /**
   * URI of the root folder that holds the active editor's file. `undefined` if no editor is
   * active or its file is outside every root folder.
   */
  editorFolder: string | undefined;
  /**
   * True if a calu pane is visible now. False when the user closed the side bar or shows
   * another view in it: then following must not open or change the side bar.
   */
  paneVisible: boolean;
}

/**
 * Decide whether the active editor brings another pane to the front (design section 3,
 * "Following the active editor").
 *
 * Rules, in this order:
 *
 *     no calu pane is visible                      -> undefined (the side bar is left alone)
 *     the pane in front is pinned                  -> undefined
 *     no editor, or its file is in no pane's folder -> undefined
 *     the editor's folder is in front already      -> undefined
 *     otherwise                                    -> the editor's folder
 *
 * @param input The facts.
 * @returns URI of the folder whose pane is to come to the front, or `undefined` to change
 *   nothing.
 */
export function followEditor(input: FollowInput): string | undefined {
  const { state, panes, editorFolder, paneVisible } = input;
  if (!paneVisible || state.pinned || editorFolder === undefined) return undefined;
  if (editorFolder === state.front || !panes.some((p) => p.uri === editorFolder)) return undefined;
  return editorFolder;
}

/**
 * Tell whether the panes show the tab strip.
 *
 * @param paneCount How many folders have a pane.
 * @returns True with two or more panes; one pane or none shows no strip (as before requirement 85).
 */
export function stripShown(paneCount: number): boolean {
  return paneCount >= 2;
}

/**
 * Build the tabs of the strip that one pane shows.
 *
 * @param panes The folders with a pane, in order.
 * @param own URI of the folder of the pane that shows the strip.
 * @param waiting How many decisions each folder's session waits for, by URI; a missing
 *   folder counts as 0.
 * @returns One tab per folder in the order of `panes`; `[]` if `stripShown` is false. The
 *   label is the name, followed by ", needs you (N waiting)" when N > 0.
 */
export function folderTabs(panes: readonly FolderRef[], own: string, waiting: Readonly<Record<string, number>>): FolderTab[] {
  if (!stripShown(panes.length)) return [];
  return panes.map((p) => {
    const count = Math.max(0, waiting[p.uri] ?? 0);
    return {
      uri: p.uri,
      name: p.name,
      own: p.uri === own,
      waiting: count,
      label: count > 0 ? `${p.name}, needs you (${count} waiting)` : p.name,
    };
  });
}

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
