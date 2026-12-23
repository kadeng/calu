/**
 * Sends the user's saves in the editor to the attached session, which records their diffs
 * while `human_diffs.enabled` is on (agent/records/PLAN.md D253). The logic without `vscode`
 * is in `shared/humanDiffs.ts`.
 *
 * Only saves through VSCode's editor reach these events. Claude's edits, other programs and
 * the terminal write the file on disk; VSCode reloads it without a save.
 *
 * `before` is the text the document started from (`SaveBases`: last open, save, reload or
 * revert), not the file on disk at the save. So a save that overwrites a version Claude wrote
 * meanwhile records only the user's own edits. Only a document whose base is unknown (opened
 * with unsaved edits) falls back to the file on disk.
 */

import * as vscode from 'vscode';
import type { Bridge } from './bridge';
import { MAX_CHARS, SaveBases, SaveReports, humanDiffParams } from './shared/humanDiffs';

/** Milliseconds a save waits at most for the file's old text to be read. */
const READ_WAIT_MS = 1000;

/** The pane a saved file belongs to, as `watchSaves` needs it. */
export interface SaveTarget {
  /** The bridge of the pane; its `folder` is the root folder that holds the file. */
  bridge: Bridge;
  /** True if a session is attached in the pane now. */
  attached: boolean;
}

/**
 * Listen to saves and send `human_diffs.add` for each one that changed the text while a session
 * is attached in the pane of the file's root folder.
 *
 * Side effects: keeps the base text of each open `file` document in memory (see `SaveBases`);
 * before a save of a document without a known base, the file's text on disk is read (the save
 * waits for it, at most `READ_WAIT_MS`); after the save, one `human_diffs.add` goes to that
 * pane's bridge as `session.call`, whatever earlier answers said. A save is skipped without a
 * log line if its old text is unknown (e.g. the file could not be read in time), if the old or
 * the new text is longer than `MAX_CHARS`, or if at most line ends changed. A failed request
 * is logged, and so is each change in the outcome of a bridge's answers (`SaveReports`).
 * Nothing is shown: a save never fails because of this.
 *
 * @param target Names the pane of a file; `undefined` if no pane's folder holds it.
 * @param log Receives the log lines.
 * @returns The listeners, to dispose with the extension.
 */
export function watchSaves(target: (file: vscode.Uri) => SaveTarget | undefined, log: (line: string) => void): vscode.Disposable {
  const reports = new WeakMap<Bridge, SaveReports>();
  /**
   * Return the reports of a bridge, made at first use.
   *
   * @param bridge The bridge.
   * @returns Its reports.
   */
  const reportsOf = (bridge: Bridge): SaveReports => {
    let found = reports.get(bridge);
    if (!found) {
      found = new SaveReports();
      reports.set(bridge, found);
    }
    return found;
  };
  /**
   * Tell whether a save of a file is to be sent.
   *
   * @param uri The file.
   * @returns The file's pane if its session is attached; else `undefined`.
   */
  const wantedBy = (uri: vscode.Uri): SaveTarget | undefined => {
    const pane = target(uri);
    return pane?.attached ? pane : undefined;
  };
  const before = new Map<string, string>();
  const bases = new SaveBases();
  for (const document of vscode.workspace.textDocuments) {
    if (document.uri.scheme === 'file') bases.opened(document.uri.toString(), document.getText(), document.isDirty);
  }
  const opened = vscode.workspace.onDidOpenTextDocument((document) => {
    if (document.uri.scheme === 'file') bases.opened(document.uri.toString(), document.getText(), document.isDirty);
  });
  const changed = vscode.workspace.onDidChangeTextDocument((event) => {
    const document = event.document;
    if (document.uri.scheme !== 'file') return;
    const edited = event.contentChanges.length > 0;
    // Typing in a dirty document keeps the base: no getText() per keystroke.
    if (document.isDirty) bases.dirtied(document.uri.toString(), edited);
    else bases.clean(document.uri.toString(), document.getText(), edited);
  });
  const closed = vscode.workspace.onDidCloseTextDocument((document) => bases.closed(document.uri.toString()));

  /**
   * Read the text a document's file has on disk.
   *
   * @param uri The file.
   * @returns The text, or undefined if it cannot be read or is larger than `MAX_CHARS` bytes.
   */
  async function onDisk(uri: vscode.Uri): Promise<string | undefined> {
    try {
      const stat = await vscode.workspace.fs.stat(uri);
      if (stat.size > MAX_CHARS) return undefined;
      return new TextDecoder().decode(await vscode.workspace.fs.readFile(uri));
    } catch {
      return undefined;
    }
  }

  const willSave = vscode.workspace.onWillSaveTextDocument((event) => {
    const uri = event.document.uri;
    if (uri.scheme !== 'file' || !wantedBy(uri)) return;
    const base = bases.base(uri.toString());
    if (base !== undefined) {
      before.set(uri.toString(), base);
      return;
    }
    const read = onDisk(uri).then((text) => {
      if (text === undefined) before.delete(uri.toString());
      else before.set(uri.toString(), text);
    });
    const limit = new Promise<void>((resolve) => setTimeout(resolve, READ_WAIT_MS));
    event.waitUntil(Promise.race([read, limit]));
  });

  const didSave = vscode.workspace.onDidSaveTextDocument((document) => {
    const key = document.uri.toString();
    const old = before.get(key);
    before.delete(key);
    if (document.uri.scheme === 'file') bases.saved(key, document.getText());
    if (old === undefined || document.uri.scheme !== 'file') return;
    const pane = wantedBy(document.uri);
    const folder = pane?.bridge.folder;
    if (!pane || !folder) return;
    const params = humanDiffParams(folder.uri.fsPath, document.uri.fsPath, old, document.getText());
    if (!params) return;
    pane.bridge.session('human_diffs.add', params).then(
      (answer: unknown) => {
        const line = reportsOf(pane.bridge).line(params.path, answer);
        if (line) log(line);
      },
      (error: unknown) => log(`[calu] human_diffs.add failed: ${error instanceof Error ? error.message : String(error)}`),
    );
  });

  return vscode.Disposable.from(opened, changed, closed, willSave, didSave);
}
