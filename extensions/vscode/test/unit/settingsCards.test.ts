// The cards and rows of the settings dialog as DOM: what a card shows, what it sends, and what
// survives a rebuild.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { IdeModelsResult, IdeTemporaryRule, ModelPreset } from '../../src/bridgeProtocol';
import { EDITOR_SETTINGS } from '../../src/shared/editorSettings';
import type { SettingsData, SettingsWebviewMessage } from '../../src/shared/settingsMessages';
import { rowView } from '../../src/shared/settingsModel';
import { renderAgentsCard, renderHonestyCard, renderModelsCard, renderRulesCard, renderSpectatorCard, type CardHost, type CardState } from '../../webview/settingsCards';
import { createRow, failRow, updateRow, type RowHost } from '../../webview/settingsRows';

/** The parts of a DOM element that the settings webview uses. */
class FakeElement {
  value = '';
  checked = false;
  disabled = false;
  hidden = false;
  open = false;
  title = '';
  tabIndex = 0;
  parent: FakeElement | null = null;
  children: FakeElement[] = [];
  private own = '';
  private readonly classes = new Set<string>();
  private readonly attributes = new Map<string, string>();
  private readonly listeners = new Map<string, ((event: unknown) => void)[]>();

  constructor(readonly tag: string) {}

  set className(value: string) {
    this.classes.clear();
    for (const name of value.split(/\s+/).filter(Boolean)) this.classes.add(name);
  }

  readonly classList = {
    add: (name: string) => this.classes.add(name),
    contains: (name: string) => this.classes.has(name),
    toggle: (name: string, on: boolean) => (on ? this.classes.add(name) : this.classes.delete(name)),
  };

  /** Like a browser: setting the text removes the children. */
  set textContent(value: string) {
    this.children = [];
    this.own = value;
  }

  get textContent(): string {
    return this.own + this.children.map((child) => child.textContent).join('');
  }

  get childElementCount(): number {
    return this.children.filter((child) => child.tag !== '#text').length;
  }

  get firstElementChild(): FakeElement | null {
    return this.children.find((child) => child.tag !== '#text') ?? null;
  }

  setAttribute(name: string, value: string): void {
    this.attributes.set(name, value);
    if (name === 'value') this.value = value;
  }

  getAttribute(name: string): string | null {
    return this.attributes.get(name) ?? null;
  }

  removeAttribute(name: string): void {
    this.attributes.delete(name);
  }

  appendChild(node: FakeElement): FakeElement {
    node.parent = this;
    this.children.push(node);
    return node;
  }

  replaceWith(node: FakeElement): void {
    if (!this.parent) return;
    this.parent.children[this.parent.children.indexOf(this)] = node;
    node.parent = this.parent;
    this.parent = null;
  }

  contains(node: FakeElement | null): boolean {
    return node !== null && (node === this || this.children.some((child) => child.contains(node)));
  }

  querySelector(selector: string): FakeElement | null {
    return this.all().find((node) => node.classes.has(selector.slice(1))) ?? null;
  }

  addEventListener(type: string, listener: (event: unknown) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  /** Call the listeners of an event. */
  fire(type: string): void {
    for (const listener of this.listeners.get(type) ?? []) listener({ key: '', preventDefault: () => undefined });
  }

  /** All elements below this one, in document order. */
  all(): FakeElement[] {
    return this.children.flatMap((child) => [child, ...child.all()]);
  }

  /** The element with a `data-testid`; throws if there is none. */
  byId(testid: string): FakeElement {
    const found = this.all().find((node) => node.getAttribute('data-testid') === testid);
    if (!found) throw new Error(`no element ${testid}`);
    return found;
  }

  /** Enter a value as the user does: type it, then leave the field. */
  enter(value: string): void {
    this.value = value;
    this.fire('input');
    this.fire('change');
  }
}

const fakeDocument = {
  activeElement: null as FakeElement | null,
  createElement: (tag: string) => new FakeElement(tag),
  createElementNS: (_ns: string, tag: string) => new FakeElement(tag),
  createTextNode: (text: string) => Object.assign(new FakeElement('#text'), { textContent: text }),
};

beforeEach(() => {
  fakeDocument.activeElement = null;
  vi.stubGlobal('document', fakeDocument);
  vi.stubGlobal(
    'Option',
    class extends FakeElement {
      constructor(text: string, value: string) {
        super('option');
        this.textContent = text;
        this.value = value;
      }
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

const PRESETS: ModelPreset[] = [
  { id: 'haiku', label: 'Anthropic · Haiku', group: 'Anthropic', model: 'anthropic:haiku', note: 'key' },
  { id: 'sonnet', label: 'Anthropic · Sonnet', group: 'Anthropic', model: 'anthropic:sonnet', note: 'key' },
];

/** A `data` message with the given parts. */
function dataWith(parts: Partial<SettingsData>): SettingsData {
  return { project: null, settings: null, presets: null, status: null, serverHelp: null, rootInstallCommand: '', problems: [], ...parts };
}

/** A fresh card state. */
function freshState(): CardState {
  return { open: {}, errors: {}, draftPreset: '', draftCustom: '', draftEffort: '' };
}

/** A card host that records the messages. */
function recordingHost(): { host: CardHost; sent: SettingsWebviewMessage[] } {
  const sent: SettingsWebviewMessage[] = [];
  const host: CardHost = {
    post: (message) => sent.push(message),
    commit: () => undefined,
    view: () => undefined,
    reveal: () => undefined,
    project: () => null,
    changed: () => undefined,
  };
  return { host, sent };
}

/** Whether an error line is open, and its text. */
function errorOf(card: FakeElement, id: string): [boolean, string] {
  const text = card.byId(`${id}-error`);
  return [text.parent!.classList.contains('shown'), text.textContent];
}

describe('"Use one model for everything"', () => {
  const presets: IdeModelsResult = {
    presets: PRESETS,
    roles: [
      { key: 'command_checker.model', label: 'Command checker', model: 'anthropic:haiku' },
      { key: 'traces.redactor_model', label: 'Trace redaction agent', model: 'anthropic:haiku' },
    ],
    claude: { model: null, effort: null, use_bedrock: false },
    default_model: 'anthropic:haiku',
  } as IdeModelsResult;

  it("says what happens to the checkers' effort, which it sets or removes", () => {
    const { host, sent } = recordingHost();
    const card = renderModelsCard(dataWith({ presets }), freshState(), host) as unknown as FakeElement;
    const effort = card.byId('models-effort');
    expect(effort.children[0].textContent).toBe("Provider's default");
    expect(card.all().find((node) => node.getAttribute('for') === 'use-one-effort')?.textContent).toBe('Checker effort');

    card.byId('preset-sonnet').fire('click');
    expect(card.byId('models-confirm').textContent).toContain("Set all 2 roles to Anthropic · Sonnet and remove the checkers' stored effort?");
    effort.enter('high');
    expect(card.byId('models-confirm').textContent).toContain("Set all 2 roles to Anthropic · Sonnet and the checkers' effort to high?");
    card.byId('models-apply').fire('click');
    expect(sent).toEqual([{ type: 'setAllModels', model: 'anthropic:sonnet', effort: 'high', project: null }]);
  });

  it('says in a project that the global effort applies when none is chosen', () => {
    const { host, sent } = recordingHost();
    host.project = () => 'shop';
    const card = renderModelsCard(dataWith({ project: 'shop', presets }), freshState(), host) as unknown as FakeElement;
    expect(card.byId('models-effort').children[0].textContent).toBe('Global effort');

    card.byId('preset-sonnet').fire('click');
    expect(card.byId('models-confirm').textContent).toContain(
      "Set all 2 roles to Anthropic · Sonnet and remove the checkers' effort stored for this project, so that the global one applies?",
    );
    card.byId('models-apply').fire('click');
    expect(sent).toEqual([{ type: 'setAllModels', model: 'anthropic:sonnet', project: 'shop' }]);
  });

  it('names the trace redaction agent among the roles', () => {
    const card = renderModelsCard(dataWith({ presets }), freshState(), recordingHost().host) as unknown as FakeElement;
    expect(card.textContent).toContain('the summarizer, the trace redaction agent and the honesty reviewer');
  });
});

describe('the Coding agents card', () => {
  const models: ModelPreset[] = [
    { id: 'default', label: 'Default', group: 'Default', model: '', note: 'none' },
    { id: 'sol', label: 'OpenAI · Sol', group: 'OpenAI', model: 'openai:sol', note: 'Needs OPENAI_API_KEY in the key file.' },
    { id: 'savant', label: 'SubQ · Savant', group: 'SubQ', model: 'subq:savant', note: 'Needs SUBQ_API_KEY in the key file.' },
  ];

  /** The card of a dialog with these settings, and what it stores. */
  function agentsCard(values: Record<string, unknown>): { card: FakeElement; stored: [string, unknown][] } {
    const stored: [string, unknown][] = [];
    const { host } = recordingHost();
    host.commit = (key, value) => stored.push([key, value]);
    host.view = (key) => {
      if (!(key in values)) return undefined;
      const kind = key === 'harness' ? 'choice' : key === 'pydantic_ai.model' ? 'model' : 'text';
      return rowView({ key, kind, choices: kind === 'choice' ? ['claude', 'pydantic_ai'] : [], type: '', default: '', description: '', value: values[key], is_set: true });
    };
    return { card: renderAgentsCard(freshState(), host, models) as unknown as FakeElement, stored };
  }

  it("chooses the model of calu's own agent beside its switch, and says which key the model needs", () => {
    const { card, stored } = agentsCard({ harness: 'claude', 'claude.model': 'opus', 'pydantic_ai.model': 'subq:savant' });
    const picker = card.byId('agent-pydantic_ai-model');
    expect(picker.value).toBe('subq:savant');
    expect(card.byId('agent-pydantic_ai-model-needs').textContent).toBe('Needs SUBQ_API_KEY in the key file.');
    expect(card.textContent).toContain('OpenAI · Sol');

    picker.value = 'openai:sol';
    picker.fire('change');
    picker.value = '';
    picker.fire('change');
    expect(stored).toEqual([['pydantic_ai.model', 'openai:sol'], ['pydantic_ai.model', null]]);
    // Claude Code names its models itself; its card "Models" has them.
    expect(() => card.byId('agent-claude-model')).toThrow('no element');
  });

  it('keeps a model that is not on the list, without a word about its key', () => {
    const { card } = agentsCard({ harness: 'claude', 'pydantic_ai.model': 'ollama:qwen' });
    expect(card.byId('agent-pydantic_ai-model-custom').value).toBe('ollama:qwen');
    expect(card.byId('agent-pydantic_ai-model-needs').textContent).toBe('');
  });
});

describe('the Spectator mode card', () => {
  const editor = EDITOR_SETTINGS.map((spec) => ({ key: spec.key, value: spec.fallback }));

  it('refuses an emptied number field at once instead of storing 0, and takes a typed 0', () => {
    const { host, sent } = recordingHost();
    const card = renderSpectatorCard(dataWith({ editor }), freshState(), host) as unknown as FakeElement;
    const queue = card.byId('editor-spectator.maxQueue');
    queue.enter('');
    expect(sent).toEqual([]);
    expect(errorOf(card, 'spectator')).toEqual([true, 'Diffs before the agents wait: a whole number of at least 0.']);
    queue.enter('0');
    expect(sent).toEqual([{ type: 'editorSet', key: 'calu.spectator.maxQueue', value: 0 }]);
    expect(errorOf(card, 'spectator')).toEqual([false, '']);
  });

  it('shows at once that a number is below the minimum', () => {
    const { host, sent } = recordingHost();
    const card = renderSpectatorCard(dataWith({ editor }), freshState(), host) as unknown as FakeElement;
    card.byId('editor-spectator.minSeconds').enter('0');
    expect(sent).toEqual([]);
    expect(errorOf(card, 'spectator')).toEqual([true, 'Seconds per diff: a number of at least 1.']);
  });
});

describe('the Temporary rules card', () => {
  /** A listed rule. */
  const rule = (id: number, text: string): IdeTemporaryRule =>
    ({ id, text, scope: 'session', project: null, expires_at: '2026-12-24T00:00:00Z', applies: true }) as IdeTemporaryRule;
  const listed = (...rules: IdeTemporaryRule[]): SettingsData => dataWith({ rules: { rules } as SettingsData['rules'] });
  /** What the form shows: text, duration and scope. */
  const form = (card: FakeElement): string[] => ['rule-text', 'rule-duration', 'rule-scope'].map((id) => card.byId(id).value);

  it('shows at once that the text is missing', () => {
    const { host, sent } = recordingHost();
    const card = renderRulesCard(listed(), freshState(), host) as unknown as FakeElement;
    card.byId('rule-text').enter('  ');
    card.byId('rule-add').fire('click');
    expect(sent).toEqual([]);
    expect(errorOf(card, 'rules')).toEqual([true, 'A rule needs a text.']);
  });

  it.each(['2 hours', '30', 'h', '1w'])('refuses the duration "%s", which the host would drop without an answer', (written) => {
    const { host, sent } = recordingHost();
    const card = renderRulesCard(listed(), freshState(), host) as unknown as FakeElement;
    card.byId('rule-text').enter('Claude may run the tests');
    card.byId('rule-duration').enter(written);
    card.byId('rule-add').fire('click');
    expect(sent).toEqual([]);
    expect(errorOf(card, 'rules')).toEqual([true, 'The duration is a number with m, h or d, for example 30m, 2h or 1d.']);

    card.byId('rule-duration').enter(' 2H ');
    card.byId('rule-add').fire('click');
    expect(sent).toEqual([{ type: 'ruleAdd', text: 'Claude may run the tests', duration: '2H', scope: 'session' }]);
    expect(errorOf(card, 'rules')).toEqual([false, '']);
  });

  it('uses one day for an empty duration', () => {
    const { host, sent } = recordingHost();
    const card = renderRulesCard(listed(), freshState(), host) as unknown as FakeElement;
    card.byId('rule-text').enter('x');
    card.byId('rule-duration').enter('');
    card.byId('rule-add').fire('click');
    expect(sent).toEqual([{ type: 'ruleAdd', text: 'x', duration: '1d', scope: 'session' }]);
  });

  it('keeps the form over a rebuild and a refusal, and empties it once the rule is listed', () => {
    const { host } = recordingHost();
    const state = freshState();
    // An older rule with the same text does not count as the added one.
    const before = listed(rule(1, 'Claude may run the tests'));
    let card = renderRulesCard(before, state, host) as unknown as FakeElement;
    expect(form(card)).toEqual(['', '1d', 'session']);
    card.byId('rule-text').enter('Claude may run the tests\n');
    card.byId('rule-duration').enter('2h');
    card.byId('rule-scope').enter('project');
    const typed = ['Claude may run the tests\n', '2h', 'project'];
    card = renderRulesCard(before, state, host) as unknown as FakeElement;
    expect(form(card)).toEqual(typed);

    card.byId('rule-add').fire('click');
    state.errors.rules = 'no session is attached';
    card = renderRulesCard(before, state, host) as unknown as FakeElement;
    expect(form(card)).toEqual(typed);

    card.byId('rule-add').fire('click');
    card = renderRulesCard(listed(rule(1, 'Claude may run the tests'), rule(2, 'Claude may run the tests')), state, host) as unknown as FakeElement;
    expect(form(card)).toEqual(['', '1d', 'session']);
  });

  it('keeps a text that was changed while the rule was being added', () => {
    const { host } = recordingHost();
    const state = freshState();
    let card = renderRulesCard(listed(), state, host) as unknown as FakeElement;
    card.byId('rule-text').enter('first');
    card.byId('rule-add').fire('click');
    card.byId('rule-text').enter('second');
    card = renderRulesCard(listed(rule(1, 'first')), state, host) as unknown as FakeElement;
    expect(form(card)[0]).toBe('second');
  });
});

describe('a model row', () => {
  const view = rowView({ key: 'context.narrator_model', kind: 'model', type: '', default: '', description: '', value: '', is_set: false });

  /** A row in a parent, with a host whose presets and default model can change. */
  function modelRow() {
    const offer = { presets: [] as ModelPreset[], fallback: 'anthropic:haiku' };
    const host: RowHost = {
      commit: () => undefined,
      unset: () => undefined,
      presets: () => offer.presets,
      defaultModel: () => offer.fallback,
      project: () => null,
      isPending: () => false,
    };
    const handle = createRow(view, host);
    const parent = new FakeElement('section');
    parent.appendChild(handle.el as unknown as FakeElement);
    /** The texts of the picker's options in the document. */
    const options = (): string[] =>
      parent
        .all()
        .filter((node) => node.tag === 'option')
        .map((node) => node.textContent);
    return { offer, host, handle, parent, options };
  }

  it('shows a new default model and new presets after an update, and else keeps its element', () => {
    const { offer, host, handle, options } = modelRow();
    expect(options()).toEqual(['Default → anthropic:haiku', 'Custom…']);
    expect(updateRow(handle, view, host)).toBe(handle);

    offer.fallback = 'bedrock:haiku';
    const second = updateRow(handle, view, host);
    expect(options()).toEqual(['Default → bedrock:haiku', 'Custom…']);

    offer.presets = PRESETS;
    updateRow(second, view, host);
    expect(options()).toEqual(['Default → bedrock:haiku', 'Anthropic · Haiku', 'Anthropic · Sonnet', 'Custom…']);
  });

  it('waits while the user is in the row', () => {
    const { offer, host, handle, parent, options } = modelRow();
    fakeDocument.activeElement = parent.byId('setting-context.narrator_model-custom');
    offer.fallback = 'bedrock:haiku';
    expect(updateRow(handle, view, host)).toBe(handle);
    fakeDocument.activeElement = null;
    updateRow(handle, view, host);
    expect(options()).toEqual(['Default → bedrock:haiku', 'Custom…']);
  });

  it('keeps a refused text and its message', () => {
    const { offer, host, handle, parent } = modelRow();
    failRow(handle, 'no such model', 'nowhere:model', host);
    offer.presets = PRESETS;
    expect(updateRow(handle, view, host)).toBe(handle);
    expect(parent.byId('setting-context.narrator_model-custom').value).toBe('nowhere:model');
    expect(parent.byId('setting-error-context.narrator_model').textContent).toBe('no such model');
  });
});

describe('the Honesty card', () => {
  /** The class and the text of each paragraph and mode of the card, in document order. */
  const shown = (description: string) => {
    const { host } = recordingHost();
    const row = { key: 'honesty.mode', type: '', default: '"off"', default_value: 'off', description, value: 'track', is_set: true, kind: 'choice', choices: ['off', 'track', 'enforce-commit', 'enforce'] };
    host.view = (key) => (key === row.key ? rowView(row) : undefined);
    const card = renderHonestyCard(freshState(), host) as unknown as FakeElement;
    return card
      .all()
      .filter((node) => (node.tag === 'p' && node.classList.contains('sub-lead')) || node.tag === 'dt' || node.tag === 'dd')
      .map((node) => `${node.tag}: ${node.textContent}`);
  };

  it('shows what applies to every mode above and below the list, not in the entry of a mode', () => {
    // The text calu sends; `test_settings_links.py` compares this file with `calu.config`.
    const real = readFileSync(join(__dirname, 'honestyModeDescription.txt'), 'utf8');
    expect(shown(real)).toEqual([
      'p: How strictly calu watches code honesty. The default, off, turns it off.',
      'dt: track',
      'dd: calu notes which code is dishonest or not checked yet, and shows it. Nothing is blocked.',
      'dt: enforce-commit',
      'dd: like track, and a git commit waits until all changed code is checked and honest.',
      'dt: enforce',
      'dd: like enforce-commit, and commands that run your code, such as tests, wait too.',
      'p: Edits are never blocked. See https://github.com/kadeng/calu/blob/main/CODE_HONESTY_EXPLAINER.md',
    ]);
  });

  it('shows a description that names no mode as plain paragraphs', () => {
    expect(shown('One.\n\nTwo.')).toEqual(['p: One.', 'p: Two.']);
    expect(shown('')).toEqual([]);
  });
});
