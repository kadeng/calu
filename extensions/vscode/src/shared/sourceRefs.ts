/**
 * A source reference in chat text is a relative path with a known file extension and an
 * optional line, such as `src/app.py:12`, `src/app.py#L12`, `src/app.py#12` or `README.md`.
 * This module has no `vscode` import. The chat turns the references into links that open the
 * file at that line.
 *
 *     "see src/app.py:12 and docs/x.md"  ──findSourceRefs()──►  [{path: "src/app.py", line: 12},
 *                                                                {path: "docs/x.md"}]
 *
 * A reference must end in one of `SOURCE_EXTENSIONS`, and it must not be absolute
 * (`/etc/x.conf` and `C:\x.py` are left alone). The usual URLs and longer words are left alone
 * too; `SOURCE_REF` names the exceptions.
 * Whether the file exists is decided when the link is clicked. The host opens only files
 * inside the workspace folder. The JetBrains plugin uses the same pattern (`logic/Markdown.kt`),
 * except that its match also includes the end of a line range (`src/app.py#L1-L3`), and that it
 * takes no "#" into a path.
 */

/** File extensions that make a path a source reference (code, configuration and text files). */
export const SOURCE_EXTENSIONS = [
  'py', 'pyi', 'ipynb', 'c', 'h', 'cc', 'cpp', 'cxx', 'hh', 'hpp', 'hxx', 'rs', 'go', 'java',
  'kt', 'kts', 'scala', 'rb', 'php', 'cs', 'swift', 'm', 'mm', 'js', 'jsx', 'mjs', 'cjs', 'ts',
  'tsx', 'vue', 'svelte', 'html', 'htm', 'css', 'scss', 'sass', 'less', 'json', 'jsonc', 'yaml',
  'yml', 'toml', 'ini', 'cfg', 'conf', 'xml', 'md', 'rst', 'txt', 'sh', 'bash', 'zsh', 'ps1',
  'sql', 'proto', 'graphql', 'gradle', 'tf', 'lua', 'r', 'dart', 'ex', 'exs', 'erl', 'hs', 'ml',
  'clj', 'zig', 'nim', 'jl', 'cmake', 'mk', 'lock', 'csv', 'tsv',
];

/** What counts as a word character in a path, for a character class of a "u" pattern. */
const WORD = String.raw`\p{L}\p{M}\p{N}_`;

/**
 * The pattern matches one reference. A word character is a letter, a combining mark, a digit or "_"
 * of any script (`zahlung/überweisung.py`). Group 1 is the path, group 2 the line (or undefined).
 * The path may have a "#" inside (`docs/a#c.md`). It is not preceded by a word character, `.`, `/`, `\`, `:`, `@`, `#` or `-`. That rules
 * out absolute paths, e-mail addresses and the usual URLs, but not a path after another
 * character of a URL (`src/app.py` in `https://x.org/?file=src/app.py`). After the reference,
 * no word character, `/` or `\` may follow. A `.` may, so `foo.md` matches in `foo.md.bak`.
 */
export const SOURCE_REF = new RegExp(
  String.raw`(?<![${WORD}.\/\\:@#\-])((?:\.{1,2}\/)?(?:[${WORD}.\-][${WORD}.#\-]*\/)*[${WORD}\-][${WORD}.#\-]*\.(?:` +
    SOURCE_EXTENSIONS.join('|') +
    String.raw`))(?:(?::|#L?)(\d+)(?::\d+)?)?(?![${WORD}\/\\])`,
  'gu',
);

/** Matches a path that ends in one of `SOURCE_EXTENSIONS`. */
const SOURCE_FILE = new RegExp(String.raw`\.(?:${SOURCE_EXTENSIONS.join('|')})$`);

/** One reference found in a text. */
export interface SourceRef {
  /** Index of the first character of the reference (path and line) in the text. */
  start: number;
  /** Index after the last character of the reference. */
  end: number;
  /** The relative path as written, e.g. "src/app.py". */
  path: string;
  /** The 1-based line, if the reference names one. */
  line?: number;
}

/**
 * Find the source references in a text.
 *
 * @param text Any text (untrusted).
 * @returns The references in order; none overlap. A line of 0 is left out of its reference.
 */
export function findSourceRefs(text: string): SourceRef[] {
  const refs: SourceRef[] = [];
  for (const m of text.matchAll(SOURCE_REF)) {
    const start = m.index ?? 0;
    const line = m[2] !== undefined ? Number(m[2]) : undefined;
    refs.push({
      start,
      end: start + m[0].length,
      path: m[1],
      ...(line !== undefined && line >= 1 ? { line } : {}),
    });
  }
  return refs;
}

/**
 * Return the link target the host opens for a reference: the path, with ":<line>" if known.
 *
 * @param ref A reference of `findSourceRefs`.
 * @returns E.g. "src/app.py:12" or "docs/x.md".
 */
export function sourceRefHref(ref: SourceRef): string {
  return ref.line ? `${ref.path}:${ref.line}` : ref.path;
}

/**
 * Parse a link target into a path and a line: "src/a.py:12", "src/a.py#L12", "src/a.py#12".
 *
 * @param target A relative link target or a part of one. Nothing is decoded here.
 * @returns The path without the line part, and the 1-based line if one is given. A line below 1
 *   is not returned.
 */
export function splitLine(target: string): { path: string; line?: number } {
  const m = /^(.*?)(?::(\d+)(?::\d+)?|#L?(\d+)(?:-L?\d+)?)$/.exec(target);
  if (!m) return { path: target };
  const line = Number(m[2] ?? m[3]);
  return line >= 1 ? { path: m[1], line } : { path: m[1] };
}

/**
 * Read a relative link: which file it names, and at which line. Both hosts open a link with it.
 *
 *     "docs/a%23c.md#L40"  -> {path: "docs/a#c.md", line: 40}
 *     "src/a.py:12"        -> {path: "src/a.py", line: 12}
 *     "a.md#section"       -> {path: "a.md"}
 *     "docs/a#c.md:2"      -> {path: "docs/a#c.md", line: 2}
 *
 * The link is split while it is still encoded. So an encoded "?", "#" or ":" belongs to the
 * file name, and a plain one starts the query, the fragment or the line. A plain "#" belongs to
 * the name only if the target ends in one of `SOURCE_EXTENSIONS` and the part before the "#"
 * does not.
 *
 * @param href A relative link target, percent-encoded as in Markdown (untrusted).
 * @returns The decoded path without query and fragment, and the 1-based line if the fragment
 *   ("#L12", "#12", "#L12-L20") or else the end of the path (":12", ":12:4") names one.
 * @throws URIError if the path has a broken percent-encoding.
 */
export function linkTarget(href: string): { path: string; line?: number } {
  const hash = href.indexOf('#');
  const file = (hash < 0 ? href : href.slice(0, hash)).split('?')[0];
  const whole = splitLine(href);
  if (hash >= 0 && SOURCE_FILE.test(whole.path) && !SOURCE_FILE.test(file)) return { ...whole, path: decodeURIComponent(whole.path) };
  const { line } = splitLine(hash < 0 ? '' : href.slice(hash));
  if (line !== undefined) return { path: decodeURIComponent(file), line };
  const target = splitLine(file);
  return { ...target, path: decodeURIComponent(target.path) };
}

/**
 * Read a link to a local file as Antigravity writes it: "file:///work/src/a.py#L1-L3".
 *
 * @param href A link target (untrusted).
 * @returns The absolute path, with ":<line>" if the link names lines (the first one):
 *   "/work/src/a.py:1". `undefined` for every other target and for a broken encoding.
 */
export function fileUrlPath(href: string): string | undefined {
  const m = /^file:\/\/(\/[^?#]+)(?:#L(\d+)(?:-L?\d+)?)?$/i.exec(href);
  if (!m) return undefined;
  try {
    const path = decodeURIComponent(m[1]);
    return m[2] ? `${path}:${m[2]}` : path;
  } catch {
    return undefined;
  }
}

/**
 * Tell whether a whole link target is one source reference, e.g. "hello.py:12". Such a target
 * looks like a URL scheme ("hello.py:") to a plain scheme test, but names a workspace file.
 *
 * @param target A link target (untrusted).
 * @returns True if `findSourceRefs` finds exactly one reference that spans the whole target.
 */
export function isSourceRef(target: string): boolean {
  const found = findSourceRefs(target);
  return found.length === 1 && found[0].start === 0 && found[0].end === target.length;
}
