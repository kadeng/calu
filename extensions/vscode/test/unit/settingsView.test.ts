// The settings dialog's view logic: presets, setup rows, honesty sentences, search
// highlighting and the bookkeeping of optimistic saves.
import { describe, expect, it } from 'vitest';
import type { IdeStatusResult, ModelPreset, ModelRole, SettingRow } from '../../src/bridgeProtocol';
import {
  PendingEdits,
  agentRows,
  cardMatches,
  effectiveSearch,
  groupPresets,
  highlightRanges,
  modeSentences,
  paragraphs,
  presetForModel,
  presetModel,
  roleModelText,
  rolesState,
  sameJson,
  searchWords,
  selectedPresetId,
  setupRows,
  setupSummary,
  withRowState,
} from '../../src/shared/settingsView';
import { rowView } from '../../src/shared/settingsModel';
import { BROWSER, PAGE_TIMEOUT, inPage } from './webviewPage';

const presets: ModelPreset[] = [
  { id: 'default', label: "calu's default", group: 'Default', model: '', note: 'Stores no model.' },
  { id: 'anthropic-haiku', label: 'Anthropic · Haiku', group: 'Anthropic', model: 'anthropic:haiku', note: 'key' },
  { id: 'bedrock-haiku', label: 'Bedrock · Haiku', group: 'AWS Bedrock', model: 'bedrock:haiku', note: 'aws' },
  { id: 'anthropic-sonnet', label: 'Anthropic · Sonnet', group: 'Anthropic', model: 'anthropic:sonnet', note: 'key' },
];

describe('the Coding agents card', () => {
  /** The views of some setting rows, looked up by key as the dialog does. */
  const views = (values: Record<string, unknown>) => (key: string) => {
    if (!(key in values)) return undefined;
    const choices = key === 'harness' ? ['claude', 'antigravity', 'pydantic_ai'] : [];
    return rowView({ key, kind: choices.length ? 'choice' : 'text', choices, type: '', default: '', description: '', value: values[key], is_set: true });
  };

  it('lists each agent with its switch, its models and which one is the default', () => {
    const rows = agentRows(
      views({
        harness: 'pydantic_ai',
        'claude.enabled': true,
        'claude.model': 'opus',
        'claude.models': [],
        'antigravity.enabled': false,
        'antigravity.model': null,
        'antigravity.models': [],
        'pydantic_ai.enabled': true,
        'pydantic_ai.model': 'mistral:flash',
        'pydantic_ai.models': ['anthropic:haiku', 'mistral:flash'],
      }),
    );
    expect(rows).toEqual([
      { id: 'claude', label: 'Claude', enabled: true, isDefault: false, models: 'opus' },
      { id: 'antigravity', label: 'Antigravity', enabled: false, isDefault: false, models: 'its own default model' },
      { id: 'pydantic_ai', label: 'Pydantic AI', enabled: true, isDefault: true, models: 'mistral:flash, anthropic:haiku' },
    ]);
  });

  it('is empty for a calu that has no choice of agents', () => {
    expect(agentRows(views({ 'claude.model': 'opus' }))).toEqual([]);
  });
});

/**
 * Build roles that store the given models.
 *
 * @returns One role per model.
 */
function roles(...models: string[]): ModelRole[] {
  return models.map((model, index) => ({ key: `role${index}.model`, label: `Role ${index}`, model }));
}

describe('model presets', () => {
  it('groups presets by provider in the order of first appearance', () => {
    expect(groupPresets(presets).map((g) => [g.group, g.presets.map((p) => p.id)])).toEqual([
      ['Default', ['default']],
      ['Anthropic', ['anthropic-haiku', 'anthropic-sonnet']],
      ['AWS Bedrock', ['bedrock-haiku']],
    ]);
    expect(groupPresets(null)).toEqual([]);
    expect(groupPresets([{ id: 'x', label: 'X', group: '', model: null, note: '' }, {} as ModelPreset])[0]).toMatchObject({ group: 'Other' });
  });

  it('reads a preset model; null and "" mean no model', () => {
    expect(presetModel({ model: null })).toBe('');
    expect(presetModel({ model: 'a:b' })).toBe('a:b');
  });

  it('tells whether all roles use the same model', () => {
    expect(rolesState([])).toEqual({ kind: 'none' });
    expect(rolesState(null)).toEqual({ kind: 'none' });
    expect(rolesState(roles('', ''))).toEqual({ kind: 'uniform', model: '' });
    expect(rolesState(roles('a:b', ' a:b '))).toEqual({ kind: 'uniform', model: 'a:b' });
    expect(rolesState(roles('a:b', ''))).toEqual({ kind: 'mixed' });
  });

  it('marks the preset every role stores; default when none is stored', () => {
    expect(selectedPresetId(presets, roles('', '', ''))).toBe('default');
    expect(selectedPresetId(presets, roles('bedrock:haiku', 'bedrock:haiku'))).toBe('bedrock-haiku');
    expect(selectedPresetId(presets, roles('bedrock:haiku', 'anthropic:haiku'))).toBeUndefined();
    expect(selectedPresetId(presets, roles('custom:model'))).toBeUndefined();
    expect(selectedPresetId(presets, [])).toBeUndefined();
  });

  it('finds a preset by model and describes a role model', () => {
    expect(presetForModel(presets, 'anthropic:sonnet')?.id).toBe('anthropic-sonnet');
    expect(presetForModel(presets, 'nope')).toBeUndefined();
    expect(roleModelText('', presets, 'anthropic:haiku')).toBe('default → anthropic:haiku');
    expect(roleModelText('', presets, '')).toBe('default');
    expect(roleModelText('bedrock:haiku', presets, 'x')).toBe('Bedrock · Haiku');
    expect(roleModelText('custom:model', presets, 'x')).toBe('custom:model');
  });
});

describe('search', () => {
  it('splits the search into words without filter words', () => {
    expect(searchWords('  Stream @modified  PART ')).toEqual(['stream', 'part']);
    expect(searchWords('')).toEqual([]);
  });

  it('finds and merges highlight ranges', () => {
    expect(highlightRanges('Stream partial', 'art str')).toEqual([[0, 3], [8, 11]]);
    expect(highlightRanges('aaaa', 'aa')).toEqual([[0, 4]]);
    expect(highlightRanges('model models', 'model')).toEqual([[0, 5], [6, 11]]);
    expect(highlightRanges('abcdef', 'abc cde')).toEqual([[0, 5]]);
    expect(highlightRanges('Label', '@modified')).toEqual([]);
    expect(highlightRanges('Label', '')).toEqual([]);
  });

  it('adds @modified for the chip once', () => {
    expect(effectiveSearch(' model ', false)).toBe('model');
    expect(effectiveSearch('model', true)).toBe('model @modified');
    expect(effectiveSearch('@Modified x', true)).toBe('@Modified x');
    expect(effectiveSearch('', true)).toBe('@modified');
  });

  it('keeps a card for an empty search or matching words, never for a filter word', () => {
    expect(cardMatches('models presets bedrock', '')).toBe(true);
    expect(cardMatches('models presets bedrock', 'Bedrock model')).toBe(true);
    expect(cardMatches('models presets bedrock', 'sandbox')).toBe(false);
    expect(cardMatches('models presets bedrock', 'model @modified')).toBe(false);
  });

  it('splits descriptions into paragraphs', () => {
    expect(paragraphs('one\ntwo\n\n  three  \n\n\n')).toEqual(['one two', 'three']);
    expect(paragraphs('')).toEqual([]);
  });
});

describe('setup rows', () => {
  const status: IdeStatusResult = {
    findings: [
      { name: 'claude', ok: false, level: 'missing', message: 'not found', advice: 'install it' },
      { name: 'uv', ok: true, level: 'ok', message: 'uv 0.9', advice: '' },
      { name: 'tmux', ok: false, level: 'note', message: 'not installed', advice: '' },
    ],
    database: { reachable: true, place: 'localhost/calu', problem: '' },
    server: { sessions_running: 0 },
  };
  const serverHelp = { command: 'calu serve', tool: 'plain' as const, detach: '', note: '' };

  it('lists findings, database and server; claude never gets an install fix', () => {
    const rows = setupRows({ status, serverHelp, problems: [] });
    expect(rows.map((r) => [r.name, r.level])).toEqual([
      ['claude', 'missing'], ['uv', 'ok'], ['tmux', 'note'], ['database', 'ok'], ['server', 'note'],
    ]);
    expect(rows[0]).toMatchObject({ title: 'Claude Code', fixes: [{ action: 'openClaudeDocs', label: 'How to install Claude Code' }] });
    expect(rows[3].message).toBe('Reachable (localhost/calu).');
    expect(rows[4].fixes.map((f) => f.action)).toEqual(['startServer']);
    expect(rows.flatMap((r) => r.fixes).map((f) => f.action)).not.toContain('installCalu');
  });

  it('reports an unreachable database with calu\'s problem text and a running server as ok', () => {
    const rows = setupRows({
      status: { ...status, database: { reachable: false, place: 'db', problem: 'password needed' }, server: { sessions_running: 2 } },
      serverHelp,
      problems: [],
    });
    expect(rows.find((r) => r.name === 'database')).toMatchObject({ level: 'missing', message: 'password needed' });
    expect(rows.find((r) => r.name === 'server')).toMatchObject({ level: 'ok', message: '2 sessions running on this machine.', fixes: [] });
  });

  it('offers install and restart when there is no status', () => {
    const rows = setupRows({ status: null, serverHelp: null, problems: ['calu: command not found', 'Settings: x'] });
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ name: 'calu', level: 'missing', message: 'command not found' });
    expect(rows[0].fixes.map((f) => f.action)).toEqual(['installCalu', 'restartBridge']);
  });

  it('summarises the setup rows: a missing item, or only notes and ok rows', () => {
    const rows = setupRows({ status, serverHelp, problems: [] });
    expect(setupSummary(rows)).toEqual({ ok: false, text: '1 thing needs attention' });
    const fine = rows.filter((r) => r.level !== 'missing');
    expect(setupSummary(fine)).toEqual({ ok: true, text: 'Everything is in place (2 notes)' });
    expect(setupSummary(fine.filter((r) => r.level === 'ok'))).toEqual({ ok: true, text: 'Everything is in place' });
  });
});

describe('modeSentences', () => {
  it('splits a description at the choice markers, with or without backticks', () => {
    const text = '`off`: nothing of this runs. `track`: the state is kept; a `git commit` is certified. `enforce`: additionally, a command needs a clean state. Default `off`.';
    expect(modeSentences(text, ['off', 'track', 'enforce'])).toEqual({
      off: 'nothing of this runs.',
      track: 'the state is kept; a git commit is certified.',
      enforce: 'additionally, a command needs a clean state.',
    });
    expect(modeSentences('off: a. track: b.', ['off', 'track', 'enforce'])).toEqual({ off: 'a.', track: 'b.' });
    expect(modeSentences('`track`: a. `enforce-commit`: b. `enforce`: c.', ['off', 'track', 'enforce-commit', 'enforce'])).toEqual({
      track: 'a.',
      'enforce-commit': 'b.',
      enforce: 'c.',
    });
    expect(modeSentences('No markers here.', ['off'])).toEqual({});
  });

  it('ends the text of a choice at the end of its paragraph', () => {
    const text = 'About `a`.\n\n`a`: one\ntwo.\n \nMore on a.\n\nb: three. `c`: four.\n\nFor all.';
    expect(modeSentences(text, ['a', 'b', 'c'])).toEqual({ a: 'one two.', b: 'three.', c: 'four.' });
  });
});

describe('PendingEdits', () => {
  const before = { value: 'old', isSet: false };

  it('settles one edit with the value the host reports', () => {
    const pending = new PendingEdits();
    pending.begin('k', before, { value: 'new', isSet: true });
    expect(pending.isPending('k')).toBe(true);
    expect(pending.size).toBe(1);
    expect(pending.optimistic('k')).toEqual({ value: 'new', isSet: true });
    expect(pending.settle('k', { value: 'NEW', isSet: true })).toEqual({ value: 'NEW', isSet: true });
    expect(pending.isPending('k')).toBe(false);
    expect(pending.size).toBe(0);
  });

  it('rolls a refused edit back to what was shown before', () => {
    const pending = new PendingEdits();
    pending.begin('k', before, { value: 'bad', isSet: true });
    expect(pending.fail('k')).toEqual(before);
    expect(pending.isPending('k')).toBe(false);
    expect(pending.fail('k')).toBeUndefined();
  });

  it('keeps the latest optimistic value while a second edit is open', () => {
    const pending = new PendingEdits();
    pending.begin('k', before, { value: 'a', isSet: true });
    pending.begin('k', { value: 'a', isSet: true }, { value: 'b', isSet: true });
    expect(pending.settle('k', { value: 'a', isSet: true })).toEqual({ value: 'b', isSet: true });
    expect(pending.isPending('k')).toBe(true);
    // The second edit is refused: back to the value the host confirmed for the first.
    expect(pending.fail('k')).toEqual({ value: 'a', isSet: true });
  });

  it('does not roll back while another edit of the key is open, and settles unknown keys as given', () => {
    const pending = new PendingEdits();
    pending.begin('k', before, { value: 'a', isSet: true });
    pending.begin('k', { value: 'a', isSet: true }, { value: 'b', isSet: true });
    expect(pending.fail('k')).toBeUndefined();
    expect(pending.settle('k', { value: 'b', isSet: true })).toEqual({ value: 'b', isSet: true });
    expect(pending.settle('other', { value: 1, isSet: true })).toEqual({ value: 1, isSet: true });
    pending.begin('x', before, before);
    pending.clear();
    expect(pending.size).toBe(0);
  });
});

describe('row helpers', () => {
  it('replaces one row state and keeps the other rows', () => {
    const rows: SettingRow[] = [
      { key: 'a', type: '', default: '', description: '', value: 1, is_set: false, kind: 'int' },
      { key: 'b', type: '', default: '', description: '', value: 2, is_set: false, kind: 'int' },
    ];
    const next = withRowState(rows, 'b', { value: 5, isSet: true });
    expect(next[0]).toBe(rows[0]);
    expect(next[1]).toMatchObject({ key: 'b', value: 5, is_set: true });
    expect(rows[1].value).toBe(2);
  });

  it('compares JSON values', () => {
    expect(sameJson({ a: [1] }, { a: [1] })).toBe(true);
    expect(sameJson(null, undefined)).toBe(true);
    expect(sameJson('1', 1)).toBe(false);
  });
});

describe.skipIf(!BROWSER)('the error of a refused setting in the dialog', () => {
  /** The `data` message of a scope in which the text, the lines and the honesty mode have these values. */
  const dataOf = (project: string | null, text: string, lines: string[], mode: string) => {
    const row = (key: string, kind: string, value: unknown, choices: string[] = []): SettingRow => ({ key, kind, choices, type: '', default: '', default_value: 'off', description: '', value, is_set: true });
    return {
      type: 'data',
      project,
      settings: { schema: {}, projects: ['P'], rows: [row('demo.text', 'text', text), row('demo.lines', 'lines', lines), row('honesty.mode', 'choice', mode, ['off', 'track', 'enforce'])] },
      presets: null,
      status: null,
      serverHelp: null,
      rootInstallCommand: '',
      problems: [],
    };
  };
  /** Opens the dialog in the global scope; `field`, `write` and `look` work on the setting rows. */
  const OPEN = `
    await import('./webview/settings');
    const byId = (id) => document.querySelector('[data-testid="' + id + '"]');
    const field = (key) => byId('setting-row-' + key).querySelector('input, textarea, select');
    const write = (key, text) => { field(key).value = text; field(key).dispatchEvent(new Event('change', { bubbles: true })); };
    const look = () => ({
      fields: ['demo.text', 'demo.lines', 'honesty.mode'].map((key) => field(key).value),
      errors: ['setting-error-demo.text', 'setting-error-demo.lines', 'setting-error-honesty.mode', 'honesty-error'].map((id) => byId(id).textContent),
    });
    send(input.global);`;
  const input = { global: dataOf(null, 'g', ['g1'], 'track'), project: dataOf('P', 'p', ['p1'], 'off') };

  it('is gone with the refused text after a switch to another scope', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `${OPEN}
      write('demo.text', 'bad');
      send({ type: 'error', key: 'demo.text', message: 'refused' });
      write('demo.lines', 'bad');
      send({ type: 'error', key: 'demo.lines', message: 'refused' });
      write('honesty.mode', 'enforce');
      send({ type: 'error', key: 'honesty.mode', message: 'refused' });
      const refused = look();
      const scope = byId('scope-select');
      scope.value = 'P';
      scope.dispatchEvent(new Event('change', { bubbles: true }));
      const switched = look();
      send(input.project);
      const loaded = look();
      const sent = posted.length;
      field('demo.text').dispatchEvent(new Event('change', { bubbles: true }));
      return { refused, switched, loaded, sentAfter: posted.slice(sent) };`,
      input,
    );
    expect(seen).toEqual({
      refused: { fields: ['bad', 'bad', 'track'], errors: ['refused', 'refused', 'refused', 'refused'] },
      // Until the project's values arrive, the stored global ones show.
      switched: { fields: ['g', 'g1', 'track'], errors: ['', '', '', ''] },
      loaded: { fields: ['p', 'p1', 'off'], errors: ['', '', '', ''] },
      sentAfter: [],
    });
  });

  it('is gone at the card too when the setting is reset to its default', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `${OPEN}
      write('honesty.mode', 'enforce');
      send({ type: 'error', key: 'honesty.mode', message: 'refused' });
      const refused = look().errors;
      byId('setting-reset-honesty.mode').click();
      const reset = look().errors;
      send({ type: 'error', key: 'honesty.mode', message: 'not reset' });
      return { refused, reset, failed: look().errors };`,
      input,
    );
    expect(seen).toEqual({ refused: ['', '', 'refused', 'refused'], reset: ['', '', '', ''], failed: ['', '', 'not reset', 'not reset'] });
  });
});
