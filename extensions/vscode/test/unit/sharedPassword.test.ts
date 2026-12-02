// One password prompt for all bridges of a window (requirement 85, design section 3): the
// pure `SharedPassword`, and several `BridgeCore`s over scripted bridges that share it.
import { describe, expect, it } from 'vitest';
import { BridgeCore, errorText, type Launched, type Launcher } from '../../src/host/bridgeCore';
import { SharedPassword } from '../../src/shared/sharedPassword';

/** The right calu user password of the scripted bridges. */
const RIGHT = 'right';

/** A prompt whose answers the test gives by hand, recording every opening. */
class ManualPrompt {
  readonly opened: [string | undefined, number | undefined][] = [];
  private pending: ((answer: string | undefined) => void)[] = [];

  /**
   * The prompt function for `SharedPassword`.
   *
   * @param problem The problem shown.
   * @param left The tries left shown.
   * @returns A promise that `answer` resolves.
   */
  readonly show = (problem: string | undefined, left: number | undefined): Promise<string | undefined> => {
    this.opened.push([problem, left]);
    return new Promise((resolve) => this.pending.push(resolve));
  };

  /**
   * Answer the oldest open prompt.
   *
   * @param answer The entry, or `undefined` for a cancel.
   */
  answer(answer: string | undefined): void {
    const resolve = this.pending.shift();
    if (!resolve) throw new Error('no prompt is open');
    resolve(answer);
  }

  /** Number of prompts not answered yet. */
  get waiting(): number {
    return this.pending.length;
  }
}

/**
 * Let queued promise callbacks and microtasks run.
 *
 * @returns Resolves after a macrotask.
 */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/**
 * Wait until a condition holds, letting the scripted bridges answer in between.
 *
 * @param condition The condition.
 * @returns Resolves when it holds; rejects after 200 rounds.
 */
async function until(condition: () => boolean): Promise<void> {
  for (let i = 0; i < 200; i++) {
    if (condition()) return;
    await settle();
  }
  throw new Error('the condition did not hold');
}

/**
 * A bridge that needs the calu user password: `ide.sessions` fails with -32010 until
 * `ide.unlock` got `RIGHT`.
 */
class LockedBridge implements Launcher {
  readonly unlocks: string[] = [];
  private unlocked = false;

  launch(onData: (chunk: string) => void): Launched {
    return {
      write: (line) => {
        const message = JSON.parse(line) as { id: number; method: string; params: Record<string, unknown> };
        queueMicrotask(() => {
          const reply = (body: Record<string, unknown>): void => onData(`${JSON.stringify({ jsonrpc: '2.0', id: message.id, ...body })}\n`);
          if (message.method === 'ide.initialize') return reply({ result: { bridge_version: '1', workspace: '/w' } });
          if (message.method === 'ide.unlock') {
            const password = String(message.params.password);
            this.unlocks.push(password);
            if (password === RIGHT) {
              this.unlocked = true;
              return reply({ result: { unlocked: ['user'] } });
            }
            return reply({ error: { code: -32010, message: 'That is not the calu user password.' } });
          }
          if (message.method === 'ide.sessions') {
            if (this.unlocked) return reply({ result: { sessions: [] } });
            return reply({ error: { code: -32010, message: 'calu needs the calu user password' } });
          }
          return reply({ result: {} });
        });
      },
      end: async () => undefined,
      kill: () => undefined,
    };
  }
}

/**
 * Start `count` bridges that share one `SharedPassword`.
 *
 * @param count How many bridges.
 * @param shared The shared prompt and store.
 * @returns The scripted bridges and their clients, started.
 */
async function startBridges(count: number, shared: SharedPassword): Promise<{ launchers: LockedBridge[]; cores: BridgeCore[] }> {
  const launchers = Array.from({ length: count }, () => new LockedBridge());
  const cores = launchers.map(
    (launcher) => new BridgeCore({ line: () => undefined, append: () => undefined, warn: () => undefined }, 't', '0', launcher, shared.client()),
  );
  await Promise.all(cores.map((core) => core.ensureStarted()));
  return { launchers, cores };
}

describe('SharedPassword', () => {
  it('lets a second client that asks while the prompt is open wait for it and get the same answer', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const a = shared.client();
    const b = shared.client();
    const first = a.ask(undefined, undefined);
    const second = b.ask(undefined, undefined);
    expect(shared.promptOpen).toBe(true);
    prompt.answer('pw');
    expect(await first).toBe('pw');
    expect(await second).toBe('pw');
    expect(shared.promptsOpened).toBe(1);
    expect(shared.promptOpen).toBe(false);
  });

  it('gives a cancel to every client that waited for the prompt', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const answers = [shared.client(), shared.client(), shared.client()].map((c) => c.ask(undefined, undefined));
    prompt.answer(undefined);
    expect(await Promise.all(answers)).toEqual([undefined, undefined, undefined]);
    expect(shared.promptsOpened).toBe(1);
    expect(await shared.client().stored()).toBeUndefined();
  });

  it('hands a client the password entered after its last one without a prompt, but never the same one twice', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const a = shared.client();
    const b = shared.client();
    const first = a.ask(undefined, undefined);
    prompt.answer('pw');
    await first;
    // b did not wait for the prompt, but has not seen its answer: it gets it without a prompt.
    expect(await b.ask(undefined, undefined)).toBe('pw');
    expect(shared.promptsOpened).toBe(1);
    // a asks again (its password was refused): a new prompt opens, with a's problem.
    const again = a.ask('wrong', 2);
    expect(prompt.opened).toEqual([
      [undefined, undefined],
      ['wrong', 2],
    ]);
    prompt.answer('pw2');
    expect(await again).toBe('pw2');
  });

  it('gives a client that starts later the held password from stored()', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const first = shared.client().ask(undefined, undefined);
    prompt.answer('pw');
    await first;
    const later = shared.client();
    expect(await later.stored()).toBe('pw');
    // stored() counts as seen: a refused stored password leads to a prompt, not to itself.
    const asked = later.ask('wrong', 2);
    expect(shared.promptOpen).toBe(true);
    prompt.answer('pw2');
    expect(await asked).toBe('pw2');
  });

  it('forget() after a refused stored password keeps a password entered after the read', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const writer = shared.client();
    await writer.store('old');
    const reader = shared.client();
    expect(await reader.stored()).toBe('old');
    const entered = writer.ask('wrong', 2);
    prompt.answer('new');
    await entered;
    await reader.forget();
    expect(await shared.client().stored()).toBe('new');
    // Without a newer entry, the refused password is dropped.
    const second = shared.client();
    expect(await second.stored()).toBe('new');
    await second.forget();
    expect(await shared.client().stored()).toBeUndefined();
  });

  it('calls onAccepted once per accepted password and says which clients have not got it yet', async () => {
    const prompt = new ManualPrompt();
    let accepted = 0;
    const shared = new SharedPassword(prompt.show, () => (accepted += 1));
    const a = shared.client();
    const b = shared.client();
    const entered = a.ask(undefined, undefined);
    prompt.answer('pw');
    await entered;
    expect(accepted).toBe(0);
    expect(a.fresh()).toBe(false);
    expect(b.fresh()).toBe(true);
    await a.store('pw');
    await a.store('pw');
    expect(accepted).toBe(1);
    expect(await b.ask(undefined, undefined)).toBe('pw');
    expect(b.fresh()).toBe(false);
  });

  it('offers to remember every accepted password', async () => {
    expect(await new SharedPassword(async () => undefined).client().offerRemember()).toBe(true);
  });
});

describe('BridgeCores sharing one SharedPassword', () => {
  it.each([2, 3])('%i bridges that need the password at once cause exactly one prompt and all unlock', async (count) => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const { launchers, cores } = await startBridges(count, shared);
    const requests = cores.map((core) => core.request('ide.sessions', {}));
    await until(() => prompt.waiting === 1 && cores.every((core) => core.locked));
    prompt.answer(RIGHT);
    await Promise.all(requests);
    expect(prompt.opened).toHaveLength(1);
    for (const launcher of launchers) expect(launcher.unlocks).toEqual([RIGHT]);
  });

  it('a cancelled prompt fails the request of every bridge that waited for it', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const { cores } = await startBridges(3, shared);
    const requests = cores.map((core) => core.request('ide.sessions', {}).catch((error: unknown) => errorText(error)));
    await until(() => prompt.waiting === 1 && cores.every((core) => core.locked));
    prompt.answer(undefined);
    const results = await Promise.all(requests);
    expect(prompt.opened).toHaveLength(1);
    for (const result of results) expect(result).toMatch(/^Not done: no password was given/);
  });

  it('after a wrong password the bridges share one second prompt, and the right one unlocks all', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const { launchers, cores } = await startBridges(3, shared);
    const requests = cores.map((core) => core.request('ide.sessions', {}));
    await until(() => prompt.waiting === 1 && cores.every((core) => core.locked));
    prompt.answer('wrong');
    await until(() => prompt.waiting === 1 && launchers.every((l) => l.unlocks.length === 1));
    expect(prompt.opened[1]).toEqual(['That is not the calu user password.', 2]);
    prompt.answer(RIGHT);
    await Promise.all(requests);
    expect(prompt.opened).toHaveLength(2);
    for (const launcher of launchers) expect(launcher.unlocks).toEqual(['wrong', RIGHT]);
  });

  it('a bridge that starts later unlocks with the held password without a prompt', async () => {
    const prompt = new ManualPrompt();
    const shared = new SharedPassword(prompt.show);
    const { cores } = await startBridges(1, shared);
    const request = cores[0].request('ide.sessions', {});
    await until(() => prompt.waiting === 1);
    prompt.answer(RIGHT);
    await request;
    const later = await startBridges(1, shared);
    expect(later.launchers[0].unlocks).toEqual([RIGHT]);
    await later.cores[0].request('ide.sessions', {});
    expect(prompt.opened).toHaveLength(1);
  });
});
