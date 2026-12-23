/**
 * Recording the user's own saves as diffs (agent/records/PLAN.md D253): the parts without
 * `vscode`, shared with the tests.
 *
 *     open / save / reload or revert (document not dirty) ──► SaveBases: base = document text
 *     onWillSaveTextDocument ── session attached? ── base (or, if unknown, the file on disk)
 *                                                     ──► before (kept per uri)
 *     onDidSaveTextDocument  ── before + document text ──► humanDiffParams ──► session.call
 *                                                          human_diffs.add {path, before, after}
 *     answer {recorded, file, reason} ──► SaveReports.line: one log line when the outcome
 *                                         differs from the previous save's
 *
 * Every save is sent while a session is attached, also after an answer that the feature is
 * off. The session's setting can change at any time, and no save may be lost meanwhile.
 *
 * The base is the text the user's buffer started from, not the file on disk at the save. If
 * Claude wrote the file while the buffer had unsaved edits, and the user overwrote it, the diff
 * shows only the user's own edits (D253).
 *
 * The session decides everything else (the setting, git-tracked files only, the file layout).
 */

import { relativePathWithin } from '../commentPayload';

/** The longest text the extension sends as `before` or `after` (the session's own limit). */
export const MAX_CHARS = 1_000_000;

/** The params of `human_diffs.add`. */
export interface HumanDiffParams {
  /** The file relative to the workspace folder, with "/" separators. */
  path: string;
  /** The text before the save, line ends as "\n". */
  before: string;
  /** The saved text, line ends as "\n". */
  after: string;
}

/**
 * The log lines about the session's answers to `human_diffs.add`, one per change of outcome.
 *
 * Each outcome is "recorded" or the session's reason for not recording ("off", "not tracked
 * by git", ...). A line is written when the outcome differs from the previous answer's, so a
 * session with the feature off logs once and not at every save. Example:
 *
 *     line("a.py", {enabled: false, reason: "off"})                    -> "... a.py not recorded: off"
 *     line("b.py", {enabled: false, reason: "off"})                    -> null
 *     line("a.py", {enabled: true, recorded: true, file: "agent/..."}) -> "... recorded as diffs again: a.py in agent/..."
 *
 * The word "again" is there only if an earlier save was not recorded.
 */
export class SaveReports {
  /** The outcome of the previous answer; null before the first one. */
  private last: string | null = null;

  /**
   * Return the log line for one answer, or null if its outcome equals the previous one.
   *
   * @param path The saved file, relative to the folder.
   * @param answer The session's answer (untrusted; anything that is not an object counts as
   *   an answer without a reason).
   * @returns The line, or null.
   */
  line(path: string, answer: unknown): string | null {
    const a = typeof answer === 'object' && answer !== null ? (answer as { recorded?: unknown; file?: unknown; reason?: unknown }) : {};
    const outcome = a.recorded === true ? 'recorded' : typeof a.reason === 'string' && a.reason ? a.reason : 'no reason given';
    if (outcome === this.last) return null;
    const again = this.last === null ? '' : ' again';
    this.last = outcome;
    if (outcome === 'recorded') return `[calu] your saves are recorded as diffs${again}: ${path} in ${typeof a.file === 'string' ? a.file : '?'}`;
    return `[calu] your save of ${path} was not recorded as a diff: ${outcome} (further saves with the same outcome are not logged)`;
  }
}

/**
 * Replace "\r\n" and lone "\r" by "\n".
 *
 * @param text Any text.
 * @returns The text with "\n" line ends only.
 */
export function normaliseLineEnds(text: string): string {
  return text.replace(/\r\n?/g, '\n');
}

/**
 * Build the params of `human_diffs.add` for one save, or decide that it is not sent.
 *
 * @param folder Absolute path of the workspace folder.
 * @param file Absolute path of the saved file.
 * @param before The text the document started from (`SaveBases`), or the file's text on disk
 *   before the save if that is not known; undefined if neither is known.
 * @param after The saved text.
 * @returns The params; null if the file is outside the folder, `before` is unknown, either
 *   text is longer than `MAX_CHARS`, or the texts are equal after normalising the line ends.
 *
 * Example: ("/w", "/w/doc/a.md", "a\r\n", "b\n") -> {path: "doc/a.md", before: "a\n", after: "b\n"}.
 */
export function humanDiffParams(folder: string, file: string, before: string | undefined, after: string): HumanDiffParams | null {
  if (before === undefined || before.length > MAX_CHARS || after.length > MAX_CHARS) return null;
  let path: string;
  try {
    path = relativePathWithin(folder, file);
  } catch {
    return null;
  }
  const old = normaliseLineEnds(before);
  const saved = normaliseLineEnds(after);
  if (old === saved) return null;
  return { path, before: old, after: saved };
}

/**
 * The text each open document started from: the text it had when it was last opened, saved,
 * reloaded from disk or reverted, without the user's unsaved edits since.
 *
 * Keys are document URIs as strings. A document opened with unsaved edits (e.g. restored by hot
 * exit) or longer than `MAX_CHARS` has no known base until its next save or reload. Example:
 *
 *     opened(k, "v1", false)
 *     clean(k, "v1x", true); dirtied(k, false)   // the user types "x"; Claude writes "v2" on disk
 *     base(k) == "v1"                            // the user overwrites: diff v1 -> v1x
 *     clean(k, "v2", true)                       // or the user reloads Claude's version instead
 *     base(k) == "v2"
 *
 * The first line for typing is what VSCode really sends: the first edit of a saved document
 * arrives as a change of its text with `isDirty` still false, exactly like a reload from disk.
 * Only the next event, without a change of the text, says that the document is dirty.
 */
export class SaveBases {
  private readonly texts = new Map<string, string>();
  /** The base before the last text change that came with `isDirty` false; undefined: unknown. */
  private readonly earlier = new Map<string, string | undefined>();

  /**
   * Take note of an opened document.
   *
   * @param key The document's URI.
   * @param text Its text.
   * @param dirty Whether it has unsaved edits already; then its base is unknown.
   */
  opened(key: string, text: string, dirty: boolean): void {
    if (dirty) this.texts.delete(key);
    else this.keep(key, text);
  }

  /**
   * Take note of a change event with `isDirty` false: a reload from disk, a revert, a save, an
   * undo back to the saved text, or the user's first edit. The text becomes the base; if the
   * event was a first edit, `dirtied` takes that back.
   *
   * @param key The document's URI.
   * @param text Its text now.
   * @param edited Whether the event has changes of the text.
   */
  clean(key: string, text: string, edited: boolean): void {
    if (edited) this.earlier.set(key, this.texts.get(key));
    else this.earlier.delete(key);
    this.keep(key, text);
  }

  /**
   * Take note of a change event with `isDirty` true. Without changes of the text it says that
   * the edit before it was the user's first one: the base is again the one before that edit.
   *
   * @param key The document's URI.
   * @param edited Whether the event has changes of the text.
   */
  dirtied(key: string, edited: boolean): void {
    if (!edited && this.earlier.has(key)) {
      const base = this.earlier.get(key);
      if (base === undefined) this.texts.delete(key);
      else this.texts.set(key, base);
    }
    this.earlier.delete(key);
  }

  /**
   * Take note of a save: the saved text becomes the base.
   *
   * @param key The document's URI.
   * @param text The saved text.
   */
  saved(key: string, text: string): void {
    this.earlier.delete(key);
    this.keep(key, text);
  }

  /**
   * Forget a closed document.
   *
   * @param key The document's URI.
   */
  closed(key: string): void {
    this.earlier.delete(key);
    this.texts.delete(key);
  }

  /**
   * Read a document's base.
   *
   * @param key The document's URI.
   * @returns The text the document started from, or undefined if it is not known.
   */
  base(key: string): string | undefined {
    return this.texts.get(key);
  }

  /**
   * Make a text the base; a text longer than `MAX_CHARS` is not kept (its save is not sent
   * anyway), so the base becomes unknown.
   *
   * @param key The document's URI.
   * @param text The new base.
   */
  private keep(key: string, text: string): void {
    if (text.length > MAX_CHARS) this.texts.delete(key);
    else this.texts.set(key, text);
  }
}

/** The offer of `ide.settings.set`: a related switch to turn on as well. */
export interface EnableOffer {
  /** The dotted key of the related switch, e.g. "traces.enabled". */
  key: string;
  /** The question to ask the user. */
  text: string;
}

/**
 * Read the offer from an `ide.settings.set` answer.
 *
 * @param result The answer.
 * @returns The offer, or null if the answer has none (or a malformed one).
 */
export function enableOffer(result: unknown): EnableOffer | null {
  if (typeof result !== 'object' || result === null) return null;
  const offer = (result as { offer?: unknown }).offer;
  if (typeof offer !== 'object' || offer === null) return null;
  const { key, text } = offer as { key?: unknown; text?: unknown };
  return typeof key === 'string' && key && typeof text === 'string' ? { key, text } : null;
}
