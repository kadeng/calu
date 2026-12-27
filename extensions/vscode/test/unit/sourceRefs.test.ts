// Source references in chat text become links that open the file at a line.
import { describe, expect, it } from 'vitest';
import { fileUrlPath, findSourceRefs, linkTarget, sourceRefHref, splitLine } from '../../src/shared/sourceRefs';
import { applyEvents, initialViewState } from '../../src/shared/viewState';
import { BROWSER, PAGE_TIMEOUT, inPage } from './webviewPage';

/** Return the references of a text as "path" or "path:line" strings. */
function refs(text: string): string[] {
  return findSourceRefs(text).map(sourceRefHref);
}

describe('fileUrlPath', () => {
  it('reads the file links Antigravity writes, with the first of the lines they name', () => {
    expect(fileUrlPath('file:///work/demo/greeter.py')).toBe('/work/demo/greeter.py');
    expect(fileUrlPath('file:///work/demo/greeter.py#L1-L3')).toBe('/work/demo/greeter.py:1');
    expect(fileUrlPath('file:///work/a%20b/x.py#L12')).toBe('/work/a b/x.py:12');
  });

  it('takes no other link', () => {
    for (const href of ['https://example.org/a.py#L1', 'file://server/share/a.py', '/work/a.py', 'javascript:alert(1)', 'file:///a%E0.py']) {
      expect(fileUrlPath(href)).toBeUndefined();
    }
  });
});

describe('findSourceRefs', () => {
  it('finds relative paths with a known extension, with or without a line', () => {
    expect(refs('See src/app.py:12 and docs/guide.md.')).toEqual(['src/app.py:12', 'docs/guide.md']);
    expect(refs('the bug is in lib/parse.rs:7:3, see main.go')).toEqual(['lib/parse.rs:7', 'main.go']);
    expect(refs('src/app.py#L12 and src/app.py#40')).toEqual(['src/app.py:12', 'src/app.py:40']);
    expect(refs('(config/settings.yaml), "./run.sh", ../x/y.ts:3')).toEqual([
      'config/settings.yaml',
      './run.sh',
      '../x/y.ts:3',
    ]);
  });

  it('takes the letters of every script as part of a name', () => {
    expect(refs('In billing/überweisung.py:3, конфиг/настройка.toml and café.md')).toEqual([
      'billing/überweisung.py:3', 'конфиг/настройка.toml', 'café.md',
    ]);
    expect(refs('/tmp/größe.py x@überall.py')).toEqual([]);
  });

  it('keeps the positions, so that the text around a reference stays as it is', () => {
    const text = 'open hello_world.py:1293 now';
    const [ref] = findSourceRefs(text);
    expect(text.slice(ref.start, ref.end)).toBe('hello_world.py:1293');
    expect(ref).toMatchObject({ path: 'hello_world.py', line: 1293 });
  });

  it('leaves URLs, absolute paths, e-mail addresses and unknown extensions alone', () => {
    expect(refs('https://example.org/src/app.py:12')).toEqual([]);
    expect(refs('/etc/nginx/nginx.conf and C:\\code\\app.py')).toEqual([]);
    expect(refs('mail jane@example.md')).toEqual([]);
    expect(refs('version 1.2.3, picture.png, archive.tar.gz, e.g. this')).toEqual([]);
    expect(refs('app.pyc and app.py_old')).toEqual([]);
  });

  it('takes a "#" inside a path as part of the name, and links no rest of a name after one', () => {
    expect(refs('see docs/a#c.md:3 and a#b/c.py#L4')).toEqual(['docs/a#c.md:3', 'a#b/c.py:4']);
    expect(refs('/etc/a#c.md:3')).toEqual([]);
  });

  it('drops a line 0', () => {
    expect(findSourceRefs('a.py:0')).toEqual([{ start: 0, end: 6, path: 'a.py' }]);
  });
});

describe('splitLine', () => {
  it('reads ":line", "#Lline" and "#line"', () => {
    expect(splitLine('src/a.py:12')).toEqual({ path: 'src/a.py', line: 12 });
    expect(splitLine('src/a.py:12:4')).toEqual({ path: 'src/a.py', line: 12 });
    expect(splitLine('src/a.py#L12')).toEqual({ path: 'src/a.py', line: 12 });
    expect(splitLine('src/a.py#L12-L20')).toEqual({ path: 'src/a.py', line: 12 });
    expect(splitLine('src/a.py#12')).toEqual({ path: 'src/a.py', line: 12 });
    expect(splitLine('src/a.py')).toEqual({ path: 'src/a.py' });
  });
});

describe('a click on a source reference', () => {
  it('builds the openLink message for a bare file name with a line, which a scheme test would take for "hello.py:"', async () => {
    const { linkMessage } = await import('../../src/shared/chatModel');
    expect(linkMessage('hello_world.py:1293')).toEqual({ type: 'openLink', href: 'hello_world.py:1293' });
    expect(linkMessage('src/app.py#L12')).toEqual({ type: 'openLink', href: 'src/app.py#L12' });
    expect(linkMessage('vscode:extension/x')).toBeUndefined();
  });
});

describe.skipIf(!BROWSER)('the files a rendered message names', () => {
  it('leaves a file link to an unknown file as text, whatever its text names', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `const { markdown } = await import('./webview/markdown');
      const known = (text) => (text === 'a.py' ? { path: '/w/a.py' } : undefined);
      return input.map((text) => {
        const root = markdown(text, 'md', known);
        return [...root.querySelectorAll('a, [title]')].map((node) => [node.tagName, node.dataset.path ?? node.getAttribute('href'), node.title, node.textContent]);
      });`,
      [
        '[b.py](file:///w/sub/b.py)',
        '[`b.py`](file:///w/sub/b.py#L3)',
        // Another file of that name is known.
        '[`a.py`](file:///w/sub/a.py)',
        // Beside such a link, references still become links.
        '[b.py](file:///w/sub/b.py), c.py and `a.py`',
      ],
    );
    expect(seen).toEqual([
      [['SPAN', null, '/w/sub/b.py', 'b.py']],
      [['SPAN', null, '/w/sub/b.py:3', 'b.py']],
      [['SPAN', null, '/w/sub/a.py', 'a.py']],
      [
        ['SPAN', null, '/w/sub/b.py', 'b.py'],
        ['A', 'c.py', 'Open c.py', 'c.py'],
        ['A', '/w/a.py', 'Open file', 'a.py'],
      ],
    ]);
  });

  it('links a file in a finished message once a tool call names it, and renders no other message again', { timeout: PAGE_TIMEOUT }, async () => {
    const said = applyEvents(initialViewState(), [
      { method: 'assistant.text', params: { agent_id: null, text: 'See `Makefile` and [m](file:///w/sub/m.txt).' } },
      { method: 'turn.result', params: {} },
      { method: 'assistant.text', params: { agent_id: null, text: 'Nothing to `link`.' } },
      { method: 'turn.result', params: {} },
    ]);
    const read = (id: string, path: string) => ({ method: 'tool.files', params: { tool_use_id: id, agent_id: null, files: [{ raw: path, path }] } });
    const first = applyEvents(said, [read('t1', '/w/Makefile')]);
    const seen = await inPage(
      `const { itemDeps, renderItem } = await import('./webview/items');
      const { buildFileIndex } = await import('./src/shared/chatModel');
      const items = input[0].items.main.filter((item) => item.kind === 'assistant');
      const kept = items.map(() => ({ deps: [], links: [] }));
      return input.map((view) => {
        const index = buildFileIndex(view.tools);
        const ctx = { view, expanded: new Set(), fileIndex: () => index };
        return items.map((item, i) => {
          const deps = itemDeps(item, ctx);
          const same = deps.length === kept[i].deps.length && deps.every((dep, n) => dep === kept[i].deps[n]);
          if (!same) kept[i] = { deps, links: [...renderItem(item, ctx).querySelectorAll('a')].map((a) => a.dataset.path) };
          return [same ? 'kept' : 'rendered', ...kept[i].links];
        });
      });`,
      [
        said,
        said,
        first,
        applyEvents(first, [read('t2', '/w/other.txt')]),
        applyEvents(first, [read('t2', '/w/sub/m.txt')]),
        applyEvents(first, [read('t2', '/v/Makefile')]),
      ],
    );
    expect(seen).toEqual([
      [['rendered'], ['rendered']],
      [['kept'], ['kept']],
      [['rendered', '/w/Makefile'], ['kept']],
      [['kept', '/w/Makefile'], ['kept']],
      [['rendered', '/w/Makefile', '/w/sub/m.txt'], ['kept']],
      // Two files of that name: the name is ambiguous again.
      [['rendered'], ['kept']],
    ]);
  });
});

describe('linkTarget', () => {
  it('keeps an encoded "#", "?" or ":" in the file name and reads the line from the fragment', () => {
    expect(linkTarget('docs/a%23c.md#L40')).toEqual({ path: 'docs/a#c.md', line: 40 });
    expect(linkTarget('a%23b.md#section')).toEqual({ path: 'a#b.md' });
    expect(linkTarget('a%23L7')).toEqual({ path: 'a#L7' });
    expect(linkTarget('a%3A12%3F#L4-L9')).toEqual({ path: 'a:12?', line: 4 });
    expect(linkTarget('a%3A12')).toEqual({ path: 'a:12' });
  });

  it('takes a plain "#" as part of the name if only the whole target is a source file', () => {
    expect(linkTarget('docs/a#c.md:2')).toEqual({ path: 'docs/a#c.md', line: 2 });
    expect(linkTarget('docs/a#c%20d.md#L40')).toEqual({ path: 'docs/a#c d.md', line: 40 });
    expect(linkTarget('a.md#b.md')).toEqual({ path: 'a.md' });
    expect(linkTarget('Makefile#section')).toEqual({ path: 'Makefile' });
  });

  it('reads the links of a chat text as before', () => {
    expect(linkTarget('src/a.py')).toEqual({ path: 'src/a.py' });
    expect(linkTarget('src/a.py:12:4')).toEqual({ path: 'src/a.py', line: 12 });
    expect(linkTarget('src/a.py#12')).toEqual({ path: 'src/a.py', line: 12 });
    expect(linkTarget('src/a.py#L0')).toEqual({ path: 'src/a.py' });
    expect(linkTarget('a.md#section')).toEqual({ path: 'a.md' });
    expect(linkTarget('a%20b.md?plain=1#L3')).toEqual({ path: 'a b.md', line: 3 });
    expect(() => linkTarget('a%E0.md')).toThrow(URIError);
  });
});
