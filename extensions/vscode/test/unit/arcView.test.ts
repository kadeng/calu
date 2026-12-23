// The ARC view's provider (src/arc/arcView.ts) with a fake webview and a bridge whose snapshots
// the test answers by hand. `vscode` exists only inside VSCode, so it is replaced here.
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('vscode', () => ({ Uri: { joinPath: () => ({}) } }));
vi.mock('../../src/chatView', () => ({ renderHtml: () => '' }));
vi.mock('../../src/bridge', () => import('../../src/host/bridgeCore'));

import { ArcViewProvider, POLL_MS } from '../../src/arc/arcView';
import type { ArcToView } from '../../src/shared/arc';

/** A snapshot request that waits for the test's answer. */
interface Asked {
  channel: string | undefined;
  interactive: boolean;
  answer: (channel?: string) => Promise<void>;
}

/** Let the provider handle what was just resolved. */
const settle = async (): Promise<void> => {
  for (let i = 0; i < 10; i++) await Promise.resolve();
};

/**
 * Resolve a visible view on a new provider.
 *
 * @param joined The channel `ide.arc.line` returns for every line.
 * @returns The snapshot requests, the messages to the view, and `say`, which posts a message of
 *   the view's script.
 */
function shown(joined: string | null = null) {
  const asked: Asked[] = [];
  const posted: ArcToView[] = [];
  let receive: (raw: unknown) => void = () => undefined;
  const bridge = {
    ensureStarted: async () => undefined,
    request: (method: string, params: { channel?: string }, interactive = true) => {
      if (method === 'ide.arc.line') return Promise.resolve({ ok: true, answer: 'done', channel: joined });
      return new Promise((resolve) => {
        asked.push({
          channel: params.channel,
          interactive,
          answer: async (channel = params.channel) => {
            resolve({ channel, channels: [], messages: [], members: [] });
            await settle();
          },
        });
      });
    },
  };
  const view = {
    visible: true,
    webview: {
      onDidReceiveMessage: (listener: (raw: unknown) => void) => void (receive = listener),
      postMessage: (message: ArcToView) => void posted.push(message),
    },
    onDidChangeVisibility: () => undefined,
    onDidDispose: () => undefined,
  };
  const provider = new ArcViewProvider({} as never, () => bridge as never);
  provider.resolveWebviewView(view as never);
  const say = async (raw: unknown): Promise<void> => {
    receive(raw);
    await settle();
  };
  const channels = (): (string | null)[] => posted.flatMap((m) => (m.type === 'snapshot' ? [m.snapshot.channel] : []));
  return { asked, channels, provider, say };
}

describe('ArcViewProvider', () => {
  afterEach(() => void vi.useRealTimers());

  it('shows the channel that was clicked while a snapshot of another was on its way', async () => {
    const { asked, channels, provider, say } = shown();
    await settle();
    await asked[0].answer('#a');
    await say({ type: 'channel', channel: '#a' });
    await say({ type: 'channel', channel: '#b' });
    expect(asked.map((a) => a.channel)).toEqual([undefined, '#a']);
    await asked[1].answer();
    // The answer for #a is not shown; #b is asked for at once.
    expect(asked[2]).toMatchObject({ channel: '#b', interactive: false });
    await asked[2].answer();
    expect(channels()).toEqual(['#a', '#b']);
    expect(asked).toHaveLength(3);
    provider.dispose();
  });

  it('follows a /join that was answered during a poll, with a read that may ask for the password', async () => {
    const { asked, channels, provider, say } = shown('#b');
    await settle();
    await say({ type: 'line', channel: '', line: '/join #b' });
    // A later request without the right to ask does not take it away.
    await say({ type: 'ready' });
    expect(asked).toHaveLength(1);
    await asked[0].answer('#a');
    expect(asked[1]).toMatchObject({ channel: '#b', interactive: true });
    await asked[1].answer();
    expect(channels()).toEqual(['#b']);
    expect(asked).toHaveLength(2);
    provider.dispose();
  });

  it('leaves out the polls that come while a slow snapshot is on its way', async () => {
    vi.useFakeTimers();
    const { asked, provider } = shown();
    await settle();
    await vi.advanceTimersByTimeAsync(3 * POLL_MS);
    await asked[0].answer('#a');
    expect(asked).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(asked.map((a) => a.channel)).toEqual([undefined, '#a']);
    provider.dispose();
  });
});
