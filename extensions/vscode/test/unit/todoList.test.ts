// An agent's todo list in the opened tool row: steps with marks, not the JSON of the call. One
// test opens a long result in a headless browser (`inPage`) and is skipped without one.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { todoSteps } from '../../src/shared/chatModel';
import { applyEvents, initialViewState } from '../../src/shared/viewState';
import { renderItem, type Ctx } from '../../webview/items';
import { BROWSER, PAGE_TIMEOUT, inPage } from './webviewPage';

/** The few parts of a DOM element that rendering a tool row uses; `all` and `text` read the elements and their texts back. */
class FakeElement {
  className = '';
  textContent = '';
  dataset: Record<string, string> = {};
  attributes: Record<string, string> = {};
  children: FakeElement[] = [];

  constructor(readonly tag: string) {}

  get childElementCount(): number {
    return this.children.length;
  }

  setAttribute(name: string, value: string): void {
    this.attributes[name] = value;
  }

  append(...nodes: (FakeElement | string)[]): void {
    for (const node of nodes) {
      const child = typeof node === 'string' ? Object.assign(new FakeElement('#text'), { textContent: node }) : node;
      this.children.push(child);
    }
  }

  /** All elements below this one, in document order. */
  all(): FakeElement[] {
    return this.children.flatMap((child) => [child, ...child.all()]);
  }

  /** The text of this element and everything below it. */
  text(): string {
    return this.textContent + this.children.map((child) => child.text()).join('');
  }
}

const TODOS = [
  { content: 'Read the module', status: 'completed' },
  { content: 'Write the test', status: 'in_progress' },
  { content: 'Run it', status: 'pending' },
];

/** Render the opened row of one call. */
function openRow(name: string, input: Record<string, unknown>, result: { content: string; is_error: boolean }): FakeElement {
  const view = applyEvents(initialViewState(), [
    { method: 'tool.use', params: { tool_use_id: 't1', agent_id: null, name, input } },
    { method: 'tool.result', params: { tool_use_id: 't1', agent_id: null, ...result } },
  ]);
  const ctx = { view, openTools: new Set(['t1']), expanded: new Set(), held: () => ({ tools: new Set(), byAgent: {} }) } as unknown as Ctx;
  return renderItem({ id: 1, kind: 'tool', toolUseId: 't1' }, ctx) as unknown as FakeElement;
}

describe('the opened row of a todo list', () => {
  beforeEach(() => {
    vi.stubGlobal('document', {
      createElement: (tag: string) => new FakeElement(tag),
      createElementNS: (_ns: string, tag: string) => new FakeElement(tag),
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ['write_todos', TODOS],
    // Claude Code's tool has one more field per step.
    ['TodoWrite', TODOS.map((todo) => ({ ...todo, activeForm: `Doing: ${todo.content}` }))],
  ])('shows the steps of %s with their marks, once and without JSON', (name, todos) => {
    const body = openRow(name, { todos }, { content: '<todo_list>\n1. [x] Read the module\n</todo_list>', is_error: false }).children[1]!;
    const lines = body.all().filter((node) => node.tag === 'li');
    expect(lines.map((line) => [line.attributes.title, line.text()])).toEqual([
      ['done', '✓Read the module'],
      ['in progress', '▸Write the test'],
      ['open', '○Run it'],
    ]);
    expect(body.text()).toBe('✓Read the module▸Write the test○Run it');
  });

  it('shows why the call failed below the steps', () => {
    const body = openRow('write_todos', { todos: TODOS }, { content: 'refused by a rule', is_error: true }).children[1]!;
    expect(body.text()).toContain('○Run it');
    expect(body.text()).toContain('Result (error)refused by a rule');
  });

  it('keeps the JSON and the result of another tool with the same input', () => {
    const input = { todos: TODOS };
    const body = openRow('mcp__board__add', input, { content: 'added', is_error: false }).children[1]!;
    expect(body.text()).toContain(JSON.stringify(input, null, 2));
    expect(body.text()).toContain('added');
  });
});

describe.skipIf(!BROWSER)('a long result in the opened tool row', () => {
  it('is shown whole after "Show all" and cut again after "Show less"', { timeout: PAGE_TIMEOUT }, async () => {
    const content = Array.from({ length: 30 }, (_, i) => `line ${i + 1}`).join('\n');
    const seen = await inPage(
      `await import('./webview/main');
      send({ type: 'reset', state: input });
      await frame();
      document.querySelector('.tool-row').click();
      await frame();
      const shown = () => document.querySelector('.tool-result').textContent.split('\\n').length;
      const out = [shown()];
      for (let i = 0; i < 2; i++) {
        document.querySelector('[data-action="expand"]').click();
        await frame();
        out.push(shown(), document.querySelector('[data-action="expand"]').textContent);
      }
      return out;`,
      applyEvents(initialViewState(), [
        { method: 'bridge.status', params: { status: 'running' } },
        { method: 'ui.attached', params: { session_id: 's1', snapshot: { state: 'idle', workspace: '/w' }, events: [] } },
        { method: 'tool.use', params: { tool_use_id: 't1', agent_id: null, name: 'mcp__board__list', input: {} } },
        { method: 'tool.result', params: { tool_use_id: 't1', agent_id: null, content, is_error: false } },
      ]),
    );
    expect(seen).toEqual([12, 30, 'Show less', 12, 'Show all (30 lines)']);
  });
});

describe('todoSteps', () => {
  it('is null for anything that is no list of steps', () => {
    const later = [{ content: 'Read the module', status: 'later' }];
    for (const todos of [undefined, [], 'Read', [null], later, [{ status: 'pending' }], [...TODOS, { content: 'x' }]]) {
      expect(todoSteps({ name: 'write_todos', input: { todos } })).toBeNull();
    }
  });
});
