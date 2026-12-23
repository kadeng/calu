/**
 * "Show Callers and Callees" (`calu.showCallers`): who uses the function, method or class at the
 * cursor, and what it uses, as codalu finds it (`ide.codalu.uses` of the bridge).
 *
 *     right click ─► calu.showCallers ─► ide.codalu.uses ─► the tree `calu.callers` in the panel
 *     a row is opened ─────────────────► ide.codalu.uses for that function, in one direction
 *     a row is clicked ────────────────► the editor at the place
 *
 * It needs no session. The rows and their texts are in `shared/callers.ts`.
 */

import * as vscode from 'vscode';
import { errorText, type Bridge } from './bridge';
import { moreRows, noteRow, placeLabel, rootRows, type CallerRow, type Direction, type IdeCodaluUsesResult } from './shared/callers';
import { neutraliseBidi } from './shared/bidi';

/** The id of the tree view in package.json. */
export const CALLERS_VIEW = 'calu.callers';

/** The context key that shows the view once something was asked. */
const ASKED = 'calu.callersAsked';

const ICONS: Record<CallerRow['kind'], string | undefined> = {
  group: undefined,
  caller: 'call-incoming',
  unclear: 'question',
  callee: 'call-outgoing',
  unresolved: 'library',
  note: 'info',
};

/** Finds the bridge of a file's root folder; `undefined` if the file is in no root folder. */
export type BridgeOf = (uri: vscode.Uri) => Bridge | undefined;

/** The tree of callers and callees of one unit; the last one asked for. */
export class CallersView implements vscode.TreeDataProvider<CallerRow>, vscode.Disposable {
  private readonly changed = new vscode.EventEmitter<void>();
  readonly onDidChangeTreeData = this.changed.event;
  private readonly view: vscode.TreeView<CallerRow>;
  private rows: CallerRow[] = [];
  /** The rows below an opened row, so that opening it again asks nothing. */
  private readonly opened = new Map<CallerRow, CallerRow[]>();
  /** The bridge that answered; it answers for the opened rows too. */
  private bridge: Bridge | undefined;
  /** Counts the questions; the answer to an earlier one is dropped. */
  private question = 0;

  /**
   * Create the tree view. It stays hidden until the first question.
   *
   * @param bridgeOf Finds the bridge of a file.
   */
  constructor(private readonly bridgeOf: BridgeOf) {
    this.view = vscode.window.createTreeView(CALLERS_VIEW, { treeDataProvider: this, showCollapseAll: true });
  }

  /**
   * The command `calu.showCallers`: ask about the unit around the cursor of the active editor and
   * show the answer. Starts the bridge of the file's folder if it is not running.
   *
   * @returns Resolves when the answer is shown.
   * @throws Error if no file of a root folder is active, the installed calu has no such request,
   *   or codalu could not answer (its message).
   */
  async show(): Promise<void> {
    const editor = vscode.window.activeTextEditor;
    const bridge = editor?.document.uri.scheme === 'file' ? this.bridgeOf(editor.document.uri) : undefined;
    if (!editor || !bridge) throw new Error('Put the cursor into a function of a file in a workspace folder.');
    const hello = await bridge.ensureStarted();
    if (!hello.capabilities?.includes('codalu')) {
      throw new Error('The installed calu cannot show callers yet. Update calu (calu: Update calu).');
    }
    const question = ++this.question;
    const answer = await vscode.window.withProgress({ location: vscode.ProgressLocation.Window, title: 'codalu: looking for callers and callees…' }, () =>
      this.ask(bridge, editor.document.uri.fsPath, editor.selection.active.line + 1),
    );
    if (question !== this.question) return;
    this.bridge = bridge;
    this.opened.clear();
    this.rows = rootRows(answer, shorten);
    // The panel hides the title and the description of a view that is alone in it.
    this.view.message = neutraliseBidi(`${answer.unit.name} · ${placeLabel(answer.unit, shorten)}`);
    this.changed.fire();
    await vscode.commands.executeCommand('setContext', ASKED, true);
    await vscode.commands.executeCommand(`${CALLERS_VIEW}.focus`);
  }

  /**
   * Send one question. A file that is open with unsaved changes is sent with its text.
   *
   * @param bridge The bridge.
   * @param path Absolute path of the file.
   * @param line 1-based line inside the unit.
   * @param direction One list only; both if absent.
   * @returns The answer.
   * @throws BridgeError with codalu's reason.
   */
  private ask(bridge: Bridge, path: string, line: number, direction?: Direction): Promise<IdeCodaluUsesResult> {
    const open = vscode.workspace.textDocuments.find((d) => d.uri.scheme === 'file' && d.uri.fsPath === path && d.isDirty);
    return bridge.request('ide.codalu.uses', { path, line, ...(open ? { text: open.getText() } : {}), ...(direction ? { direction } : {}) });
  }

  /**
   * Return the rows below a row; for a caller or a callee that is opened the first time, ask.
   *
   * @param row The row; `undefined` for the top of the tree.
   * @returns The rows. A question that failed gives one row with the reason.
   */
  async getChildren(row?: CallerRow): Promise<CallerRow[]> {
    if (!row) return this.rows;
    if (row.children) return row.children;
    const known = this.opened.get(row);
    if (known || !row.more || !this.bridge) return known ?? [];
    const { path, line, direction } = row.more;
    try {
      const rows = moreRows(await this.ask(this.bridge, path, line, direction), direction, shorten);
      this.opened.set(row, rows);
      return rows;
    } catch (error) {
      return [noteRow(errorText(error))];
    }
  }

  /**
   * Draw a row.
   *
   * @param row The row.
   * @returns Its tree item; a click opens the row's place in the editor.
   */
  getTreeItem(row: CallerRow): vscode.TreeItem {
    const state = vscode.TreeItemCollapsibleState;
    const arrow = row.children?.length ? (row.closed ? state.Collapsed : state.Expanded) : row.more ? state.Collapsed : state.None;
    const item = new vscode.TreeItem(neutraliseBidi(row.label), arrow);
    item.description = neutraliseBidi(row.description);
    item.tooltip = neutraliseBidi(row.tooltip);
    const icon = ICONS[row.kind];
    if (icon) item.iconPath = new vscode.ThemeIcon(icon);
    if (row.place) {
      const at = new vscode.Position(row.place.line - 1, row.place.column ?? 0);
      item.command = { command: 'vscode.open', title: 'Open', arguments: [vscode.Uri.file(row.place.path), { selection: new vscode.Range(at, at), preview: true }] };
    }
    return item;
  }

  /** Remove the view. */
  dispose(): void {
    this.view.dispose();
    this.changed.dispose();
  }
}

/**
 * Make a path short for a row.
 *
 * @param path Absolute path.
 * @returns The path relative to its root folder; unchanged outside every root folder.
 */
function shorten(path: string): string {
  return vscode.workspace.asRelativePath(vscode.Uri.file(path), false);
}
