// The browser pane after its connection broke: when it starts the bridge again by itself, and
// when it asks a person for the password of `calu web` (PLAN.md D398).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Reconnector, RETRY_MS } from '../../pane/reconnect';
import { askLogin, SocketLauncher, type LoginAnswer } from '../../pane/webHost';
import type { IdeInitializeResult } from '../../src/bridgeProtocol';
import type { BridgeStatusEvent } from '../../src/host/bridgeCore';
import { Emitter } from '../../src/host/emitter';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('the restart of the pane\'s bridge', () => {
  beforeEach(() => void vi.useFakeTimers());

  /** A bridge whose status the test sets; it counts the starts, which all fail. */
  function fakeBridge() {
    const status = new Emitter<BridgeStatusEvent>();
    const bridge = {
      starts: 0,
      onStatus: status.event,
      ensureStarted: (): Promise<IdeInitializeResult> => {
        bridge.starts += 1;
        return Promise.reject(new Error('no way there'));
      },
      say: (value: BridgeStatusEvent['status']) => status.fire({ status: value }),
    };
    return bridge;
  }

  it('starts a lost bridge again after waits that grow, and begins anew once it ran', () => {
    const bridge = fakeBridge();
    new Reconnector(bridge, () => true);
    bridge.say('exited');
    for (const [index, wait] of [...RETRY_MS, RETRY_MS[RETRY_MS.length - 1]].entries()) {
      vi.advanceTimersByTime(wait - 1);
      expect(bridge.starts, `attempt ${index + 1} came early`).toBe(index);
      vi.advanceTimersByTime(1);
      expect(bridge.starts, `attempt ${index + 1} did not come`).toBe(index + 1);
      bridge.say('starting');
      bridge.say('error');
    }
    const before = bridge.starts;
    bridge.say('running');
    bridge.say('exited');
    vi.advanceTimersByTime(RETRY_MS[0]);
    expect(bridge.starts).toBe(before + 1);
  });

  it('does not wait when the page is visible again, and does nothing then while the bridge runs', () => {
    const bridge = fakeBridge();
    const reconnector = new Reconnector(bridge, () => true);
    bridge.say('running');
    reconnector.now();
    expect(bridge.starts).toBe(0);
    bridge.say('exited');
    reconnector.now();
    expect(bridge.starts).toBe(1);
    // The attempt was made; its timer does not make a second one.
    vi.advanceTimersByTime(60_000);
    expect(bridge.starts).toBe(1);
  });

  it('leaves the bridge alone after a stop, after the end of the page and when a person has to act', () => {
    const bridge = fakeBridge();
    let allowed = true;
    const reconnector = new Reconnector(bridge, () => allowed);
    bridge.say('exited');
    bridge.say('stopped');
    vi.advanceTimersByTime(60_000);
    allowed = false;
    bridge.say('error');
    vi.advanceTimersByTime(60_000);
    allowed = true;
    bridge.say('exited');
    reconnector.dispose();
    bridge.say('exited');
    vi.advanceTimersByTime(60_000);
    expect(bridge.starts).toBe(0);
  });
});

describe('the question for the password of calu web', () => {
  /**
   * Launch against a `calu web` that refuses the first WebSockets without a reason, as a browser
   * reports a refused login and an unreachable server alike.
   *
   * @param refusals How many WebSockets fail before one opens.
   * @param answers What `calu web` says about the login, one answer per question; the last repeats.
   * @param typed What the person types; undefined cancels the question.
   */
  async function launch(refusals: number, answers: LoginAnswer[], typed?: string) {
    let sockets = 0;
    let questions = 0;
    vi.stubGlobal('WebSocket', class {
      onopen: () => void = () => {};
      onclose: (event: { reason: string; code: number }) => void = () => {};
      constructor() {
        sockets += 1;
        const refused = sockets <= refusals;
        queueMicrotask(() => (refused ? this.onclose({ reason: '', code: 1006 }) : this.onopen()));
      }
    });
    const launcher = new SocketLauncher(
      'ws://calu.localhost/pane/rpc',
      () => '',
      async () => {
        questions += 1;
        return typed;
      },
      async () => (answers.length > 1 ? (answers.shift() as LoginAnswer) : answers[0]),
    );
    const outcome = await launcher.launch(() => {}, () => {}).then(
      () => 'open',
      (error: Error) => error.message,
    );
    return { outcome, sockets, questions, cancelled: launcher.cancelled };
  }

  it('is not asked while calu web cannot be reached', async () => {
    const { outcome, questions, cancelled } = await launch(9, ['away'], 'secret');
    expect(outcome).toMatch(/does not answer/);
    expect({ questions, cancelled }).toEqual({ questions: 0, cancelled: false });
  });

  it('is not asked when the way came back between the two requests', async () => {
    expect(await launch(1, ['accepted'], 'secret')).toEqual({ outcome: 'open', sockets: 2, questions: 0, cancelled: false });
  });

  it('is asked when calu web refuses the login, and when it accepts the cookie but not the key', async () => {
    expect(await launch(1, ['refused'], 'secret')).toMatchObject({ outcome: 'open', sockets: 2, questions: 1 });
    expect(await launch(2, ['accepted'], 'secret')).toMatchObject({ outcome: 'open', sockets: 3, questions: 1 });
  });

  it('leaves the next step to the person who cancelled it', async () => {
    expect(await launch(9, ['refused'])).toMatchObject({ outcome: expect.stringMatching(/did not accept/), cancelled: true });
  });

  it('reads the answers of calu web and of the proxy in the Android app', async () => {
    const said = async (status: number) => {
      vi.stubGlobal('fetch', async () => ({ status }));
      return askLogin();
    };
    // 502 is the app's proxy without a connection, 503 calu web without its database.
    expect([await said(200), await said(401), await said(502), await said(503)]).toEqual(['accepted', 'refused', 'away', 'away']);
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('Failed to fetch')));
    expect(await askLogin()).toBe('away');
  });
});
