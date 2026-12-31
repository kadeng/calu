/**
 * Safe Markdown rendering of the chat webview.
 *
 *     text ──renderMarkdownHtml()──► HTML string        (pure; markdown-it, `html: false`)
 *          ──markdown()────────────► <div class="md">    + copy buttons on code blocks
 *                                                        + file links for known paths in `code`
 *                                                        + links for source references
 *                                                          (`src/app.py:12`, `sourceRefs.ts`)
 *                                                        + file links for `file://` links to
 *                                                          known paths, plain text for others
 *
 * markdown-it runs with `html: false`, so raw HTML in the source is escaped; its link validator
 * rejects `javascript:`, `vbscript:` and non-image `data:` URLs. Images are rendered as
 * plain links: loading remote images would let text from Claude or a checker send data to any
 * server (the webview's Content Security Policy blocks them as well). Links never navigate: the
 * click handler of `main.ts` turns a click into an `openLink` / `openFile` message.
 */

import MarkdownIt from 'markdown-it';
import { fileUrlPath, findSourceRefs, sourceRefHref } from '../src/shared/sourceRefs';
import { actionButton, el, icon, shown } from './dom';

const md = new MarkdownIt({ html: false, linkify: true, breaks: false });
// Only addresses with a scheme (https://...) become links: without one, linkify took file
// names such as "README.md", "lib.rs" or "hello.py" for web addresses (.md, .rs and .py are
// country domains). Such names become source references instead (`linkSourceRefs`).
md.linkify.set({ fuzzyLink: false });
// Antigravity writes every file it names as a link to "file:///...". The validator lets such a
// link through, and the rule below puts its path into `data-file`, so no `file:` address gets
// into the HTML. `markdown` then makes a file link or plain text of it (`linkFileUrls`).
const validLink = md.validateLink;
md.validateLink = (url) => validLink(url) || fileUrlPath(url) !== undefined;
md.renderer.rules.link_open = (tokens, idx, options, _env, self) => {
  const token = tokens[idx];
  const path = fileUrlPath(String(token.attrGet('href') ?? ''));
  if (path !== undefined) {
    token.attrSet('href', '#');
    token.attrSet('data-file', path);
  }
  return self.renderToken(tokens, idx, options);
};

/**
 * Render a Markdown image token as a link (markdown-it renderer rule).
 *
 * `file://` sources are placed in `data-file` with `href="#"` like `link_open`, so no `file:`
 * href enters the HTML and `linkFileUrls` handles them as known file links or plain text.
 *
 * @param tokens The token stream; `tokens[idx]` is the image token.
 * @param idx Index of the image token.
 * @returns HTML of a link to the image's source. Its text is "[image: <alt>]", escaped; the
 *   source stands in for the alt text when there is none.
 */
md.renderer.rules.image = (tokens, idx) => {
  const token = tokens[idx];
  const src = String(token.attrGet('src') ?? '');
  const alt = String(token.content || src);
  const filePath = fileUrlPath(src);
  if (filePath !== undefined) {
    return `<a href="#" data-file="${md.utils.escapeHtml(filePath)}">[image: ${md.utils.escapeHtml(alt)}]</a>`;
  }
  return `<a href="${md.utils.escapeHtml(src)}">[image: ${md.utils.escapeHtml(alt)}]</a>`;
};

/**
 * Render Markdown to HTML.
 *
 * @param text Markdown source (untrusted).
 * @returns HTML in which every "<" of the source is escaped; images are links.
 */
export function renderMarkdownHtml(text: string): string {
  // Markdown turns an entity such as `&#x202e;` into the character: made visible too.
  return shown(md.render(text));
}

/** Finds the file a text names: the absolute path and an optional 1-based line. */
export type FileResolver = (text: string) => { path: string; line?: number } | undefined;

/**
 * Render Markdown into a new div element.
 *
 * Side effects on the new element only: every code block gets a "Copy" button
 * (`data-action="copyCode"`); every link gets its target as tooltip; with `resolveFile`, an
 * inline `code` span that names a known file becomes a link with `data-action="openFile"`,
 * `data-path` and `data-line`. Source references (`src/app.py:12`) become file links
 * (`linkSourceRefs`). A `file://` link becomes such a link for a known file, else plain text
 * (`linkFileUrls`).
 *
 * @param text Markdown source (untrusted).
 * @param cls Class attribute of the div.
 * @param resolveFile Lookup of known files (see `lookupFile`). Without it no file is known: a code
 *   span becomes a link only if it is a source reference.
 * @returns The div with the rendered (escaped) HTML.
 */
export function markdown(text: string, cls: string, resolveFile?: FileResolver): HTMLElement {
  const div = el('div', cls);
  // Safe: markdown-it escapes raw HTML (`html: false`) and validates link targets.
  // Bidirectional control characters are made visible before rendering (`shown`), so they
  // cannot reorder a rendered command, path or link text.
  div.innerHTML = renderMarkdownHtml(shown(text));
  for (const pre of [...div.querySelectorAll('pre')]) {
    const wrap = el('div', 'code-block');
    pre.replaceWith(wrap);
    const copy = actionButton('', 'copyCode', { class: 'copy-button', title: 'Copy', 'aria-label': 'Copy code' });
    copy.append(icon('copy'));
    wrap.append(pre, copy);
  }
  for (const a of [...div.querySelectorAll('a')]) {
    a.title = a.getAttribute('href') ?? '';
  }
  linkFileUrls(div, resolveFile);
  if (resolveFile) linkFiles(div, resolveFile);
  linkSourceRefs(div);
  return div;
}

/**
 * Replace every link to a local file (`data-file`), in place: by a link that opens the file if
 * it is a known one, else by a span with the link's content and the path as tooltip. The class
 * `unknown-file` of that span keeps `linkFiles` and `linkSourceRefs` from making a link of its
 * text, which would open another file of that name.
 *
 * @param root The rendered Markdown.
 * @param resolveFile Lookup of known files; without it no file is known.
 * @returns Nothing.
 */
function linkFileUrls(root: HTMLElement, resolveFile?: FileResolver): void {
  for (const a of [...root.querySelectorAll<HTMLElement>('a[data-file]')]) {
    const path = a.dataset.file ?? '';
    const file = resolveFile?.(path);
    const shownAs = file ? openFileLink(file) : el('span', 'unknown-file', undefined, { title: path });
    shownAs.append(...a.childNodes);
    a.replaceWith(shownAs);
  }
}

/**
 * Create the link element that opens a known file.
 *
 * @param file The absolute path and an optional 1-based line.
 * @returns An empty `<a>` with `data-action="openFile"`, `data-path` and `data-line`.
 */
function openFileLink(file: { path: string; line?: number }): HTMLElement {
  const link = el('a', 'link file-link', undefined, {
    href: '#',
    'data-action': 'openFile',
    'data-path': file.path,
    title: file.line ? `Open file at line ${file.line}` : 'Open file',
  });
  if (file.line) link.dataset.line = String(file.line);
  return link;
}

/**
 * Turn source references (`src/app.py:12`, `docs/x.md`; see `sourceRefs.ts`) into links, in
 * place: in plain text, and an inline `code` span whose whole text is one reference. Text
 * inside a link, a code block or an `unknown-file` span (`linkFileUrls`) is left alone. A
 * link's `href` is the path with ":<line>"; the click handler of `main.ts` sends it as
 * `openLink`, and the host opens it only inside the workspace folder.
 *
 * @param root The rendered Markdown.
 * @returns Nothing.
 */
export function linkSourceRefs(root: HTMLElement): void {
  for (const code of [...root.querySelectorAll('code')]) {
    if (code.closest('pre, a, .unknown-file')) continue;
    const text = code.textContent ?? '';
    const [ref] = findSourceRefs(text);
    if (!ref || ref.start !== 0 || ref.end !== text.length) continue;
    const link = sourceLink(sourceRefHref(ref));
    code.replaceWith(link);
    link.append(code);
  }
  const walker = root.ownerDocument.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const texts: Text[] = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!(node.parentElement?.closest('a, pre, code, .unknown-file'))) texts.push(node as Text);
  }
  for (const node of texts) {
    const text = node.data;
    const refs = findSourceRefs(text);
    if (!refs.length) continue;
    const parts: Node[] = [];
    let at = 0;
    for (const ref of refs) {
      if (ref.start > at) parts.push(root.ownerDocument.createTextNode(text.slice(at, ref.start)));
      const link = sourceLink(sourceRefHref(ref));
      link.textContent = text.slice(ref.start, ref.end);
      parts.push(link);
      at = ref.end;
    }
    if (at < text.length) parts.push(root.ownerDocument.createTextNode(text.slice(at)));
    node.replaceWith(...parts);
  }
}

/**
 * Create the link element of one source reference.
 *
 * @param href The path with an optional ":<line>".
 * @returns An `<a>` with the classes `link file-link` and the target as tooltip.
 */
function sourceLink(href: string): HTMLAnchorElement {
  const link = el('a', 'link file-link', undefined, { href, title: `Open ${href}` });
  return link as HTMLAnchorElement;
}

/**
 * Turn inline code spans that name a known file into file links (in place). A span inside a link,
 * a code block or an `unknown-file` span (`linkFileUrls`) is left alone, and so is one with white
 * space or more than 300 characters, even if it names a known file.
 *
 * @param root The rendered Markdown.
 * @param resolveFile Lookup of known files.
 * @returns Nothing.
 */
function linkFiles(root: HTMLElement, resolveFile: FileResolver): void {
  for (const code of [...root.querySelectorAll('code')]) {
    if (code.closest('pre, a, .unknown-file')) continue;
    const text = code.textContent ?? '';
    if (text.length > 300 || /\s/.test(text)) continue;
    const file = resolveFile(text);
    if (!file) continue;
    const link = openFileLink(file);
    code.replaceWith(link);
    link.append(code);
  }
}
