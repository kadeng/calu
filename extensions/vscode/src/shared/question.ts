/**
 * Code questions ("Ask Claude About This"): the state of one question thread and the texts it
 * shows (no `vscode` import; agent/records/notes/code-question-design.md).
 *
 *     ask(thread, "What does this do?") ──► askParams(thread, settings) ──► ide.question.ask
 *     ide.question.event {status | text} ──► onProgress(thread, event)
 *     the request's result               ──► onAnswer(thread, answer)
 *     the request's error                ──► onFailure(thread, message, stopped)
 *     every change                       ──► answerMarkdown(exchange, link) for the comment
 *
 * A thread belongs to the lines the user asked about. Its exchanges are the questions in order,
 * each with the answer as far as it is known. Only the last exchange can be running.
 */

import type { IdeQuestionAnswer, IdeQuestionAskParams } from '../bridgeProtocol';
import { findSourceRefs } from './sourceRefs';

/** The lines a thread is about. */
export interface QuestionPlace {
  /** The file, relative to the workspace folder, with "/" separators. */
  path: string;
  /** First and last line, 1-based; equal for the cursor's line. */
  startLine: number;
  endLine: number;
  /** The selected text, or the cursor's line. */
  text: string;
}

/** One question of a thread and its answer as far as it is known. */
export interface Exchange {
  question: string;
  /** "running" until the answer, a failure or a stop arrived. */
  state: 'running' | 'done' | 'failed' | 'stopped';
  /** The answer: complete when `state` is "done", else the text so far. */
  answer: string;
  /** While running: what the session does at the moment ("Reading src/a.py"). */
  status: string;
  /** For "failed": why there is no answer. */
  error: string;
  /** For "done": the model and the time it took, e.g. "claude-opus · 12 s". */
  note: string;
}

/** One question thread. */
export interface QuestionThread {
  /** The id the bridge knows the thread's session by. */
  id: string;
  place: QuestionPlace;
  exchanges: Exchange[];
}

/** The settings `calu.codeQuestion.*`. */
export interface QuestionSettings {
  /** Claude Code's model alias or id; "" uses the bridge's default. */
  model: string;
  /** The reasoning effort; "" uses Claude Code's default. */
  effort: string;
  /** Whether the session gets the editor's lookups. */
  lookups: boolean;
}

/** What the thread shows while a session starts and nothing was reported yet. */
export const STARTING = 'Starting a read-only session';

/**
 * Whether the thread's last question still waits for its answer.
 *
 * @param thread The thread.
 * @returns True if the last exchange is running.
 */
export function isRunning(thread: QuestionThread): boolean {
  return thread.exchanges.at(-1)?.state === 'running';
}

/**
 * Add a question to a thread, as running.
 *
 * @param thread The thread; it is changed.
 * @param question The user's question.
 * @returns The new exchange.
 * @throws Error if the thread's last question is still running.
 */
export function ask(thread: QuestionThread, question: string): Exchange {
  if (isRunning(thread)) throw new Error('The last question has no answer yet.');
  const exchange: Exchange = { question, state: 'running', answer: '', status: '', error: '', note: '' };
  thread.exchanges.push(exchange);
  return exchange;
}

/**
 * Build the params of `ide.question.ask` for the thread's running question. The place and the
 * earlier answered exchanges are always sent: the bridge uses them when it has to start a new
 * session for the thread.
 *
 * @param thread A thread whose last exchange is the question to send.
 * @param settings The settings; an empty model or effort is left out.
 * @returns The params.
 */
export function askParams(thread: QuestionThread, settings: QuestionSettings): IdeQuestionAskParams {
  const history = thread.exchanges
    .slice(0, -1)
    .filter((e) => e.state === 'done')
    .map((e) => ({ question: e.question, answer: e.answer }));
  const { place } = thread;
  return {
    question: thread.exchanges.at(-1)?.question ?? '',
    question_id: thread.id,
    path: place.path,
    start_line: place.startLine,
    end_line: place.endLine,
    text: place.text,
    history,
    ...(settings.model ? { model: settings.model } : {}),
    ...(settings.effort ? { effort: settings.effort } : {}),
    lookups: settings.lookups,
  };
}

/**
 * Take one `ide.question.event` into the thread's running question.
 *
 * @param thread The thread; its last exchange is changed if it is running.
 * @param event The event: "status" replaces the status, "text" the answer so far.
 * @returns True if the thread changed.
 */
export function onProgress(thread: QuestionThread, event: { type: string; text: string }): boolean {
  const exchange = thread.exchanges.at(-1);
  if (!exchange || exchange.state !== 'running') return false;
  if (event.type === 'status') exchange.status = event.text;
  else if (event.type === 'text') exchange.answer = event.text;
  else return false;
  return true;
}

/**
 * Take the complete answer into the thread's running question.
 *
 * @param thread The thread; its last exchange becomes "done".
 * @param answer The result of `ide.question.ask`.
 * @returns Nothing.
 */
export function onAnswer(thread: QuestionThread, answer: IdeQuestionAnswer): void {
  const exchange = thread.exchanges.at(-1);
  if (!exchange) return;
  exchange.state = 'done';
  exchange.answer = answer.answer;
  exchange.status = '';
  const seconds = Math.max(1, Math.round(answer.duration_ms / 1000));
  exchange.note = [answer.model, `${seconds} s`].filter(Boolean).join(' · ');
}

/**
 * End the thread's running question without an answer.
 *
 * @param thread The thread; its last exchange becomes "stopped" or "failed". The text so far
 *   is kept.
 * @param message Why there is no answer (shown for "failed").
 * @param stopped True if the user stopped the answer.
 * @returns Nothing.
 */
export function onFailure(thread: QuestionThread, message: string, stopped: boolean): void {
  const exchange = thread.exchanges.at(-1);
  if (!exchange) return;
  exchange.state = stopped ? 'stopped' : 'failed';
  exchange.status = '';
  exchange.error = stopped ? '' : message;
}

/**
 * Describe the lines a thread is about, for prompts and labels.
 *
 * @param place The place.
 * @returns E.g. "src/a.py, line 12" or "src/a.py, lines 3-5".
 */
export function describePlace(place: QuestionPlace): string {
  return place.endLine > place.startLine
    ? `${place.path}, lines ${place.startLine}-${place.endLine}`
    : `${place.path}, line ${place.startLine}`;
}

/**
 * Resolve a place an answer names to a link target.
 *
 * @param path The path as written in the answer, relative to the workspace folder.
 * @param line The 1-based line, if the answer names one.
 * @returns The link's target (a URI), or `undefined` if the path is no file of the folder.
 */
export type PlaceLink = (path: string, line: number | undefined) => string | undefined;

/**
 * Turn the places an answer names (`src/a.py:12`) into Markdown links.
 *
 * Fenced code blocks are left alone. A reference in a code span becomes a link only if it is
 * the whole span. A reference that is already part of a link is left alone.
 *
 * @param markdown The answer.
 * @param link Resolves a place; a place it does not resolve stays text.
 * @returns The answer with links.
 */
export function linkPlaces(markdown: string, link: PlaceLink): string {
  let fenced = false;
  return markdown
    .split('\n')
    .map((line) => {
      if (/^\s*(```|~~~)/.test(line)) {
        fenced = !fenced;
        return line;
      }
      if (fenced) return line;
      // Odd parts are code spans, even parts the text between them.
      return line
        .split(/(`[^`]*`)/)
        .map((part, index) => (index % 2 === 1 ? linkSpan(part, link) : linkText(part, link)))
        .join('');
    })
    .join('\n');
}

/**
 * Link a code span that is exactly one reference.
 *
 * @param span The span with its backticks.
 * @param link Resolves a place.
 * @returns The linked span, or the span as it was.
 */
function linkSpan(span: string, link: PlaceLink): string {
  const inner = span.slice(1, -1);
  const refs = findSourceRefs(inner);
  if (refs.length !== 1 || refs[0].start !== 0 || refs[0].end !== inner.length) return span;
  const target = link(refs[0].path, refs[0].line);
  return target ? `[${span}](${target})` : span;
}

/**
 * Link the references in text outside code.
 *
 * @param text A piece of a line without code spans.
 * @param link Resolves a place.
 * @returns The text with links.
 */
function linkText(text: string, link: PlaceLink): string {
  let out = '';
  let at = 0;
  for (const ref of findSourceRefs(text)) {
    const before = text[ref.start - 1];
    if (before === '[' || before === '(') continue;
    const target = link(ref.path, ref.line);
    if (!target) continue;
    out += `${text.slice(at, ref.start)}[${text.slice(ref.start, ref.end)}](${target})`;
    at = ref.end;
  }
  return out + text.slice(at);
}

/**
 * Close a code fence that a text leaves open, so that what is written after the text is not
 * shown as code. An answer that is still being written often ends inside a fence.
 *
 * A fence opens with a line of three or more backticks or tildes. It closes with a line of at
 * least as many of the same character and nothing else, as CommonMark has it.
 *
 * @param markdown The text.
 * @returns The text, with a closing fence line appended if a fence was open at its end.
 */
export function closeFences(markdown: string): string {
  let open: string | undefined;
  for (const line of markdown.split('\n')) {
    const fence = /^\s*(`{3,}|~{3,})(.*)$/.exec(line);
    if (!fence) continue;
    if (open === undefined) open = fence[1];
    else if (fence[1][0] === open[0] && fence[1].length >= open.length && !fence[2].trim()) open = undefined;
  }
  return open === undefined ? markdown : `${markdown}\n${open}`;
}

/**
 * Write the Markdown of an exchange's answer comment.
 *
 * @param exchange The exchange.
 * @param link Resolves the places a complete answer names (`linkPlaces`).
 * @returns While running: the text so far and what the session does, in italics. When done: the
 *   answer with links and a line with the model and the time. When stopped: the text so far and
 *   "Stopped." When failed: the reason. A code fence the text leaves open is closed before the
 *   line that follows it (`closeFences`).
 */
export function answerMarkdown(exchange: Exchange, link: PlaceLink): string {
  const soFar = closeFences(exchange.answer.trim());
  switch (exchange.state) {
    case 'running': {
      const status = `_${exchange.status || STARTING}…_`;
      return soFar ? `${soFar}\n\n${status}` : status;
    }
    case 'done': {
      const answer = linkPlaces(soFar || '(The session gave an empty answer.)', link);
      return exchange.note ? `${answer}\n\n_${exchange.note}_` : answer;
    }
    case 'stopped':
      return soFar ? `${soFar}\n\n_Stopped._` : '_Stopped._';
    case 'failed':
      return `**No answer.** ${exchange.error || 'The session failed.'}`;
  }
}

/**
 * Find a symbol's name in a line, for a lookup that names a line and a symbol.
 *
 * @param lineText The line's text.
 * @param symbol The name as the session wrote it; of a dotted name the last part counts.
 * @returns The 0-based column where the name starts: its first occurrence as a whole word,
 *   else its first occurrence; `undefined` if the line does not contain it.
 */
export function symbolColumn(lineText: string, symbol: string): number | undefined {
  const name = symbol.trim().split(/[.:]+/).filter(Boolean).at(-1) ?? '';
  if (!name) return undefined;
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const word = new RegExp(`(?<![\\w$])${escaped}(?![\\w$])`).exec(lineText);
  if (word) return word.index;
  const anywhere = lineText.indexOf(name);
  return anywhere >= 0 ? anywhere : undefined;
}

/**
 * Cut a list of lookup results to a size a session can read.
 *
 * @param items The results.
 * @param max The most that are kept.
 * @returns The kept items, and whether some were left out.
 */
export function capped<T>(items: T[], max: number): { items: T[]; truncated: boolean } {
  return { items: items.slice(0, max), truncated: items.length > max };
}
