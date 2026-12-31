// The shared host logic (src/host/): the bridge client over a scripted bridge, and ChatHost's
// flows with a fake view and fake dialogs. Both the VSCode extension and the browser pane run it.
import { describe, expect, it } from 'vitest';
import { BridgeCore, LaunchError, errorCode, errorText, type Launched, type Launcher } from '../../src/host/bridgeCore';
import { ChatHost, type ChatView, type HostUi } from '../../src/host/chatHost';
import type { SessionsUi } from '../../src/host/sessions';
import { setupCards, stoppedMessage } from '../../src/shared/chatModel';
import type { HostMessage, WebviewMessage } from '../../src/shared/messages';
import { applyEvent, honestyStoredNote, initialViewState, type ViewEvent, type ViewState } from '../../src/shared/viewState';

type Answer = (params: Record<string, unknown>) => unknown;

/** An answer that ends the scripted bridge without a reply, as a crash of `calu ide` would. */
const CRASH = Symbol('crash');

/**
 * A bridge that answers JSON-RPC requests from a table, over a `Launcher`, and records every
 * request in `requests`. A method without an entry is answered with `{}`, where the real bridge
 * answers with the error -32601. An answer that throws becomes an error reply with the error's
 * `code` (-32000 without one). The answer `CRASH` ends the bridge without a reply.
 */
class ScriptedBridge implements Launcher {
  readonly requests: { method: string; params: Record<string, unknown> }[] = [];
  /** How often the bridge was started. */
  launches = 0;
  private send: (chunk: string) => void = () => {};
  /** End the running bridge as a crash of `calu ide` would, with no request waiting. */
  crash: () => void = () => {};

  constructor(private readonly answers: Record<string, Answer>) {}

  launch(onData: (chunk: string) => void, onEnd: (description: string) => void): Launched {
    this.send = onData;
    this.crash = () => onEnd('was killed by SIGKILL');
    this.launches += 1;
    return {
      write: (line) => {
        const message = JSON.parse(line) as { id: number; method: string; params: Record<string, unknown> };
        this.requests.push({ method: message.method, params: message.params });
        const answer = this.answers[message.method];
        queueMicrotask(() => {
          try {
            const result = answer ? answer(message.params) : {};
            if (result === CRASH) onEnd('was killed by SIGKILL');
            else this.send(`${JSON.stringify({ jsonrpc: '2.0', id: message.id, result })}\n`);
          } catch (error) {
            const code = (error as { code?: number }).code ?? -32000;
            this.send(`${JSON.stringify({ jsonrpc: '2.0', id: message.id, error: { code, message: (error as Error).message } })}\n`);
          }
        });
      },
      end: async () => undefined,
      kill: () => undefined,
    };
  }

  /** Send a notification as the bridge would. */
  notify(method: string, params: Record<string, unknown>): void {
    this.send(`${JSON.stringify({ jsonrpc: '2.0', method, params })}\n`);
  }

  /** The params of the last request of a method. */
  last(method: string): Record<string, unknown> | undefined {
    return [...this.requests].reverse().find((r) => r.method === method)?.params;
  }
}

/** A chat view that keeps the state and what was sent to the view script. */
class FakeView implements ChatView {
  state: ViewState = initialViewState();
  readonly isVisible = true;
  readonly sent: HostMessage[] = [];
  dispatch(event: ViewEvent): void {
    this.state = applyEvent(this.state, event);
  }
  send(message: HostMessage): void {
    this.sent.push(message);
  }
  reveal(): void {}
}

/** Dialog answers and what the host asked. */
interface Script {
  confirm: boolean;
  inputs: (string | undefined)[];
  /** Index of the coding agent to choose; without it the choice is cancelled. */
  agent?: number;
  /** The conversation whose Fork button is used in the session picker; without it the pick is cancelled. */
  forkOf?: string;
  /** The session to choose in the session picker. */
  attachTo?: string;
  /** How many times "Show older conversations…" is chosen in the session picker, where it is offered. */
  older?: number;
  asked: string[];
}

/**
 * Build the platform's dialogs from a script; nothing is shown.
 *
 * Confirmations, input boxes and pickers are answered from `script`; each input box removes the
 * first entry of `script.inputs` and is cancelled when none is left. The questions, the titles of
 * the input boxes, the notifications and the offered coding agents are appended to
 * `script.asked`. No other call is recorded, `error`, `info` and `log` included.
 *
 * @param script The answers, and the list `asked` that this function's dialogs append to.
 * @returns The user interface for `ChatHost` and its sessions.
 */
function fakeUi(script: Script): HostUi & SessionsUi {
  return {
    log: () => undefined,
    confirm: async (question) => {
      script.asked.push(question);
      return script.confirm;
    },
    input: async (options) => {
      script.asked.push(options.title);
      return script.inputs.shift();
    },
    notify: async (_level, text) => {
      script.asked.push(text);
      return undefined;
    },
    flash: () => undefined,
    focused: () => true,
    notificationMode: () => 'decisions',
    activeFile: () => 'src/open.py',
    settingsChanged: () => undefined,
    offerInstall: () => undefined,
    sessionEvent: () => undefined,
    attached: () => undefined,
    handle: async () => undefined,
    error: () => undefined,
    info: () => undefined,
    pickSession: async (picks) => (script.older && script.older-- > 0 && picks.some((p) => !p.separator && p.choice.kind === 'older') ? { choice: { kind: 'older' }, fork: false } : script.attachTo ? { choice: { kind: 'attach', sessionId: script.attachTo }, fork: false } : script.forkOf ? { choice: { kind: 'stored', conversationId: script.forkOf }, fork: true } : undefined),
    pickAgent: async (agents) => {
      script.asked.push(...agents.map((a) => `${a.name} · ${a.model}`));
      return agents[script.agent ?? agents.length];
    },
    serverHelp: () => ({ command: 'calu serve', tool: 'plain', detach: '', note: '' }) as never,
    startServer: () => undefined,
    showServerHelp: async () => undefined,
    progress: (_t, work) => work(),
  };
}

const ATTACH = { session_id: 's1', events: [], complete: true };

/**
 * Builds a scripted bridge, a BridgeCore and a ChatHost, starts the host and waits 20 ms for
 * its first requests to finish. The caller must call `host.dispose()`.
 *
 * @param answers Replaces or adds the scripted bridge's answers by method name.
 * @param script Replaces or adds members of the scripted user interface (see `Script`). By
 *   default every confirmation is accepted, and every input box and picker is cancelled.
 * @param remembered The session id the host remembered from an earlier run, if any.
 * @returns The bridge, core, view, host, user interface script and the ids the host stored.
 */
async function started(answers: Record<string, Answer> = {}, script: Partial<Script> = {}, remembered?: string) {
  const bridge = new ScriptedBridge({
    'ide.initialize': () => ({ bridge_version: '1', protocol_version: undefined, workspace: '/w' }),
    'ide.status': () => ({ findings: [], database: { reachable: true }, locked: false }),
    'ide.attach': () => ATTACH,
    'ide.sessions': () => ({ running: [] }),
    'ide.agents': () => ({ agents: [{ harness: 'claude', name: 'Claude Code', model: 'opus' }] }),
    'session.call': () => ({}),
    ...answers,
  });
  const core = new BridgeCore({ line: () => undefined, append: () => undefined, warn: () => undefined }, 'test', '0', bridge, {
    ask: async () => undefined,
    stored: async () => undefined,
    store: async () => undefined,
    forget: async () => undefined,
    offerRemember: async () => false,
  });
  const view = new FakeView();
  const s: Script = { confirm: true, inputs: [], asked: [], ...script };
  const ui = fakeUi(s);
  const stored: (string | null)[] = [];
  const host = new ChatHost(core, view, ui, ui, (id) => stored.push(id), remembered);
  host.start();
  await core.ensureStarted();
  await new Promise((r) => setTimeout(r, 20));
  return { bridge, core, view, host, script: s, stored };
}

describe('BridgeCore', () => {
  it('initializes over the launcher and reports "running"', async () => {
    const { bridge, core, host } = await started();
    expect(core.status).toBe('running');
    expect(bridge.requests[0]).toEqual({ method: 'ide.initialize', params: { client: 'test', client_version: '0' } });
    host.dispose();
  });

  it('turns a launch failure with the code "missing" into the status "missing"', async () => {
    const failing: Launcher = {
      launch: () => {
        throw new LaunchError('missing', 'calu was not found');
      },
    };
    const core = new BridgeCore({ line: () => undefined, append: () => undefined, warn: () => undefined }, 't', '0', failing, {
      ask: async () => undefined,
      stored: async () => undefined,
      store: async () => undefined,
      forget: async () => undefined,
      offerRemember: async () => false,
    });
    await expect(core.ensureStarted()).rejects.toThrow('calu was not found');
    expect(core.status).toBe('missing');
  });

  it('asks for the calu user password again after an Escape or a refusal, and gives up after three refusals, saying what to do next', async () => {
    const needs = Object.assign(new Error('calu needs the calu user password (the one chosen at `calu setup`)'), {
      code: -32010,
    });
    const refused = Object.assign(new Error('That is not the calu user password.'), { code: -32010 });
    const bridge = new ScriptedBridge({
      'ide.initialize': () => ({ bridge_version: '1', workspace: '/w' }),
      'ide.sessions': () => {
        throw needs;
      },
      'ide.unlock': () => {
        throw refused;
      },
    });
    const answers: (string | undefined)[] = [undefined, 'a', 'b', 'c'];
    const asked: [string | undefined, number | undefined][] = [];
    const core = new BridgeCore({ line: () => undefined, append: () => undefined, warn: () => undefined }, 't', '0', bridge, {
      ask: async (problem, left) => {
        asked.push([problem, left]);
        return answers.shift();
      },
      stored: async () => undefined,
      store: async () => undefined,
      forget: async () => undefined,
      offerRemember: async () => false,
    });
    await core.ensureStarted();
    // Escape: the request fails with -32010 and says what did not happen.
    const dismissed = await core.request('ide.sessions', {}).catch((error: unknown) => error);
    expect(errorCode(dismissed)).toBe(-32010);
    expect(errorText(dismissed)).toBe(
      'Not done: no password was given. The next action that needs the database asks again.',
    );
    // A new action asks again; three refused passwords end the round.
    const gaveUp = await core.request('ide.sessions', {}).catch((error: unknown) => error);
    expect(errorText(gaveUp)).toBe(
      'Not done: the password was refused 3 times. The next action that needs the database asks again.',
    );
    expect(asked).toEqual([
      [undefined, undefined],
      [undefined, undefined],
      ['That is not the calu user password.', 2],
      ['That is not the calu user password.', 1],
    ]);
  });
});

describe('ChatHost', () => {
  it('attaches to the workspace session when the bridge runs, and reports its session id', async () => {
    const { bridge, view, host } = await started();
    expect(bridge.last('ide.attach')).toMatchObject({ session: null, after_seq: 0 });
    expect(view.state.session.sessionId).toBe('s1');
    bridge.notify('session.event', { method: 'user.input', params: { text: 'hello', seq: 1 } });
    await new Promise((r) => setTimeout(r, 5));
    host.dispose();
  });

  it('attaches to the remembered session again; one the bridge resumed is loaded whole and remembered (D280)', async () => {
    // After a restart of `calu serve`, the chat had to pick its session by hand (D280).
    // The bridge now resumes the named session and answers with the new one.
    const { bridge, view, host, stored } = await started(
      { 'ide.attach': (p) => (p.session === 'old' ? { session_id: 'new', events: [], complete: true } : ATTACH) },
      {},
      'old',
    );
    expect(bridge.requests.filter((r) => r.method === 'ide.attach').map((r) => r.params.session)).toEqual(['old']);
    expect(view.state.session.sessionId).toBe('new');
    expect(view.state.starting).toBeNull();
    expect(stored).toContain('new');
    host.dispose();
  });

  it.each([
    ['a remembered session', 's1'],
    ['no remembered session', undefined],
  ])('reports a bridge that ends while the setup is checked and does not start it again (%s)', async (_name, remembered) => {
    const { bridge, core, view, host } = await started({ 'ide.status': () => CRASH }, {}, remembered);
    expect(core.status).toBe('exited');
    expect(view.state.bridge.status).toBe('exited');
    expect(bridge.launches).toBe(1);
    expect(bridge.last('ide.attach')).toBeUndefined();
    // The person's restart is the way on.
    await core.restart().catch(() => undefined);
    expect(bridge.launches).toBe(2);
    host.dispose();
  });

  it('marks its own reattach as automatic; "Restart it" does not', async () => {
    // The owner, 2026-12-05: one session per directory, and two windows on one folder must
    // not stop each other's session in turn. This scripted bridge refuses the automatic
    // resume, as the real one does while another session runs in the directory and
    // `serve.one_session_per_directory` is on. The chat then attaches the workspace's session.
    const fail = (code: number, text: string) => {
      throw Object.assign(new Error(text), { code });
    };
    const { bridge, view, host } = await started(
      {
        'ide.attach': (p) => {
          if (p.session === null) return { ...ATTACH, session_id: 'other' };
          if (p.automatic === true) return fail(-32011, 'session other runs in its directory now');
          return { session_id: 'resumed', events: [], complete: true };
        },
      },
      {},
      'old',
    );
    const attaches = bridge.requests.filter((r) => r.method === 'ide.attach').map((r) => r.params);
    expect(attaches).toEqual([
      expect.objectContaining({ session: 'old', automatic: true }),
      expect.objectContaining({ session: null }),
    ]);
    expect(attaches[1]).not.toHaveProperty('automatic');
    expect(view.state.session.sessionId).toBe('other');
    // The chat says that this is not the conversation it was opened for (a link can name one).
    expect((view.state.items.main ?? []).flatMap((i) => (i.kind === 'notice' ? [i.text] : [])).join('\n')).toContain('does not run any more');
    // The person's own "Restart it" resumes the remembered session: no `automatic`.
    host.sessions.lastAttachedId = 'old';
    await host.handle({ type: 'reattach' });
    expect(bridge.last('ide.attach')).toMatchObject({ session: 'old' });
    expect(bridge.last('ide.attach')).not.toHaveProperty('automatic');
    expect(view.state.session.sessionId).toBe('resumed');
    host.dispose();
  });

  it('keeps a session it cannot attach again, asks with the "reattach-failed" card, and "Restart it" retries it (requirement 88)', async () => {
    let alive = false;
    const fail = (code: number, text: string) => {
      throw Object.assign(new Error(text), { code });
    };
    const { bridge, view, host, stored } = await started(
      {
        'ide.attach': (p) => {
          if (p.session === 'old1234567' && alive) return { session_id: 'resumed', events: [], complete: true };
          return fail(-32011, 'no session matches');
        },
      },
      {},
      'old1234567',
    );
    expect(stored).not.toContain(null);
    expect(host.sessions.lastAttachedId).toBe('old1234567');
    const hint = view.state.hints.find((h) => h.id === 'reattach-failed');
    // Not in the session list: the first 8 characters of the id name it.
    expect(hint?.message).toBe('The session old12345 could not be attached again: it no longer runs, and calu could not resume its conversation.');
    expect(view.state.hints.some((h) => h.id === 'no-session')).toBe(false);
    // "Restart it" asks for the remembered session again; the session that resumed it replaces it.
    alive = true;
    await host.handle({ type: 'reattach' });
    expect(bridge.last('ide.attach')).toMatchObject({ session: 'old1234567' });
    expect(view.state.session.sessionId).toBe('resumed');
    expect(stored[stored.length - 1]).toBe('resumed');
    expect(view.state.hints.some((h) => h.id === 'reattach-failed')).toBe(false);
    host.dispose();
  });

  it('does not count a locked bridge as a failed reattach, and tries the remembered session again at the next connect (requirement 88)', async () => {
    let locked = true;
    const { bridge, view, host, stored } = await started(
      {
        'ide.attach': (p) => {
          if (locked) throw Object.assign(new Error('calu needs the calu user password'), { code: -32010 });
          return p.session === 'old' ? { session_id: 'old', events: [], complete: true } : ATTACH;
        },
      },
      {},
      'old',
    );
    expect(host.sessions.lastAttachedId).toBe('old');
    expect(host.sessions.reattachFailure).toBeNull();
    expect(view.state.hints.some((h) => h.id === 'reattach-failed')).toBe(false);
    locked = false;
    await host.connectWorkspace(false);
    expect(bridge.requests.filter((r) => r.method === 'ide.attach').map((r) => r.params.session)).toEqual(['old', null, 'old']);
    expect(view.state.session.sessionId).toBe('old');
    expect(stored).not.toContain(null);
    host.dispose();
  });

  it('forgets the remembered session only on the user\'s Detach (requirement 88)', async () => {
    const { view, host, stored } = await started({ 'ide.attach': (p) => ({ ...ATTACH, session_id: p.session ?? 's1' }) }, {}, 'old');
    expect(host.sessions.lastAttachedId).toBe('old');
    await host.handle({ type: 'detach' });
    expect(host.sessions.lastAttachedId).toBeNull();
    expect(stored[stored.length - 1]).toBeNull();
    expect(view.state.hints.some((h) => h.id === 'no-session')).toBe(true);
    host.dispose();
  });

  it('pauses and resumes the session with pause.set', async () => {
    const { bridge, host } = await started();
    await host.handle({ type: 'setPause', paused: true });
    expect(bridge.last('session.call')).toEqual({ method: 'pause.set', params: { paused: true } });
    await host.handle({ type: 'setPause', paused: false });
    expect(bridge.last('session.call')).toEqual({ method: 'pause.set', params: { paused: false } });
    host.dispose();
  });

  it("stores the reporting level and the effort under the name of the session's harness", async () => {
    const snapshot = { state: 'idle', harness: 'pydantic_ai', agent_name: 'Pydantic AI', capabilities: { efforts: ['low'] } };
    const { bridge, host } = await started({ 'ide.attach': () => ({ ...ATTACH, snapshot }) });
    await host.handle({ type: 'setReportVerbosity', level: 'technical' });
    expect(bridge.last('session.call')).toEqual({
      method: 'conversation_settings.set',
      params: { key: 'pydantic_ai.report_verbosity', value: 'technical' },
    });
    await host.handle({ type: 'setEffort', effort: 'low' });
    expect(bridge.last('session.call')).toMatchObject({ params: { key: 'pydantic_ai.effort', value: 'low' } });
    host.dispose();
  });

  it('sends nothing for a value that is in force already, wherever it comes from', async () => {
    const snapshot = {
      state: 'idle',
      harness: 'pydantic_ai',
      capabilities: { efforts: ['low', 'high'] },
      effort: 'low',
      report_verbosity: 'technical',
      honesty: { mode: 'track' },
      conversation_settings: { own: {}, honesty_judging: 'edits' },
    };
    const { bridge, view, host } = await started({ 'ide.attach': () => ({ ...ATTACH, snapshot }) });
    const sent = async (message: WebviewMessage): Promise<unknown> => {
      const before = bridge.requests.length;
      await host.handle(message);
      return bridge.requests.slice(before).map((r) => r.params.params);
    };
    expect(await sent({ type: 'setHonestyMode', mode: 'track' })).toEqual([]);
    expect(await sent({ type: 'setHonestyJudging', judging: 'edits' })).toEqual([]);
    expect(await sent({ type: 'setEffort', effort: 'low' })).toEqual([]);
    expect(await sent({ type: 'setReportVerbosity', level: 'technical' })).toEqual([]);
    expect(view.state.items.main ?? []).toEqual([]);
    expect(await sent({ type: 'setHonestyMode', mode: 'enforce' })).toEqual([{ key: 'honesty.mode', value: 'enforce' }]);
    expect(await sent({ type: 'setHonestyJudging', judging: 'units' })).toEqual([{ key: 'honesty.judging', value: 'units' }]);
    // The conversation chose "high" for its next start: that is the value in force now, and the
    // effort it runs with is a change again.
    bridge.notify('session.event', { method: 'conversation_settings.changed', params: { settings: { own: { 'pydantic_ai.effort': 'high' }, honesty_judging: 'units' } } });
    expect(await sent({ type: 'setEffort', effort: 'high' })).toEqual([]);
    expect(await sent({ type: 'setEffort', effort: 'low' })).toEqual([{ key: 'pydantic_ai.effort', value: 'low' }]);
    host.dispose();
  });

  it('sends the text after /statusbar with statusbar.set and says what the session made of it, or why it refused', async () => {
    const { bridge, view, host } = await started({
      'session.call': (p) => {
        if (p.method !== 'statusbar.set') return {};
        const command = (p.params as { command: string }).command;
        if (command === '2') throw new Error('the interval must be 3 to 1000 interactions, not 2');
        return { enabled: true, every: 5, every_seconds: null, instructions: 'name the file', text: '', at: null };
      },
    });
    await host.handle({ type: 'setStatusbar', command: '5 name the file' });
    expect(bridge.last('session.call')).toEqual({ method: 'statusbar.set', params: { command: '5 name the file' } });
    await host.handle({ type: 'setStatusbar', command: '2' });
    const notices = (view.state.items.main ?? []).map((i) => (i.kind === 'notice' ? i.text : ''));
    expect(notices).toContain('Status bar on, every 5 interactions: name the file.');
    expect(notices).toContainEqual(expect.stringContaining('the interval must be 3 to 1000 interactions'));
    host.dispose();
  });

  it('sends an ARC command with arc.command and shows the answer, a refusal as an error', async () => {
    const { bridge, view, host } = await started({
      'session.call': (p) => {
        if (p.method !== 'arc.command') return {};
        const command = (p.params as { command: string }).command;
        if (command === 'join #calu-dev') return { ok: true, text: 'This session is in #calu-dev as calu, wake mention' };
        return { ok: false, text: 'this session is not in #ops' };
      },
    });
    await host.handle({ type: 'arcCommand', command: 'join #calu-dev' });
    expect(bridge.last('session.call')).toEqual({ method: 'arc.command', params: { command: 'join #calu-dev' } });
    await host.handle({ type: 'arcCommand', command: 'part #ops' });
    const notices = (view.state.items.main ?? []).filter((i) => i.kind === 'notice');
    expect(notices.map((i) => (i.kind === 'notice' ? [i.level, i.text] : []))).toEqual([
      ['info', 'ARC: This session is in #calu-dev as calu, wake mention'],
      ['error', 'ARC: this session is not in #ops'],
    ]);
    host.dispose();
  });

  it('puts a message back into the input when it could not be sent', async () => {
    const { view, host } = await started({
      'session.call': (p) => {
        if (p.method === 'chat.send') throw new Error('the session is gone');
        return {};
      },
    });
    await host.handle({ type: 'send', text: 'hi', delivery: 'queued', to: 'main', images: [] });
    expect(view.sent).toContainEqual({ type: 'restoreInput', text: 'hi' });
    host.dispose();
  });

  it('sends a held message now or retracts it and gives its text back to the view (D283)', async () => {
    const calls: Record<string, unknown>[] = [];
    const { view, host } = await started({
      'session.call': (p) => {
        calls.push(p);
        if (p.method === 'chat.retract') return { text: 'take this back' };
        return {};
      },
    });
    await host.handle({ type: 'sendQueuedNow', id: 'q1' });
    await host.handle({ type: 'retractQueued', id: 'q2' });
    expect(calls.filter((c) => String(c.method).startsWith('chat.'))).toEqual([
      { method: 'chat.send_now', params: { id: 'q1' } },
      { method: 'chat.retract', params: { id: 'q2' } },
    ]);
    expect(view.sent).toContainEqual({ type: 'retracted', text: 'take this back' });
    host.dispose();
  });

  it('gives nothing back when a retract is refused (Claude Code has the message)', async () => {
    const { view, host } = await started({
      'session.call': (p) => {
        if (p.method === 'chat.retract') throw new Error('Claude Code has this message already');
        return {};
      },
    });
    await host.handle({ type: 'retractQueued', id: 'q2' });
    expect(view.sent.some((m) => (m as { type: string }).type === 'retracted')).toBe(false);
    host.dispose();
  });

  it('trusts a commit only after the confirmation, with the worktree and rev typed', async () => {
    const trusted: Record<string, unknown>[] = [];
    const answers = {
      'session.call': (p: Record<string, unknown>) => {
        if (p.method === 'honesty.trust') {
          trusted.push(p.params as Record<string, unknown>);
          return { commit_id: 'abcdef1234567890', recorded: true };
        }
        return {};
      },
    };
    const yes = await started(answers, { inputs: ['agent-a1 main'] });
    await yes.host.handle({ type: 'honestyTrust', ask: 'rev' });
    expect(trusted).toEqual([{ rev: 'main', checkout: 'agent-a1' }]);
    expect(yes.script.asked).toContain('calu: trust main in the worktree agent-a1?');
    yes.host.dispose();

    trusted.length = 0;
    const no = await started(answers, { confirm: false });
    await no.host.handle({ type: 'honestyTrust', path: 'src/x.py' });
    expect(trusted).toEqual([]);
    no.host.dispose();

    const file = await started(answers, { inputs: [undefined] });
    await file.host.handle({ type: 'honestyTrust', ask: 'file' });
    expect(trusted).toEqual([]);
    file.host.dispose();
  });

  it('reads the stored honesty mode again when the session reports another mode, not with every report', async () => {
    // `calu config set honesty.mode track` in a shell: the session follows and reports the mode.
    // The header compares it with the stored mode and must not say "stored: off" then.
    let storedMode = 'off';
    const { host, view, bridge } = await started({
      'ide.settings.get': () => ({ rows: [{ key: 'honesty.mode', value: storedMode, is_set: true }] }),
    });
    const report = async (params: Record<string, unknown>): Promise<void> => {
      bridge.notify('session.event', { method: 'honesty.update', params });
      await new Promise((r) => setTimeout(r, 20));
    };
    const reads = () => bridge.requests.filter((r) => r.method === 'ide.settings.get').length;
    const note = () => honestyStoredNote(view.state.honesty, view.state.honestyStored, view.state.conversation);
    expect(view.state.honestyStored).toBe('off');

    storedMode = 'track';
    await report({ mode: 'track' });
    expect(view.state.honestyStored).toBe('track');
    expect(note()).toBe('');

    const before = reads();
    await report({ mode: 'track', unreviewed_count: 2 });
    expect(reads()).toBe(before);

    // The other direction: the value was removed, and the default "off" holds again.
    storedMode = 'off';
    await report({ mode: 'off' });
    expect(view.state.honestyStored).toBe('off');
    expect(note()).toBe('');

    // The conversation chose its own mode and the stored one stays: the header still knows it.
    await report({ mode: 'enforce' });
    expect(view.state.honestyStored).toBe('off');
    expect(note()).toBe('stored: off');
    host.dispose();
  });

  it('answers honestyGraphGet with the graph of the attached session, or with the error', async () => {
    const graph = { nodes: [{ id: 'a.py:f', path: 'a.py', line: 3, name: 'f', kind: 'unit', state: 'dishonest' }], edges: [], mode: 'track' };
    let fail = false;
    const { host, view, bridge } = await started({
      'session.call': (p) => {
        if (p.method !== 'honesty.graph') return {};
        if (fail) throw new Error('no session is attached');
        return graph;
      },
    });
    const noticesBefore = JSON.stringify(view.state.items);
    await host.handle({ type: 'honestyGraphGet' });
    expect(bridge.last('session.call')).toEqual({ method: 'honesty.graph', params: {} });
    expect(view.sent.at(-1)).toEqual({ type: 'honestyGraph', sessionId: 's1', graph });

    fail = true;
    await host.handle({ type: 'honestyGraphGet' });
    expect(view.sent.at(-1)).toEqual({ type: 'honestyGraph', sessionId: 's1', graph: null, error: 'no session is attached' });
    // The graph view shows the error itself: the chat gets no notice.
    expect(JSON.stringify(view.state.items)).toBe(noticesBefore);
    host.dispose();
  });

  it('marks a unit as dishonest only with a typed reason, and drops code to judge again', async () => {
    const calls: { method: unknown; params: unknown }[] = [];
    const answers = {
      'session.call': (p: Record<string, unknown>) => {
        if (String(p.method).startsWith('honesty.')) calls.push({ method: p.method, params: p.params });
        return {};
      },
    };
    const typed = await started(answers, { inputs: ['  it also deletes the cache  '] });
    await typed.host.handle({ type: 'honestyMark', path: 'src/x.py', symbol: 'Parser.parse' });
    expect(typed.script.asked).toContain('calu: mark as dishonest');
    expect(calls).toEqual([{ method: 'honesty.mark', params: { path: 'src/x.py', symbol: 'Parser.parse', reason: 'it also deletes the cache' } }]);
    await typed.host.handle({ type: 'honestyDismiss', recheckIds: [4, 9] });
    expect(calls.at(-1)).toEqual({ method: 'honesty.dismiss', params: { recheck_ids: [4, 9] } });
    typed.host.dispose();

    calls.length = 0;
    for (const answer of [undefined, '   ']) {
      const cancelled = await started(answers, { inputs: [answer] });
      await cancelled.host.handle({ type: 'honestyMark', path: 'src/x.py', symbol: '' });
      expect(calls).toEqual([]);
      cancelled.host.dispose();
    }
  });

  it('shows the attach and the restore of the conversation while they run, then clears them', async () => {
    const { bridge, view, host } = await started();
    view.dispatch({ method: 'ui.sessions', params: { running: [{ id: 's2', name: 'refactor', directory: '/w', state: 'idle', open_escalations: 0, here: true, stale: false }] } });
    const busy: unknown[] = [];
    const apply = view.dispatch.bind(view);
    view.dispatch = (event) => {
      if (event.method === 'ui.busy') busy.push(event.params);
      apply(event);
    };
    await host.handle({ type: 'switchSession', sessionId: 's2' });
    await new Promise((r) => setTimeout(r, 10));
    expect(bridge.last('ide.attach')).toMatchObject({ session: 's2' });
    expect(busy).toContainEqual({ id: 'attach', text: 'Attaching to refactor…' });
    expect(busy).toContainEqual({ id: 'history', text: 'Restoring the conversation…' });
    expect(busy).toContainEqual({ id: 'history' });
    expect(view.state.busy).toEqual([]);
    host.dispose();
  });

  it('drops a second session change while one runs, and says why', async () => {
    const flashed: string[] = [];
    const { bridge, view, host } = await started();
    (host as unknown as { ui: HostUi }).ui.flash = (text) => flashed.push(text);
    view.dispatch({ method: 'ui.sessions', params: { running: [{ id: 's2', name: '', directory: '/w', state: 'idle', open_escalations: 0, here: true, stale: false }] } });
    view.dispatch({ method: 'ui.busy', params: { id: 'attach', text: 'Attaching to w…' } });
    const before = bridge.requests.length;
    await host.handle({ type: 'switchSession', sessionId: 's2' });
    await host.handle({ type: 'newSession' });
    expect(bridge.requests.length).toBe(before);
    expect(flashed).toEqual([expect.stringContaining('Attaching to w…'), expect.stringContaining('Attaching to w…')]);
    // Restoring the conversation blocks nothing.
    view.dispatch({ method: 'ui.busy', params: { id: 'attach' } });
    view.dispatch({ method: 'ui.busy', params: { id: 'history', text: 'Restoring the conversation…' } });
    await host.handle({ type: 'switchSession', sessionId: 's2' });
    expect(bridge.last('ide.attach')).toMatchObject({ session: 's2' });
    host.dispose();
  });

  it('says in the chat when the earlier turns could not be restored', async () => {
    const { view, host } = await started({
      'session.call': (p) => {
        if (p.method === 'session.history') throw new Error('the database did not answer');
        return {};
      },
    });
    const notices = (view.state.items.main ?? []).filter((i) => i.kind === 'notice').map((i) => (i.kind === 'notice' ? i.text : ''));
    expect(notices).toContainEqual(expect.stringContaining('the database did not answer'));
    expect(view.state.busy).toEqual([]);
    host.dispose();
  });

  it('restores the earlier turns after a reconnect that came before their answer', async () => {
    const history = { turns: [{ index: 1, user_inputs: ['an old question'], answer: 'an old answer', ended_at: '2026-12-28T10:00:00Z' }] };
    const live = { method: 'log', params: { seq: 7, level: 'info', message: 'live' } };
    let lost = true;
    const { bridge, core, view, host } = await started({
      'ide.attach': (p) => ({ ...ATTACH, events: p.after_seq === 7 ? [] : [live] }),
      'session.call': (p) => {
        if (p.method !== 'session.history') return {};
        return lost ? CRASH : history;
      },
    });
    const asked = () => bridge.requests.filter((r) => r.method === 'session.call' && r.params.method === 'session.history').length;
    const shown = () => JSON.stringify(view.state.items.main ?? []);
    expect(asked()).toBe(1);
    expect(shown()).not.toContain('an old question');

    lost = false;
    await core.ensureStarted();
    await new Promise((r) => setTimeout(r, 20));
    expect(bridge.last('ide.attach')).toMatchObject({ session: 's1', after_seq: 7 });
    expect(shown().split('an old question').length - 1).toBe(1);

    // A reconnect with the earlier turns in place asks for them no more.
    bridge.crash();
    await core.ensureStarted();
    await new Promise((r) => setTimeout(r, 20));
    expect(bridge.launches).toBe(3);
    expect(asked()).toBe(2);
    expect(shown().split('an old question').length - 1).toBe(1);
    host.dispose();
  });

  it('reports when an entered password is checked', async () => {
    const bridge = new ScriptedBridge({ 'ide.initialize': () => ({ bridge_version: '1', workspace: '/w' }), 'ide.unlock': () => ({ unlocked: ['user'] }) });
    const core = new BridgeCore({ line: () => undefined, append: () => undefined, warn: () => undefined }, 't', '0', bridge, {
      ask: async () => 'secret',
      stored: async () => undefined,
      store: async () => undefined,
      forget: async () => undefined,
      offerRemember: async () => false,
    });
    const checks: boolean[] = [];
    core.onPasswordCheck((checking) => checks.push(checking));
    expect(await core.unlock()).toBe(true);
    expect(checks).toEqual([true, false]);
    core.dispose();
  });

  const AGENTS = [
    { harness: 'claude', name: 'Claude Code', model: 'opus' },
    { harness: 'pydantic_ai', name: 'Pydantic AI', model: null },
    { harness: 'pydantic_ai', name: 'Pydantic AI', model: 'mistral:flash' },
  ];
  const S2 = { ...ATTACH, session_id: 's2' };

  it('a new session asks nothing while there is one coding agent with one model', async () => {
    const { bridge, host, script } = await started({ 'ide.start': () => S2 });
    await host.handle({ type: 'newSession' });
    expect(script.asked).toEqual([]);
    expect(bridge.last('ide.start')).toEqual({ kind: 'new' });
    expect(host.sessions.attachedId).toBe('s2');
    host.dispose();
  });

  it('a new session runs on the coding agent and the model the user chose', async () => {
    const { bridge, host, script } = await started({ 'ide.agents': () => ({ agents: AGENTS }), 'ide.start': () => S2 }, { agent: 2 });
    await host.handle({ type: 'newSession' });
    expect(script.asked).toEqual(['Claude Code · opus', 'Pydantic AI · null', 'Pydantic AI · mistral:flash']);
    expect(bridge.last('ide.start')).toEqual({ kind: 'new', harness: 'pydantic_ai', model: 'mistral:flash' });
    expect(host.sessions.attachedId).toBe('s2');
    host.dispose();
  });

  it('starts nothing when the choice of the coding agent is cancelled', async () => {
    const { bridge, view, host } = await started({ 'ide.agents': () => ({ agents: AGENTS }), 'ide.start': () => S2 });
    await host.handle({ type: 'newSession' });
    expect(bridge.last('ide.start')).toBeUndefined();
    expect(view.state.starting).toBeNull();
    expect(host.sessions.attachedId).toBe('s1');
    host.dispose();
  });

  it('starts a session without a choice on a calu that does not know `ide.agents`', async () => {
    const unknown = () => {
      throw Object.assign(new Error("calu ide has no method 'ide.agents'"), { code: -32601 });
    };
    const { bridge, host } = await started({ 'ide.agents': unknown, 'ide.start': () => S2 });
    await host.handle({ type: 'newSession' });
    expect(bridge.last('ide.start')).toEqual({ kind: 'new' });
    host.dispose();
  });

  it('asks for a password once, and starts nothing without it', async () => {
    // The prompts are not counted. The test checks that `ide.start`, which would ask a second
    // time, is not sent.
    const locked = () => {
      throw Object.assign(new Error('calu needs the calu user password'), { code: -32010 });
    };
    const { bridge, view, host } = await started({ 'ide.agents': locked, 'ide.start': () => S2 });
    await host.handle({ type: 'newSession' });
    expect(bridge.last('ide.start')).toBeUndefined();
    expect(view.state.starting).toBeNull();
    host.dispose();
  });

  it('/start resumes the conversation of the stopped session, or the one named, in this folder', async () => {
    const attach = { ...ATTACH, snapshot: { state: 'stopped', workspace: '/w', conversation_id: 'C1' } };
    const { bridge, host, script } = await started({ 'ide.attach': () => attach, 'ide.start': () => ({ ...ATTACH, session_id: 's2' }) });
    await host.handle({ type: 'startConversation' });
    expect(bridge.last('ide.start')).toEqual({ kind: 'resume', conversation_id: 'C1' });
    expect(host.sessions.attachedId).toBe('s2');
    expect(script.asked).toEqual([]);
    // s2 runs: the person is asked first (and confirms here).
    await host.handle({ type: 'startConversation', conversationId: 'C9' });
    expect(script.asked).toEqual(['calu: take up the conversation C9?']);
    expect(bridge.last('ide.start')).toEqual({ kind: 'resume', conversation_id: 'C9' });
    host.dispose();
  });

  it.each([
    ['it said that it stopped', true],
    ['it was killed', false],
  ])('goes on with the conversation after a quick restart of the server: %s', async (_when, said) => {
    const { bridge, view, host, script } = await started({
      'ide.attach': (p) => ({ ...ATTACH, session_id: p.automatic ? 's2' : 's1' }),
      'ide.status': () => ({ findings: [], database: { reachable: true }, server: { sessions_running: 0, servers_running: 1 }, locked: false }),
    });
    if (said) bridge.notify('session.event', { method: 'session.state', params: { state: 'stopped' } });
    bridge.notify('ide.link', { state: 'reconnecting', message: 'no reason given' });
    bridge.notify('ide.link', { state: 'lost', message: 'gone', cause: 'unreachable' });
    await new Promise((r) => setTimeout(r, 20));
    expect(host.sessions.attachedId).toBe('s2');
    expect(setupCards(view.state)).toEqual([]);
    expect(script.asked).toEqual([]);
    host.dispose();
  });

  it.each([
    ['it said that it stopped', true],
    ['it said nothing', false],
  ])('follows a session that was started again under a new id: %s', async (_when, said) => {
    const { bridge, host, script } = await started({ 'ide.attach': (p) => ({ ...ATTACH, session_id: p.automatic ? 's2' : 's1' }) });
    if (said) bridge.notify('session.event', { method: 'session.state', params: { state: 'stopped' } });
    bridge.notify('ide.link', { state: 'lost', message: 'attach again', cause: 'restarted' });
    await new Promise((r) => setTimeout(r, 20));
    expect(bridge.last('ide.attach')).toEqual({ session: 's1', after_seq: 0, automatic: true });
    expect(host.sessions.attachedId).toBe('s2');
    expect(script.asked).toEqual([]);
    host.dispose();
  });

  it('offers to attach by hand if the restarted session is not found', async () => {
    let lost = false;
    const { bridge, host, script } = await started({
      'ide.attach': () => {
        if (lost) throw Object.assign(new Error('no session'), { code: -32011 });
        return ATTACH;
      },
    });
    lost = true;
    bridge.notify('ide.link', { state: 'lost', message: 'attach again', cause: 'restarted' });
    await new Promise((r) => setTimeout(r, 20));
    expect(script.asked).toEqual(['calu: the connection to the session was lost: attach again']);
    expect(host.sessions.attachedId).toBeNull();
    host.dispose();
  });

  const serverGone = 'calu: the calu server stopped; the session ended with it.';
  it.each([
    ['it said so, a server runs', true, 1, ['session-stopped'], []],
    ['it said so, the server cannot be asked', true, undefined, ['session-stopped'], []],
    ['it said so, no server runs', true, 0, ['session-stopped', 'server-stopped'], [serverGone]],
    ['it was killed, a server runs', false, 1, ['session-stopped'], []],
    ['it was killed, the server cannot be asked', false, undefined, ['session-stopped', 'server-stopped'], [serverGone]],
    ['it was killed with its server', false, 0, ['session-stopped', 'server-stopped'], [serverGone]],
  ])('an ended session keeps its card after its connection is lost, and it resumes: %s', async (_when, said, servers, cards, asked) => {
    const attach = { ...ATTACH, snapshot: { state: 'idle', workspace: '/w', conversation_id: 'C1' } };
    const { bridge, view, host, script } = await started({
      // Another session took the directory over: the editor's own reattach is refused.
      'ide.attach': (p) => {
        if (p.automatic) throw Object.assign(new Error('session other runs there'), { code: -32011 });
        return attach;
      },
      'ide.start': () => ({ ...attach, session_id: 's2' }),
      'ide.status': () => ({ findings: [], database: { reachable: true }, server: { sessions_running: 0, servers_running: servers }, locked: false }),
    });
    if (said) bridge.notify('session.event', { method: 'session.state', params: { state: 'stopped' } });
    bridge.notify('ide.link', { state: 'reconnecting', message: 'no reason given' });
    bridge.notify('ide.link', { state: 'lost', message: 'gone', cause: 'unreachable' });
    await new Promise((r) => setTimeout(r, 20));
    expect(setupCards(view.state).map((c) => c.id)).toEqual(cards);
    expect(script.asked).toEqual(asked);
    await host.handle({ type: 'startConversation' });
    expect(bridge.last('ide.start')).toEqual({ kind: 'resume', conversation_id: 'C1' });
    expect(host.sessions.attachedId).toBe('s2');
    expect(stoppedMessage(view.state)).toBe('');
    host.dispose();
  });

  describe('a chosen session whose process is gone', () => {
    const row = (id: string, conversation: string | null, stale = true) => ({ id, name: '', directory: `/w/${id}`, state: 'idle', conversation_id: conversation, open_escalations: 0, started_at: '', stale, here: true });
    const attached = { ...ATTACH, snapshot: { state: 'idle', workspace: '/w', conversation_id: 'C1' } };
    const list = [row('s1', 'C1', false), row('same', 'C1'), row('none', null), row('other', 'C5'), row('late', 'C6', false)];
    /** Attached to s1; an attach by another id gives the session that continues that conversation. */
    const start = (script: Partial<Script> = {}) =>
      started({ 'ide.attach': (p) => (p.session === null || p.session === 's1' ? attached : { ...attached, session_id: 's7' }), 'ide.sessions': () => ({ running: list }) }, script);
    const notices = (view: FakeView): string[] => (view.state.items.main ?? []).flatMap((i) => (i.kind === 'notice' ? [i.text] : []));

    it.each([
      ['same', 'The session same (same) seems to be gone: its process no longer reports to calu. The session in this chat continues its conversation.'],
      ['none', 'The session none (none) seems to be gone: its process no longer reports to calu. It has no conversation to resume.'],
    ])('says why nothing happens (%s)', async (id, text) => {
      const { bridge, view, host, script } = await start();
      const before = bridge.requests.length;
      await host.handle({ type: 'switchSession', sessionId: id });
      expect(notices(view)).toEqual([text]);
      expect(script.asked).toEqual([]);
      expect(bridge.requests.slice(before)).toEqual([]);
      host.dispose();
    });

    it('offers to resume its conversation, from the list and from the picker', async () => {
      const no = await start({ confirm: false });
      await no.host.handle({ type: 'switchSession', sessionId: 'other' });
      expect(no.script.asked).toEqual(['calu: resume the conversation of other (other)?']);
      expect(no.host.sessions.attachedId).toBe('s1');
      no.host.dispose();
      const yes = await start({ attachTo: 'other' });
      await yes.host.sessions.pick();
      expect(yes.script.asked).toEqual(['calu: resume the conversation of other (other)?']);
      expect(yes.bridge.last('ide.attach')).toEqual({ session: 'other', after_seq: 0 });
      expect(yes.host.sessions.attachedId).toBe('s7');
      expect(notices(yes.view)).toEqual(['The session other (other) no longer runs. The session in this chat continues its conversation.']);
      yes.host.dispose();
    });

    it('offers it too once the session in this chat, which ran that conversation, stopped', async () => {
      const { bridge, host, script } = await start({ confirm: false });
      bridge.notify('session.event', { method: 'session.state', params: { state: 'stopped' } });
      await host.handle({ type: 'switchSession', sessionId: 'same' });
      expect(script.asked).toEqual(['calu: resume the conversation of same (same)?']);
      host.dispose();
    });

    it('says so as well if the list did not know yet that it is gone, and nothing for one that runs', async () => {
      const { view, host, script } = await start();
      await host.handle({ type: 'switchSession', sessionId: 'late' });
      expect(notices(view)).toEqual(['The session late (late) no longer runs. The session in this chat continues its conversation.']);
      await host.handle({ type: 'switchSession', sessionId: 's1' });
      expect(notices(view)).toEqual([]);
      expect(script.asked).toEqual([]);
      host.dispose();
    });
  });

  it("names a fork made with the picker's Fork button, and cuts it before the turn that was typed", async () => {
    /** A bridge that lists the conversations C6 and C7 with these names. */
    const named = (...names: string[]) => ({
      'ide.initialize': () => ({ bridge_version: '1', protocol_version: undefined, workspace: '/home/me/demo' }),
      'ide.sessions': () => ({ running: [], stored: names.map((name, n) => ({ conversation_id: `C${n + 6}`, name, last_input: 'x', turns: 1, age_s: 1, running: false, outside: false })) }),
      'ide.start': () => ({ ...ATTACH, session_id: 's2' }),
    });
    const answers = named('other', '');
    const whole = await started(answers, { forkOf: 'C7', inputs: [''] });
    await whole.host.sessions.pick();
    expect(whole.bridge.last('ide.start')).toEqual({ kind: 'fork', conversation_id: 'C7', name: 'fork of demo' });
    whole.host.dispose();

    // `ide.start` refuses `fork_before_turn` with any kind but "resume".
    const cut = await started(answers, { forkOf: 'C7', inputs: [' 3 '] });
    await cut.host.sessions.pick();
    expect(cut.bridge.last('ide.start')).toEqual({ kind: 'resume', conversation_id: 'C7', fork_before_turn: 3, name: 'fork of demo' });
    cut.host.dispose();

    // A conversation with a name gives it to its fork.
    const own = await started(named('other', 'parser work'), { forkOf: 'C7', inputs: [''] });
    await own.host.sessions.pick();
    expect(own.bridge.last('ide.start')).toEqual({ kind: 'fork', conversation_id: 'C7', name: 'fork of parser work' });
    own.host.dispose();
  });

  it('lists more stored conversations each time older ones are asked for, until there are no more', async () => {
    const asked: unknown[] = [];
    const all = Array.from({ length: 120 }, (_, n) => ({ conversation_id: `C${n}`, last_input: 'x', turns: 1, age_s: n, running: false, outside: false }));
    const answers: Record<string, Answer> = {
      'ide.sessions': (p) => {
        asked.push(p);
        const limit = typeof p.limit === 'number' ? p.limit : 20;
        return { running: [], stored: all.slice(0, limit), more: all.length > limit };
      },
      'ide.start': () => ({ ...ATTACH, session_id: 's2' }),
    };
    const { bridge, host } = await started(answers, { older: 9, forkOf: 'C119', inputs: [''] });
    asked.length = 0;
    await host.sessions.pick();
    // What follows is the refresh of the list after the start.
    expect(asked.slice(0, 3)).toEqual([{}, { limit: 100 }, { limit: 500 }]);
    expect(bridge.last('ide.start')).toMatchObject({ kind: 'fork', conversation_id: 'C119' });
    host.dispose();
  });

  it('/start asks first while the attached session runs, and needs a conversation', async () => {
    const running = { ...ATTACH, snapshot: { state: 'idle', workspace: '/w', conversation_id: 'C1' } };
    const { bridge, host, script } = await started({ 'ide.attach': () => running, 'ide.start': () => ({ ...ATTACH, session_id: 's2' }) }, { confirm: false });
    await host.handle({ type: 'startConversation', conversationId: 'C9' });
    expect(script.asked).toEqual(['calu: take up the conversation C9?']);
    expect(bridge.last('ide.start')).toBeUndefined();
    await host.handle({ type: 'detach' });
    await host.handle({ type: 'startConversation' });
    expect(script.asked[1]).toBe('calu: this chat has no conversation to take up. /start <conversation id> names one.');
    expect(bridge.last('ide.start')).toBeUndefined();
    host.dispose();
  });

  it('does not store "Check my own saves" without an attached session', async () => {
    const attach = { ...ATTACH, snapshot: { state: 'idle', workspace: '/w', project: 'demo' } };
    const { bridge, view, host } = await started({ 'ide.attach': () => attach });
    view.dispatch({ method: 'ui.link', params: { state: 'lost', cause: 'unreachable', message: 'the session ended' } });
    await host.handle({ type: 'setCheckHumanEdits', value: true });
    expect(bridge.last('ide.settings.set')).toBeUndefined();
    expect(view.state.checkHumanEdits).toBeNull();
    host.dispose();
  });

  it('leaves the platform its own messages', async () => {
    const handled: string[] = [];
    const { host } = await started();
    (host as unknown as { ui: HostUi }).ui.handle = async (m) => {
      handled.push(m.type);
    };
    await host.handle({ type: 'openSettings' });
    await host.handle({ type: 'showLog' });
    expect(handled).toEqual(['openSettings', 'showLog']);
    host.dispose();
  });
});

/** Password functions that answer nothing. */
const noPasswords = {
  ask: async () => undefined,
  stored: async () => undefined,
  store: async () => undefined,
  forget: async () => undefined,
  offerRemember: async () => false,
};

/**
 * A launcher that opens a connection only when the test calls its `open` entry, as the pane's
 * launcher does while a person types the password of `calu web`. A killed connection ends.
 */
class SlowLauncher implements Launcher {
  /** One entry per `launch`, in order: call it to open that connection. */
  readonly open: (() => void)[] = [];
  /** The indexes of the connections that were killed. */
  readonly killed: number[] = [];

  /** @param silent The indexes of the connections whose bridge never answers `ide.initialize`. */
  constructor(private readonly silent: number[] = []) {}

  launch(onData: (chunk: string) => void, onEnd: (description: string) => void): Promise<Launched> {
    const index = this.open.length;
    const bridge = new ScriptedBridge({ 'ide.initialize': () => ({ bridge_version: '1', workspace: '/w' }) });
    const link = bridge.launch(onData, onEnd);
    const end = (): void => onEnd('ended');
    return new Promise((resolve) => {
      this.open.push(() =>
        resolve({
          ...link,
          write: (line) => {
            if (!(this.silent.includes(index) && line.includes('"ide.initialize"'))) link.write(line);
          },
          end: async () => end(),
          kill: () => {
            this.killed.push(index);
            end();
          },
        }),
      );
    });
  }
}

describe('BridgeCore stopped while it starts', () => {
  /** A client on a slow launcher, with the statuses it reported. */
  function slow(launcher = new SlowLauncher()) {
    const core = new BridgeCore({ line: () => undefined, append: () => undefined, warn: () => undefined }, 't', '0', launcher, noPasswords);
    const statuses: string[] = [];
    core.onStatus((event) => statuses.push(event.status));
    return { core, launcher, statuses };
  }
  const settle = (): Promise<void> => new Promise((r) => setTimeout(r, 5));

  it('stays stopped and ends the connection that opens after the stop', async () => {
    const { core, launcher, statuses } = slow();
    const start = core.ensureStarted().catch((error: unknown) => errorText(error));
    await core.stop();
    launcher.open[0]();
    expect(await start).toBe('The start of calu was stopped.');
    expect(statuses).toEqual(['starting', 'stopped']);
    expect(launcher.killed).toEqual([0]);
  });

  it('restart opens a new connection, and the old one does not disturb it', async () => {
    const { core, launcher, statuses } = slow();
    const first = core.ensureStarted().catch((error: unknown) => errorText(error));
    const second = core.restart();
    await settle();
    expect(launcher.open).toHaveLength(2);
    // The stopped start ends while the new one still waits for its connection.
    launcher.open[0]();
    expect(await first).toBe('The start of calu was stopped.');
    expect(core.status).toBe('starting');
    launcher.open[1]();
    await second;
    expect(statuses).toEqual(['starting', 'stopped', 'starting', 'running']);
    expect(launcher.killed).toEqual([0]);
    core.dispose();
  });

  it('restart during ide.initialize starts again and reports no error', async () => {
    const { core, launcher, statuses } = slow(new SlowLauncher([0]));
    const first = core.ensureStarted().catch((error: unknown) => errorText(error));
    launcher.open[0]();
    await settle();
    const second = core.restart();
    await settle();
    launcher.open[1]();
    await second;
    expect(await first).toBe('The start of calu was stopped.');
    expect(statuses).toEqual(['starting', 'stopped', 'starting', 'running']);
    core.dispose();
  });

  it('dispose ends the connection that opens afterwards', async () => {
    const { core, launcher } = slow();
    const start = core.ensureStarted().catch((error: unknown) => errorText(error));
    core.dispose();
    launcher.open[0]();
    expect(await start).toBe('The start of calu was stopped.');
    expect(launcher.killed).toEqual([0]);
  });
});

describe('the "no-server" hint', () => {
  const fail = (code: number, text: string) => {
    throw Object.assign(new Error(text), { code });
  };

  it('goes away when a server answers the next request, also with a refusal', async () => {
    let code = -32013;
    const { view, host } = await started({ 'ide.attach': () => fail(-32011, 'no session'), 'ide.start': () => fail(code, 'not started') });
    const shown = (): boolean => view.state.hints.some((h) => h.id === 'no-server');
    await host.handle({ type: 'newSession' });
    expect(shown()).toBe(true);
    // The user takes the next request back: nothing is known about the server.
    code = -32018;
    await host.handle({ type: 'newSession' });
    expect(shown()).toBe(true);
    code = -32014;
    await host.handle({ type: 'newSession' });
    expect(host.sessions.noServer).toBe(false);
    expect(shown()).toBe(false);
    host.dispose();
  });

  it('goes away when a server refuses to resume the remembered session', async () => {
    let code = -32013;
    const { view, host } = await started({ 'ide.attach': () => fail(code, 'not resumed') }, {}, 'old');
    expect(view.state.hints.some((h) => h.id === 'no-server')).toBe(true);
    code = -32014;
    await host.handle({ type: 'reattach' });
    expect(host.sessions.reattachFailure?.problem).toBe('refused');
    expect(view.state.hints.some((h) => h.id === 'no-server')).toBe(false);
    host.dispose();
  });
});

describe('"Rewind to before this message"', () => {
  it('says before it starts that the current session stops, and how to take it up again', async () => {
    const attach = { ...ATTACH, snapshot: { state: 'idle', workspace: '/w', conversation_id: 'C1' } };
    const { bridge, host } = await started({ 'ide.attach': () => attach });
    const details: string[] = [];
    (host as unknown as { ui: HostUi }).ui.confirm = async (_question, detail) => {
      details.push(detail);
      return false;
    };
    await host.handle({ type: 'rewindBefore', turn: 2 });
    expect(details).toHaveLength(1);
    expect(details[0]).toContain('The current session stops when the new one starts, unless serve.one_session_per_directory is off.');
    expect(details[0]).toContain('/start C1 takes its conversation up again.');
    expect(details[0]).not.toContain('keeps running');
    expect(bridge.last('ide.start')).toBeUndefined();
    host.dispose();
  });
});

describe('the notification of a step that waits', () => {
  /** Starts a host whose window is in the background; each notification is answered by `choose`. */
  async function unseen(choose: (buttons: string[]) => Promise<string | undefined>) {
    const setup = await started({ 'ide.attach': () => ({ ...ATTACH, snapshot: { state: 'running', workspace: '/w' } }) });
    const shown: { text: string; buttons: string[] }[] = [];
    const flashed: string[] = [];
    const ui = (setup.host as unknown as { ui: HostUi }).ui;
    ui.focused = () => false;
    ui.flash = (text) => flashed.push(text);
    ui.notify = async (_level, text, ...buttons) => {
      shown.push({ text, buttons });
      return choose(buttons);
    };
    const event = async (method: string, params: Record<string, unknown>) => {
      setup.bridge.notify('session.event', { method, params });
      await new Promise((r) => setTimeout(r, 5));
    };
    const ask = (id: string, tool_input: Record<string, unknown>, extra: Record<string, unknown> = {}) =>
      event('escalation.request', { escalation_id: id, tool_name: 'Bash', tool_input, reason: '', ...extra });
    const decided = () => setup.bridge.requests.filter((r) => r.params.method === 'escalation.decide').map((r) => r.params.params);
    return { ...setup, shown, flashed, event, ask, decided };
  }

  it('offers Allow only with the whole command in its text', async () => {
    const { host, shown, ask } = await unseen(async () => undefined);
    await ask('1', { command: 'git push origin main', description: 'Push' });
    await ask('2', { command: 'make\nrm -rf /' });
    await ask('3', { command: `echo ${'x'.repeat(300)}; rm -rf /` });
    await ask('4', { command: 'ls \u202egnp' });
    await ask('5', { command: 'ls', dangerouslyDisableSandbox: true });
    await ask('6', { command: 'echo [ls](command:x)' });
    await ask('7', { file_path: 'src/a.py', old_string: 'a', new_string: 'b' }, { tool_name: 'Edit', subject: 'src/a.py' });
    // Why a person is asked belongs to the decision too.
    await ask('8', { command: './run.sh' }, { reason: 'It runs outside the sandbox.' });
    await ask('9', { command: './run.sh' }, { reason: 'long '.repeat(60) });
    await ask('10', { command: 'echo a  b' });
    expect(shown[0]).toEqual({ text: 'calu: approval needed: Bash: git push origin main', buttons: ['Allow', 'Deny', 'Open'] });
    expect(shown.slice(1, 7).map((n) => n.buttons)).toEqual(Array(6).fill(['Deny', 'Open']));
    expect(shown[7]).toEqual({ text: 'calu: approval needed: Bash: ./run.sh — It runs outside the sandbox.', buttons: ['Allow', 'Deny', 'Open'] });
    expect(shown[8].buttons).toEqual(['Deny', 'Open']);
    expect(shown[9].buttons).toEqual(['Allow', 'Deny', 'Open']);
    expect(shown[1].text).toBe('calu: approval needed: Bash: make rm -rf /');
    expect(shown[2].text.endsWith('x…')).toBe(true);
    expect(shown[3].text).toContain('⟦RLO⟧');
    expect(shown[5].text).not.toContain('](');
    expect(shown[6].text).toBe('calu: approval needed: Edit: src/a.py');
    host.dispose();
  });

  it('decides its own step, and nothing once that step was decided elsewhere', async () => {
    const answers: ((choice: string) => void)[] = [];
    const { host, flashed, event, ask, decided } = await unseen(() => new Promise((resolve) => answers.push(resolve)));
    await ask('1', { command: 'ls' });
    await ask('2', { command: 'pwd' });
    await event('escalation.resolved', { escalation_id: '1', decision: 'deny' });
    answers[0]('Allow');
    await new Promise((r) => setTimeout(r, 5));
    expect(decided()).toEqual([]);
    expect(flashed).toEqual(['calu: this step no longer waits for a decision.']);
    answers[1]('Allow');
    await new Promise((r) => setTimeout(r, 5));
    expect(decided()).toMatchObject([{ escalation_id: '2', decision: 'allow' }]);
    host.dispose();
  });
});
