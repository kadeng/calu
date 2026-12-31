// Slash commands of the composer: the table, the completion list, and what a submitted command does.
import { describe, expect, it } from 'vitest';
import { parseWebviewMessage } from '../../src/shared/messages';
import { CALU_COMMANDS, CLAUDE_COMMANDS, allCommands, completions, presentValues, resolveSlash, rulesNotice } from '../../src/shared/slashCommands';
import { CLAUDE_AGENT, applyEvents, initialViewState, type ViewState } from '../../src/shared/viewState';
import { renderMarkdownHtml } from '../../webview/markdown';
import { BROWSER, PAGE_TIMEOUT, inPage } from './webviewPage';

const table = allCommands();

describe('command table', () => {
  it('holds the extension commands and the built-in Claude Code commands, sorted', () => {
    expect(CALU_COMMANDS.map((c) => c.name)).toEqual([
      'model', 'effort', 'level', 'mode', 'honesty', 'trust', 'trust-file', 'honesty-review', 'honesty-review-stop', 'checkers', 'checker-context', 'sessions', 'new', 'start', 'fork', 'rename', 'settings', 'interrupt', 'btw', 'statusbar', 'rule', 'rules', 'rule-remove', 'join', 'leave', 'arc',
    ]);
    // No /help: a session without a terminal answers that it is not available.
    expect(CLAUDE_COMMANDS.map((c) => c.name)).toEqual(['compact', 'clear', 'usage', 'context', 'cost']);
    const names = table.map((c) => c.name);
    expect(names).toEqual([...names].sort((a, b) => a.localeCompare(b)));
    expect(new Set(names).size).toBe(names.length);
  });

  it('adds reported commands once and drops malformed names', () => {
    const more = allCommands(CLAUDE_AGENT, ['/review', 'review', 'compact', 'bad name', '']);
    expect(more.filter((c) => c.name === 'review')).toHaveLength(1);
    expect(more.find((c) => c.name === 'review')?.source).toBe('claude');
    expect(more).toHaveLength(table.length + 1);
  });

  it('offers what the coding agent of the session has', () => {
    const agy = allCommands({ harness: 'antigravity', name: 'Antigravity', models: ['gemini-4-neon'], efforts: ['low'], modes: [], sideQuestions: false, commands: ['/goal'] });
    expect(agy.find((c) => c.name === 'goal')?.description).toBe('Command of Antigravity');
    const values = (name: string) => agy.find((c) => c.name === name)?.values.map((v) => v.value);
    expect(values('model')).toEqual(['default', 'gemini-4-neon']);
    expect(values('effort')).toEqual(['default', 'low']);
    expect(values('level')).toEqual(table.find((c) => c.name === 'level')?.values.map((v) => v.value));
    for (const missing of ['mode', 'btw', 'compact']) expect(agy.some((c) => c.name === missing)).toBe(false);
    // The texts do not name another agent. (The supervision level is called "… Claude Code only".)
    expect(JSON.stringify(agy.filter((c) => c.name !== 'level'))).not.toContain('Claude');
  });
});

describe('completions', () => {
  it('opens only for one line that starts with a slash', () => {
    expect(completions('hello', table)).toEqual([]);
    expect(completions(' /model', table)).toEqual([]);
    expect(completions('/model\nmore', table)).toEqual([]);
    expect(completions('/', table)).toHaveLength(table.length);
  });

  it('ranks prefix matches before other matches', () => {
    expect(completions('/co', table).map((c) => c.label)).toEqual(['/compact', '/context', '/cost', '/checker-context']);
    expect(completions('/zzz', table)).toEqual([]);
  });

  it('completes a command with values to "/name " and offers the values next', () => {
    const model = completions('/mod', table).find((c) => c.label === '/model');
    expect(model).toMatchObject({ label: '/model', insert: '/model ', submit: false, kind: 'calu' });
    expect(completions('/model ', table).map((c) => c.label)).toEqual(['default', 'fable', 'opus', 'sonnet', 'haiku']);
    expect(completions('/model so', table)).toEqual([expect.objectContaining({ label: 'sonnet', insert: '/model sonnet', submit: true, kind: 'value' })]);
    expect(completions('/level ', table).map((c) => c.label)).toEqual(['unchecked', 'checkers', 'edits', 'writes', 'everything']);
    // Claude Code's permission mode (D247), in the order of its Shift+Tab.
    expect(completions('/mode ', table).map((c) => c.label)).toEqual(['default', 'acceptEdits', 'auto']);
    expect(completions('/mode acc', table)).toEqual([expect.objectContaining({ insert: '/mode acceptEdits', submit: true })]);
  });

  it('runs no command that only contains the typed name', () => {
    const [row] = completions('/stop', table);
    expect(row).toMatchObject({ insert: '/honesty-review-stop', submit: false });
    expect(completions('/honesty-review-st', table)[0].submit).toBe(true);
  });

  it('submits commands without values at once and stops after an argument', () => {
    expect(completions('/sett', table)[0]).toMatchObject({ insert: '/settings', submit: true });
    expect(completions('/compact keep the plan', table)).toEqual([]);
    expect(completions('/compact ', table)).toEqual([]);
  });
});

/**
 * Build the state of an attached session with an enforcing honesty mode and a strict level.
 *
 * @param level The switches of the supervision level.
 * @returns The state.
 */
function supervised(level: Record<string, boolean> = { edits: true, commands: true }): ViewState {
  const start = initialViewState();
  return applyEvents({ ...start, bridge: { ...start.bridge, status: 'running' }, link: { ...start.link, status: 'attached' }, sessions: { ...start.sessions, attachedId: 's1' } }, [
    { method: 'honesty.update', params: { mode: 'enforce', marks: [{ id: 1, path: 'a.py', reason: 'r' }] } },
    { method: 'auto_escalate.changed', params: { settings: level } },
    { method: 'permission_mode.changed', params: { mode: 'auto' } },
  ]);
}

describe('the value in force in the lists of values', () => {
  /** The labels of a command's values, with the state's values in force. */
  const labels = (text: string, state: ViewState): string[] => completions(text, table, presentValues(state)).map((c) => c.label);

  it('comes first and is marked, so Enter at once changes nothing', () => {
    const state = supervised();
    expect(labels('/honesty ', state)).toEqual(['enforce (now)', 'off', 'track', 'enforce-commit']);
    expect(labels('/level ', state)).toEqual(['writes (now)', 'unchecked', 'checkers', 'edits', 'everything']);
    expect(labels('/mode ', state)).toEqual(['auto (now)', 'default', 'acceptEdits']);
    expect(completions('/honesty ', table, presentValues(state))[0]).toMatchObject({ insert: '/honesty enforce', submit: true });
    // The agent's own choices follow the same rule.
    const running = { ...state, session: { ...state.session, model: 'sonnet', effort: 'high' } };
    expect(labels('/model ', running)[0]).toBe('sonnet (now)');
    expect(labels('/effort ', running)[0]).toBe('high (now)');
    // The effort chosen for the next start of the conversation, as the footer shows it.
    expect(presentValues({ ...running, conversation: { ...running.conversation, own: { 'claude.effort': 'low' } } }).effort).toBe('low');
  });

  it('is a row that does nothing if it cannot be chosen', () => {
    const custom = supervised({ commands: true });
    expect(labels('/level ', custom)).toEqual(['custom (now)', 'unchecked', 'checkers', 'edits', 'writes', 'everything']);
    expect(completions('/level ', table, presentValues(custom))[0]).toMatchObject({ insert: '/level ', submit: false });
    // Plan mode is entered by a tool call; no client can choose it.
    expect(labels('/mode ', { ...custom, permissionMode: 'plan' })[0]).toBe('plan (now)');
    expect(labels('/mode ', { ...custom, permissionMode: null })[0]).toBe('unknown (now)');
  });

  it('does not stand in the way of a typed value', () => {
    const state = supervised();
    expect(labels('/honesty o', state)[0]).toBe('off');
    expect(labels('/level custom', supervised({ commands: true }))).toEqual([]);
    // A value typed in full is the first row, also if a longer one starts with it.
    expect(completions('/honesty enforce', table).map((c) => c.label)).toEqual(['enforce', 'enforce-commit']);
  });
});

describe.skipIf(!BROWSER)('the lists of values in the chat', () => {
  /** Types a text, presses the keys and returns the messages that change supervision. */
  const PRESS = `
    await import('./webview/main');
    send({ type: 'reset', state: input });
    await frame();
    const box = document.querySelector('textarea');
    const press = async (text, ...keys) => {
      posted.length = 0;
      box.value = text;
      box.dispatchEvent(new InputEvent('input', { bubbles: true }));
      for (const key of keys) box.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
      await frame();
      return posted.filter((m) => /^set/.test(m.type));
    };`;

  it('keeps the value in force after Enter, Enter', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `${PRESS}
      return [
        await press('/honesty', 'Enter', 'Enter'),
        await press('/level', 'Enter', 'Enter'),
        await press('/mode', 'Enter', 'Enter'),
        await press('/honesty enforce', 'Enter'),
      ];`,
      supervised(),
    );
    expect(seen).toEqual([
      [{ type: 'setHonestyMode', mode: 'enforce' }],
      [{ type: 'setLevel', level: 'writes' }],
      [{ type: 'setPermissionMode', mode: 'auto' }],
      [{ type: 'setHonestyMode', mode: 'enforce' }],
    ]);
  });

  it('starts at the value in force also after the arrow keys chose the command', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `${PRESS}
      const names = () => [...document.querySelectorAll('.completion-label')].map((e) => e.textContent);
      await press('/');
      const down = Array(names().indexOf('/level')).fill('ArrowDown');
      return [down.length > 0, await press('/', ...down, 'Enter', 'Enter')];`,
      supervised(),
    );
    expect(seen).toEqual([true, [{ type: 'setLevel', level: 'writes' }]]);
  });
});

describe('resolveSlash', () => {
  it('sends Claude Code commands, unknown commands and plain text as chat', () => {
    for (const text of ['hello', '/compact', '/compact keep the plan', '/my-project-command arg', '/ not a command', '/context']) {
      expect(resolveSlash(text, 's1'), text).toEqual({ kind: 'chat' });
    }
  });

  it('maps extension commands to messages the host accepts', () => {
    const cases: [string, object][] = [
      ['/model opus', { type: 'setModel', model: 'opus' }],
      ['/model claude-opus-4-5[1m]', { type: 'setModel', model: 'claude-opus-4-5[1m]' }],
      // Names of other providers, as calu's own agent offers them.
      ['/model fireworks:accounts/fireworks/models/kimi-k2', { type: 'setModel', model: 'fireworks:accounts/fireworks/models/kimi-k2' }],
      ['/model vertex:claude-opus-4@20250514', { type: 'setModel', model: 'vertex:claude-opus-4@20250514' }],
      ['/effort high', { type: 'setEffort', effort: 'high' }],
      ['/level writes', { type: 'setLevel', level: 'writes' }],
      ['/mode acceptEdits', { type: 'setPermissionMode', mode: 'acceptEdits' }],
      ['/honesty enforce', { type: 'setHonestyMode', mode: 'enforce' }],
      ['/honesty enforce-commit', { type: 'setHonestyMode', mode: 'enforce-commit' }],
      ['/checkers', { type: 'editChecker' }],
      ['/checker-context', { type: 'showContext' }],
      ['/new', { type: 'newSession' }],
      ['/fork', { type: 'forkConversation' }],
      ['/rename', { type: 'renameSession', sessionId: 's1' }],
      ['/settings', { type: 'openSettings' }],
      ['  /interrupt  ', { type: 'interrupt' }],
      // A side question, never chat text: as a chat message it would wait in the queue.
      ['/btw  what are you\ndoing? ', { type: 'sideAsk', question: 'what are you\ndoing?' }],
      // The temporary rules: the arguments go to the bridge as typed.
      ['/rule 3d --project Claude may run\nthe tests', { type: 'ruleAdd', command: '3d --project Claude may run\nthe tests' }],
      ['/rules', { type: 'rulesList' }],
      ['/rule-remove #12', { type: 'ruleRemove', id: 12 }],
    ];
    for (const [text, message] of cases) {
      expect(resolveSlash(text, 's1'), text).toEqual({ kind: 'message', message });
      expect(parseWebviewMessage(message), text).toEqual(message);
    }
  });

  it('opens a part of the view when a choice is missing', () => {
    expect(resolveSlash('/sessions', null)).toEqual({ kind: 'ui', action: 'sessions' });
    expect(resolveSlash('/btw', 's1')).toEqual({ kind: 'ui', action: 'side' });
    for (const name of ['model', 'effort', 'level', 'honesty']) expect(resolveSlash(`/${name}`, 's1')).toEqual({ kind: 'ui', action: name });
  });

  it('explains a wrong value and a missing session', () => {
    expect(resolveSlash('/effort extreme', 's1')).toEqual({ kind: 'error', text: '/effort takes one of: default, low, medium, high, xhigh, max.' });
    expect(resolveSlash('/level custom', 's1').kind).toBe('error');
    expect(resolveSlash('/mode plan', 's1')).toEqual({ kind: 'error', text: '/mode takes one of: default, acceptEdits, auto.' });
    expect(resolveSlash('/mode', 's1')).toEqual({ kind: 'ui', action: 'permission' });
    expect(parseWebviewMessage({ type: 'setPermissionMode', mode: 'bypassPermissions' })).toBeUndefined();
    // Not the list of Claude's models: the session may run another agent.
    const noModel = { kind: 'error', text: '/model takes one model name of at most 100 characters, without spaces.' };
    expect(resolveSlash('/model has space', 's1')).toEqual(noModel);
    expect(resolveSlash(`/model ${'m'.repeat(101)}`, 's1')).toEqual(noModel);
    for (const text of ['/fork', '/rename', '/interrupt', '/btw why?', '/model opus', '/level edits', '/mode auto', '/checker-context']) {
      expect(resolveSlash(text, null), text).toMatchObject({ kind: 'error', text: expect.stringContaining('needs an attached session') });
    }
    expect(resolveSlash('/settings', null).kind).toBe('message');
  });

  it('/new refuses a text instead of dropping it, with and without a session', () => {
    for (const attached of ['s1', null]) {
      for (const text of ['/new fix the parser', '/new\nfix\nthe parser']) {
        expect(resolveSlash(text, attached), text).toMatchObject({ kind: 'error', text: expect.stringContaining('/new takes no text') });
      }
      expect(resolveSlash(' /new \n', attached)).toEqual({ kind: 'message', message: { type: 'newSession' } });
    }
  });

  it('the ARC commands go to the attached session, never to Claude as chat text', () => {
    const arc = (command: string) => ({ kind: 'message', message: { type: 'arcCommand', command } });
    expect(resolveSlash('/join #calu-dev', 's1')).toEqual(arc('join #calu-dev'));
    expect(resolveSlash('/join calu-dev as backend wake all', 's1')).toEqual(arc('join calu-dev as backend wake all'));
    expect(resolveSlash('/leave #calu-dev', 's1')).toEqual(arc('part #calu-dev'));
    expect(resolveSlash('/arc list', 's1')).toEqual(arc('list'));
    expect(resolveSlash('/arc #calu-dev both of you: rebase', 's1')).toEqual(arc('#calu-dev both of you: rebase'));
    for (const text of ['/join', '/leave', '/arc']) {
      expect(resolveSlash(text, 's1'), text).toMatchObject({ kind: 'error', text: expect.stringContaining('needs') });
    }
    for (const text of ['/join #x', '/leave #x', '/arc list']) {
      expect(resolveSlash(text, null), text).toMatchObject({ kind: 'error', text: expect.stringContaining('needs an attached session') });
    }
    expect(parseWebviewMessage({ type: 'arcCommand', command: ' list ' })).toEqual({ type: 'arcCommand', command: 'list' });
    for (const command of [' ', 7, 'x'.repeat(2001)]) {
      expect(parseWebviewMessage({ type: 'arcCommand', command })).toBeUndefined();
    }
  });

  it('the rule commands need a text or an id, and no attached session', () => {
    expect(resolveSlash('/rule', 's1')).toMatchObject({ kind: 'error', text: expect.stringContaining('needs a text') });
    for (const text of ['/rule-remove', '/rule-remove soon', '/rule-remove 0', '/rule-remove 1 2']) {
      expect(resolveSlash(text, 's1'), text).toMatchObject({ kind: 'error', text: expect.stringContaining('needs the id') });
    }
    expect(resolveSlash('/rule --global ask first', null)).toEqual({ kind: 'message', message: { type: 'ruleAdd', command: '--global ask first' } });
    expect(resolveSlash('/rules', null).kind).toBe('message');
    expect(parseWebviewMessage({ type: 'ruleRemove', id: 0 })).toBeUndefined();
    expect(parseWebviewMessage({ type: 'ruleAdd', command: ' ' })).toBeUndefined();
  });

  it('the answer to /rules lists the rules of this session first', () => {
    expect(rulesNotice([])).toBe('No temporary rules are active.');
    const text = rulesNotice([
      { line: '#3  session 5ff11351  until …  theirs', applies: false },
      { line: '#2  this session  until …  mine', applies: true },
    ]);
    expect(text.split('\n')).toEqual([
      'Temporary rules that apply to this session:',
      '#2  this session  until …  mine',
      'Temporary rules of other sessions and projects:',
      '#3  session 5ff11351  until …  theirs',
      '/rule-remove <id> removes one.',
    ]);
  });
});

describe('Markdown rendering', () => {
  it('escapes raw HTML and renders images as links', () => {
    const html = renderMarkdownHtml('<img src=x onerror=alert(1)>\n\n<script>alert(1)</script>\n\n![alt text](https://example.org/p.png)');
    expect(html).not.toContain('<img');
    expect(html).not.toContain('<script');
    expect(html).toContain('&lt;script&gt;');
    expect(html).toContain('<a href="https://example.org/p.png">[image: alt text]</a>');
  });

  it('refuses script links and linkifies plain addresses', () => {
    expect(renderMarkdownHtml('[x](javascript:alert(1))')).not.toContain('href="javascript:');
    expect(renderMarkdownHtml('rm -rf &#x202e;gnp')).toBe('<p>rm -rf ⟦RLO⟧gnp</p>\n');
    // A link to a local file keeps its path as data; the chat decides what it opens.
    expect(renderMarkdownHtml('[x](file:///etc/passwd#L3)')).toBe('<p><a href="#" data-file="/etc/passwd:3">x</a></p>\n');
    expect(renderMarkdownHtml('![secret](file:///etc/passwd#L3)')).toBe(
      '<p><a href="#" data-file="/etc/passwd:3">[image: secret]</a></p>\n',
    );
    expect(renderMarkdownHtml('![x](file:///etc/passwd)')).not.toContain('href="file:');
    expect(renderMarkdownHtml('[x](file://server/share)')).not.toContain('<a');
    expect(renderMarkdownHtml('see https://example.org now')).toContain('<a href="https://example.org">');
  });
});

const CONVERSATION = 'b02e47b2-1c3d-4e5f-8a9b-0c1d2e3f4a5b';

describe('/start, as in the terminal clients', () => {
  it('takes up the conversation of this chat, or the one named, also without an attached session', () => {
    expect(resolveSlash('/start', 's1')).toEqual({ kind: 'message', message: { type: 'startConversation' } });
    expect(resolveSlash('/start', null)).toEqual({ kind: 'message', message: { type: 'startConversation' } });
    expect(resolveSlash(`/start ${CONVERSATION}`, null)).toEqual({
      kind: 'message',
      message: { type: 'startConversation', conversationId: CONVERSATION },
    });
  });

  it('refuses an argument that is no conversation id', () => {
    for (const text of ['/start new', '/start abc', `/start ${CONVERSATION} more`]) {
      expect(resolveSlash(text, 's1')).toEqual({ kind: 'error', text: '/start takes a conversation id (a UUID), or nothing for the conversation of this chat.' });
    }
  });

  it('is in the list with what it does', () => {
    expect(table.find((c) => c.name === 'start')?.description).toBe(
      'Take the conversation of this chat up again, or the one named: /start [conversation id]',
    );
  });
});

describe('/effort', () => {
  it('says in the list what a change does: this conversation, from its next resume or fork', () => {
    expect(table.find((c) => c.name === 'effort')?.description).toBe(
      'Change the thinking effort of this conversation (from its next resume or fork)',
    );
  });
});

describe('the honesty commands of calu attach', () => {
  it('/trust names HEAD, a commit or a commit in a worktree, as in the terminal client', () => {
    expect(resolveSlash('/trust', 's1')).toEqual({ kind: 'message', message: { type: 'honestyTrust' } });
    expect(resolveSlash('/trust main', 's1')).toEqual({ kind: 'message', message: { type: 'honestyTrust', rev: 'main' } });
    expect(resolveSlash('/trust agent-a1 9f2c1b7', 's1')).toEqual({
      kind: 'message',
      message: { type: 'honestyTrust', checkout: 'agent-a1', rev: '9f2c1b7' },
    });
    expect(resolveSlash('/trust a b c', 's1').kind).toBe('error');
    expect(resolveSlash('/trust', null).kind).toBe('error');
  });

  // Scenario SG7 of 45923e43:agent/ui-test/scenarios/11-scripted-gaps.md.
  it('/trust of an outside worktree goes by its path; a path with a space is refused', () => {
    // The command calu's reason offers for a worktree outside the project.
    expect(resolveSlash('/trust /tmp/x/out HEAD', 's1')).toEqual({
      kind: 'message',
      message: { type: 'honestyTrust', checkout: '/tmp/x/out', rev: 'HEAD' },
    });
    // For a path with a space, calu's reason offers no /trust command. Typed by hand, the
    // command has three words and the parser refuses it. Its error text does not name the
    // space as the cause.
    expect(resolveSlash('/trust /tmp/x/my out HEAD', 's1')).toEqual({
      kind: 'error',
      text: '/trust takes at most a worktree and a commit, branch or tag.',
    });
  });

  it('/trust-file names a file or asks for one; /honesty-review starts a review', () => {
    expect(resolveSlash('/trust-file src/a b.py', 's1')).toEqual({
      kind: 'message',
      message: { type: 'honestyTrust', path: 'src/a b.py' },
    });
    expect(resolveSlash('/trust-file', 's1')).toEqual({ kind: 'message', message: { type: 'honestyTrust', ask: 'file' } });
    expect(resolveSlash('/honesty-review', 's1')).toEqual({ kind: 'message', message: { type: 'honestyReview' } });
    expect(resolveSlash('/honesty-review-stop', 's1')).toEqual({ kind: 'message', message: { type: 'honestyReviewStop' } });
  });

  it('every message they post passes the host\'s check unchanged', () => {
    for (const text of ['/trust', '/trust main', '/trust wt v1.2', '/trust-file x.py', '/trust-file', '/honesty-review', '/honesty-review-stop', '/start', `/start ${CONVERSATION}`]) {
      const result = resolveSlash(text, 's1');
      if (result.kind !== 'message') throw new Error(text);
      expect(parseWebviewMessage(JSON.parse(JSON.stringify(result.message)))).toEqual(result.message);
    }
  });
});
