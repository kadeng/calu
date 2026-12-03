/**
 * "Ask Claude About This" (`calu.askAboutCode`): a question about the selected lines, answered
 * by a read-only Claude Code session of the bridge and shown in a comment thread at the code
 * (agent/records/notes/code-question-design.md).
 *
 *     calu.askAboutCode ─► input box ─► comment thread at the lines ─► ide.question.ask
 *     ide.question.event ─────────────► the answer comment is rewritten while it grows
 *     ide.question.lookup ────────────► vscode.execute…Provider ─► ide.question.lookup_result
 *     the thread's reply box ─────────► a follow-up in the same thread and session
 *     "Stop" / "Close" in the title ──► ide.question.stop / ide.question.close
 *
 * The session cannot change anything; the bridge sees to that (`calu.ide.question`). Here
 * nothing is written either: the lookups only ask VSCode's language features. The state of a
 * thread and its texts are in `shared/question.ts`.
 */

import * as fs from 'fs';
import * as vscode from 'vscode';
import { errorCode, errorText, type Bridge } from './bridge';
import {
  BridgeError,
  type BridgeNotifications,
  type LookupLocation,
  type LookupResult,
  type LookupSymbol,
} from './bridgeProtocol';
import { relativePathWithin, selectionToLines } from './commentPayload';
import {
  answerMarkdown,
  ask,
  askParams,
  capped,
  describePlace,
  isRunning,
  onAnswer,
  onFailure,
  onProgress,
  symbolColumn,
  type PlaceLink,
  type QuestionPlace,
  type QuestionSettings,
  type QuestionThread,
} from './shared/question';

/** The id of the comment controller; `package.json` shows the thread commands for it. */
export const QUESTION_CONTROLLER = 'calu.question';

/** `contextValue` of a thread whose answer is being written ("Stop" is shown for it). */
const RUNNING = 'running';

/** The most locations or workspace symbols one lookup returns. */
const MAX_FOUND = 100;

/** The most symbols the outline of one file returns ("document_symbols"). */
const MAX_OUTLINE = 300;

/** The most characters of a line or of a hover text that a lookup returns. */
const MAX_LINE = 240;
const MAX_HOVER = 8000;

/** How far around the named line a lookup searches for the symbol. */
const NEAR_LINES = 3;

/** What `QuestionThreads` needs from `extension.ts`. */
export interface QuestionDeps {
  /**
   * Find the bridge of a file's root folder.
   *
   * @param uri The file.
   * @returns The folder and its bridge, or `undefined` if the file is in no root folder.
   */
  paneOf(uri: vscode.Uri): { folder: vscode.WorkspaceFolder; bridge: Bridge } | undefined;
  /** Returns the settings `calu.codeQuestion.*`. */
  settings(): QuestionSettings;
  /**
   * Ask the user for the question.
   *
   * @param description The place, e.g. "src/a.py, lines 3-5".
   * @returns The question, or `undefined` if the user cancelled.
   */
  askText(description: string): Thenable<string | undefined>;
  /**
   * Write a line to calu's log.
   *
   * @param line The line.
   */
  log(line: string): void;
}

/** One thread: its state, its comment thread and the bridge that answers it. */
interface Entry {
  state: QuestionThread;
  thread: vscode.CommentThread;
  folder: vscode.WorkspaceFolder;
  bridge: Bridge;
  /** True once the thread was closed: nothing is shown for it any more. */
  closed: boolean;
}

/**
 * Default `QuestionDeps.askText`: an input box that stays open on focus loss.
 *
 * @param description Shown as the prompt.
 * @returns The entered text, or `undefined` on Escape.
 */
export function questionInputBox(description: string): Thenable<string | undefined> {
  return vscode.window.showInputBox({
    title: 'Ask Claude About This (read-only)',
    prompt: description,
    placeHolder: 'Your question about these lines',
    ignoreFocusOut: true,
    validateInput: (value) => (value.trim() ? undefined : 'Enter a question.'),
  });
}

/**
 * Read the settings `calu.codeQuestion.*`.
 *
 * @returns The model ("opus" unless set), the effort ("" unless set) and whether lookups are on.
 */
export function readQuestionSettings(): QuestionSettings {
  const config = vscode.workspace.getConfiguration('calu.codeQuestion');
  return {
    model: (config.get<string>('model') ?? 'opus').trim(),
    effort: (config.get<string>('effort') ?? '').trim(),
    lookups: config.get<boolean>('lookups') ?? true,
  };
}

/** The question threads of the window. */
export class QuestionThreads implements vscode.Disposable {
  private readonly controller: vscode.CommentController;
  private readonly entries = new Map<vscode.CommentThread, Entry>();
  private readonly byId = new Map<string, Entry>();
  /** The bridges whose notifications are followed, each with its folder and subscription. */
  private readonly followed = new Map<Bridge, { folder: vscode.WorkspaceFolder; stop: { dispose(): void } }>();
  private nextId = 1;

  /**
   * Create the comment controller. It has no commenting ranges, so the editor shows no "+" in
   * the gutter; threads are made by `askAboutSelection` only.
   *
   * @param deps What the threads need from `extension.ts`.
   */
  constructor(private readonly deps: QuestionDeps) {
    this.controller = vscode.comments.createCommentController(QUESTION_CONTROLLER, 'Ask Claude');
    this.controller.options = {
      prompt: 'Ask a follow-up question',
      placeHolder: 'Follow-up question about this code',
    };
  }

  /**
   * The command `calu.askAboutCode`: ask about the selection or the cursor's line of the active
   * editor. Opens a thread at the lines and sends the question to the folder's bridge.
   *
   * @returns Resolves when the answer, a failure or a stop was shown; at once if the user
   *   entered no question.
   * @throws Error if no editor is active, the file is no file of a root folder, or the
   *   installed calu does not answer code questions.
   */
  async askAboutSelection(): Promise<void> {
    const editor = vscode.window.activeTextEditor;
    if (!editor) throw new Error('Open a file and put the cursor on the code to ask about.');
    const doc = editor.document;
    const pane = doc.uri.scheme === 'file' ? this.deps.paneOf(doc.uri) : undefined;
    if (!pane) throw new Error('Ask Claude works on files of a workspace folder.');
    const lines = selectionToLines(editor.selection);
    const text = editor.selection.isEmpty ? doc.lineAt(editor.selection.active.line).text : doc.getText(editor.selection);
    const place: QuestionPlace = {
      path: relativePathWithin(pane.folder.uri.fsPath, doc.uri.fsPath),
      startLine: lines.startLine,
      endLine: lines.endLine,
      text,
    };
    const question = (await this.deps.askText(describePlace(place)))?.trim();
    if (!question) return;
    const hello = await pane.bridge.ensureStarted();
    if (!hello.capabilities?.includes('question')) {
      throw new Error('The installed calu does not answer code questions yet. Update calu (calu: Update calu).');
    }
    const range = new vscode.Range(place.startLine - 1, 0, place.endLine - 1, 0);
    const thread = this.controller.createCommentThread(doc.uri, range, []);
    thread.label = `Ask Claude (read-only): ${describePlace(place)}`;
    thread.collapsibleState = vscode.CommentThreadCollapsibleState.Expanded;
    const id = `q${this.nextId++}-${Date.now().toString(36)}`;
    const entry: Entry = { state: { id, place, exchanges: [] }, thread, folder: pane.folder, bridge: pane.bridge, closed: false };
    this.entries.set(thread, entry);
    this.byId.set(id, entry);
    await this.send(entry, question);
  }

  /**
   * The command of a thread's reply box: ask a follow-up in the thread.
   *
   * @param reply The thread and the text of its reply box.
   * @returns Resolves when the answer, a failure or a stop was shown.
   * @throws Error if the thread's last question has no answer yet.
   */
  async reply(reply: vscode.CommentReply): Promise<void> {
    const entry = this.entries.get(reply.thread);
    const question = reply.text.trim();
    if (!entry || !question) return;
    if (isRunning(entry.state)) throw new Error('Wait for the answer, or stop it, before the next question.');
    await this.send(entry, question);
  }

  /**
   * The thread command "Stop": end the answer that is being written.
   *
   * @param thread The comment thread.
   * @returns Resolves when the bridge took the request.
   */
  async stop(thread: vscode.CommentThread): Promise<void> {
    const entry = this.entries.get(thread);
    if (!entry || !isRunning(entry.state)) return;
    await entry.bridge.request('ide.question.stop', { question_id: entry.state.id }, false);
  }

  /**
   * The thread command "Close": remove the thread and end its session.
   *
   * @param thread The comment thread.
   * @returns Nothing. A bridge that cannot be told is logged, not reported.
   */
  close(thread: vscode.CommentThread): void {
    const entry = this.entries.get(thread);
    if (!entry) return;
    this.forget(entry);
    entry.bridge
      .request('ide.question.close', { question_id: entry.state.id }, false)
      .catch((error: unknown) => this.deps.log(`[question] closing a thread: ${errorText(error)}`));
  }

  /** Remove every thread and the controller. The sessions end with their bridges. */
  dispose(): void {
    for (const entry of [...this.entries.values()]) this.forget(entry);
    for (const followed of this.followed.values()) followed.stop.dispose();
    this.followed.clear();
    this.controller.dispose();
  }

  /**
   * Remove a thread from the editor and from this object.
   *
   * @param entry The thread.
   * @returns Nothing.
   */
  private forget(entry: Entry): void {
    entry.closed = true;
    this.entries.delete(entry.thread);
    this.byId.delete(entry.state.id);
    entry.thread.dispose();
  }

  /**
   * Send a question of a thread and show what comes back.
   *
   * @param entry The thread.
   * @param question The question.
   * @returns Resolves when the answer, a failure or a stop was shown. Never rejects: a failure
   *   is shown in the thread.
   */
  private async send(entry: Entry, question: string): Promise<void> {
    ask(entry.state, question);
    this.show(entry);
    this.follow(entry.bridge, entry.folder);
    try {
      const answer = await entry.bridge.request('ide.question.ask', askParams(entry.state, this.deps.settings()), false);
      onAnswer(entry.state, answer);
    } catch (error) {
      const code = errorCode(error);
      const message =
        code === BridgeError.METHOD_NOT_FOUND
          ? 'The installed calu does not answer code questions yet. Update calu (calu: Update calu).'
          : errorText(error);
      onFailure(entry.state, message, code === BridgeError.QUESTION_STOPPED);
    }
    this.show(entry);
  }

  /**
   * Show a thread's state in its comment thread: one comment per question and one per answer.
   *
   * @param entry The thread.
   * @returns Nothing; a closed thread is left alone.
   */
  private show(entry: Entry): void {
    if (entry.closed) return;
    const link = this.linker(entry.folder);
    const running = isRunning(entry.state);
    entry.thread.comments = entry.state.exchanges.flatMap((exchange) => [
      comment('You', exchange.question),
      comment('Claude (read-only)', answerMarkdown(exchange, link)),
    ]);
    entry.thread.contextValue = running ? RUNNING : '';
    entry.thread.canReply = !running;
  }

  /**
   * Build the function that turns a place of an answer into a link to the file.
   *
   * @param folder The thread's root folder.
   * @returns A `PlaceLink` that links existing files inside the folder, with the line as
   *   fragment.
   */
  private linker(folder: vscode.WorkspaceFolder): PlaceLink {
    return (path, line) => {
      const uri = vscode.Uri.joinPath(folder.uri, path);
      try {
        relativePathWithin(folder.uri.fsPath, uri.fsPath);
        if (!fs.statSync(uri.fsPath).isFile()) return undefined;
      } catch {
        return undefined;
      }
      return uri.with({ fragment: line ? `L${line}` : '' }).toString();
    };
  }

  /**
   * Follow a bridge's question notifications, once per bridge.
   *
   * @param bridge The bridge.
   * @param folder Its root folder, where its lookups are answered.
   * @returns Nothing.
   */
  private follow(bridge: Bridge, folder: vscode.WorkspaceFolder): void {
    if (this.followed.has(bridge)) return;
    const stop = bridge.onNotification((event) => {
      if (event.method === 'ide.question.event') {
        const params = event.params as BridgeNotifications['ide.question.event'];
        const entry = this.byId.get(params.question_id);
        if (entry && onProgress(entry.state, params)) this.show(entry);
      } else if (event.method === 'ide.question.lookup') {
        void this.answerLookup(bridge, folder, event.params as BridgeNotifications['ide.question.lookup']);
      }
    });
    this.followed.set(bridge, { folder, stop });
  }

  /**
   * Answer one lookup of a question session and send the result to the bridge.
   *
   * @param bridge The bridge that asked.
   * @param folder The root folder the lookup's paths are relative to.
   * @param params The lookup.
   * @returns Resolves when the result or the error was sent. Never rejects: a result that
   *   cannot be sent is logged.
   */
  private async answerLookup(
    bridge: Bridge,
    folder: vscode.WorkspaceFolder,
    params: BridgeNotifications['ide.question.lookup'],
  ): Promise<void> {
    let answer: { result: LookupResult } | { error: string };
    try {
      answer = { result: await lookUp(folder, params) };
    } catch (error) {
      answer = { error: errorText(error) };
    }
    try {
      await bridge.request('ide.question.lookup_result', { lookup_id: params.lookup_id, ...answer }, false);
    } catch (error) {
      this.deps.log(`[question] answering a lookup: ${errorText(error)}`);
    }
  }
}

/**
 * Make one comment of a thread.
 *
 * @param author Who wrote it.
 * @param markdown Its text. Links in it open files; no command link is trusted.
 * @returns The comment, in preview mode.
 */
function comment(author: string, markdown: string): vscode.Comment {
  return { author: { name: author }, body: new vscode.MarkdownString(markdown), mode: vscode.CommentMode.Preview };
}

/**
 * Answer a lookup with VSCode's language features. Nothing is changed and no program is started:
 * the `vscode.execute…Provider` commands ask the providers the editor already has.
 *
 * @param folder The root folder; paths of the lookup and of its result are relative to it.
 * @param params The lookup.
 * @returns By kind, with `truncated` set when a list was cut:
 *   - "definition", "references", "implementations": at most `MAX_FOUND` locations, each with
 *     its line's text.
 *   - "workspace_symbols": at most `MAX_FOUND` symbols of the folder.
 *   - "document_symbols": at most `MAX_OUTLINE` symbols of the file.
 *   - "hover": the hover text, at most `MAX_HOVER` characters.
 * @throws Error if a parameter is missing, the path leaves the folder, or the symbol is not
 *   near the named line.
 */
export async function lookUp(
  folder: vscode.WorkspaceFolder,
  params: BridgeNotifications['ide.question.lookup'],
): Promise<LookupResult> {
  const lines = new LineCache();
  if (params.kind === 'workspace_symbols') {
    const found =
      (await vscode.commands.executeCommand<vscode.SymbolInformation[]>('vscode.executeWorkspaceSymbolProvider', params.query ?? '')) ?? [];
    const inside = found.filter((symbol) => vscode.workspace.getWorkspaceFolder(symbol.location.uri)?.uri.toString() === folder.uri.toString());
    const { items, truncated } = capped(inside, MAX_FOUND);
    return { symbols: items.map((symbol) => symbolOf(folder, symbol.name, symbol.kind, symbol.location.uri, symbol.location.range, symbol.containerName)), truncated };
  }
  if (!params.path) throw new Error('The lookup names no file.');
  const uri = vscode.Uri.joinPath(folder.uri, params.path);
  relativePathWithin(folder.uri.fsPath, uri.fsPath);
  if (params.kind === 'document_symbols') {
    const found =
      (await vscode.commands.executeCommand<(vscode.DocumentSymbol | vscode.SymbolInformation)[]>('vscode.executeDocumentSymbolProvider', uri)) ?? [];
    const { items, truncated } = capped(flatSymbols(folder, uri, found, ''), MAX_OUTLINE);
    return { symbols: items, truncated };
  }
  const position = await positionOf(lines, uri, params.line ?? 0, params.symbol ?? '');
  if (params.kind === 'hover') {
    const hovers = (await vscode.commands.executeCommand<vscode.Hover[]>('vscode.executeHoverProvider', uri, position)) ?? [];
    const text = hovers
      .flatMap((hover) => hover.contents)
      .map((content) => (typeof content === 'string' ? content : content.value))
      .join('\n\n');
    return { text: text.slice(0, MAX_HOVER) };
  }
  const provider = {
    definition: 'vscode.executeDefinitionProvider',
    references: 'vscode.executeReferenceProvider',
    implementations: 'vscode.executeImplementationProvider',
  }[params.kind];
  const found = (await vscode.commands.executeCommand<(vscode.Location | vscode.LocationLink)[]>(provider, uri, position)) ?? [];
  const { items, truncated } = capped(found, MAX_FOUND);
  const locations: LookupLocation[] = [];
  for (const item of items) {
    const target = 'targetUri' in item ? item.targetUri : item.uri;
    const range = 'targetUri' in item ? (item.targetSelectionRange ?? item.targetRange) : item.range;
    const text = (await lines.of(target))[range.start.line]?.trim().slice(0, MAX_LINE);
    locations.push({ path: pathIn(folder, target), line: range.start.line + 1, ...(text ? { text } : {}) });
  }
  return { locations, truncated };
}

/** Reads the lines of files once per lookup. */
class LineCache {
  private readonly read = new Map<string, Promise<string[]>>();

  /**
   * Return the lines of a file: of the open document if there is one, else of the file.
   *
   * @param uri The file.
   * @returns Its lines; `[]` if it cannot be read.
   */
  of(uri: vscode.Uri): Promise<string[]> {
    const key = uri.toString();
    let lines = this.read.get(key);
    if (!lines) {
      const open = vscode.workspace.textDocuments.find((doc) => doc.uri.toString() === key);
      lines = open
        ? Promise.resolve(open.getText().split(/\r?\n/))
        : Promise.resolve(vscode.workspace.fs.readFile(uri)).then(
            (bytes) => new TextDecoder().decode(bytes).split(/\r?\n/),
            () => [],
          );
      this.read.set(key, lines);
    }
    return lines;
  }
}

/**
 * Find the position of a symbol that a lookup names by line and name.
 *
 * @param lines The line cache of the lookup.
 * @param uri The file.
 * @param line The 1-based line the session named.
 * @param symbol The symbol's name.
 * @returns The position of the name on that line, else on the nearest of the `NEAR_LINES`
 *   lines around it.
 * @throws Error if the line is not in the file or the name is not near it.
 */
async function positionOf(lines: LineCache, uri: vscode.Uri, line: number, symbol: string): Promise<vscode.Position> {
  const text = await lines.of(uri);
  if (line < 1 || line > text.length) throw new Error(`The file has no line ${line}.`);
  for (let distance = 0; distance <= NEAR_LINES; distance++) {
    for (const index of distance === 0 ? [line - 1] : [line - 1 - distance, line - 1 + distance]) {
      const column = index >= 0 && index < text.length ? symbolColumn(text[index], symbol) : undefined;
      if (column !== undefined) return new vscode.Position(index, column);
    }
  }
  throw new Error(`"${symbol}" is not on line ${line} or the ${NEAR_LINES} lines around it.`);
}

/**
 * Name a file for a lookup's result.
 *
 * @param folder The root folder.
 * @param uri The file.
 * @returns The path relative to the folder with "/" separators; the absolute path of a file
 *   outside it (a library).
 */
function pathIn(folder: vscode.WorkspaceFolder, uri: vscode.Uri): string {
  try {
    return relativePathWithin(folder.uri.fsPath, uri.fsPath);
  } catch {
    return uri.fsPath;
  }
}

/**
 * Make one symbol of a lookup's result.
 *
 * @param folder The root folder.
 * @param name The symbol's name.
 * @param kind Its kind.
 * @param uri Its file.
 * @param range Where it is.
 * @param container The symbol that holds it, or "".
 * @returns The symbol, with the kind as a lower-case word.
 */
function symbolOf(
  folder: vscode.WorkspaceFolder,
  name: string,
  kind: vscode.SymbolKind,
  uri: vscode.Uri,
  range: vscode.Range,
  container: string,
): LookupSymbol {
  return {
    name,
    kind: (vscode.SymbolKind[kind] ?? 'symbol').toLowerCase(),
    path: pathIn(folder, uri),
    line: range.start.line + 1,
    ...(container ? { container } : {}),
  };
}

/**
 * Flatten the outline of a file.
 *
 * @param folder The root folder.
 * @param uri The file.
 * @param symbols The outline: a tree of `DocumentSymbol`, or a flat list of `SymbolInformation`.
 * @param container The name of the symbol that holds `symbols`, or "".
 * @returns The symbols in the order of the outline, each with its container.
 */
function flatSymbols(
  folder: vscode.WorkspaceFolder,
  uri: vscode.Uri,
  symbols: (vscode.DocumentSymbol | vscode.SymbolInformation)[],
  container: string,
): LookupSymbol[] {
  return symbols.flatMap((symbol) => {
    if ('location' in symbol) {
      return [symbolOf(folder, symbol.name, symbol.kind, uri, symbol.location.range, symbol.containerName)];
    }
    const own = symbolOf(folder, symbol.name, symbol.kind, uri, symbol.selectionRange, container);
    const held = container ? `${container}.${symbol.name}` : symbol.name;
    return [own, ...flatSymbols(folder, uri, symbol.children, held)];
  });
}
