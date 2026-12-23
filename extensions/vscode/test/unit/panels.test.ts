// The parts of the chat panes (src/paneGroup.ts) and of the settings dialog
// (src/settingsPanel.ts) that run without VSCode: `vscode`, the bridge and the views are
// replaced by small stand-ins, so only the logic of the two files is tested.
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('vscode', () => ({
  Uri: { joinPath: () => ({}) },
  ViewColumn: { Active: -1 },
  ConfigurationTarget: { Global: 1 },
  window: {
    createWebviewPanel: () => fakes.panel,
  },
  workspace: {
    getConfiguration: () => ({ get: () => undefined }),
    onDidChangeConfiguration: () => ({ dispose: () => undefined }),
  },
}));
vi.mock('../../src/bridge', async () => ({
  ...(await vi.importActual<object>('../../src/host/bridgeCore')),
  Bridge: class {
    ensureStarted = () => Promise.resolve({});
  },
}));
vi.mock('../../src/chatView', () => ({
  renderHtml: () => '',
  ChatViewProvider: class {
    setSettings(): void {}
  },
}));
vi.mock('../../src/sessions', () => ({ vscodeSessionsUi: () => ({}) }));
vi.mock('../../src/host/chatHost', () => ({
  // Like the real one: a remembered session is stored again at once, null is a detach.
  ChatHost: class {
    constructor(_b: unknown, _c: unknown, _u: unknown, _s: unknown, remember: (id: string | null) => void, remembered?: string) {
      fakes.hosts.push({ remember, remembered });
      if (remembered) remember(remembered);
    }
    start(): void {}
  },
}));

/** What the stand-ins record. */
const fakes = vi.hoisted(() => ({
  hosts: [] as { remember: (id: string | null) => void; remembered?: string }[],
  panel: {} as object,
}));

import { BridgeError } from '../../src/bridgeProtocol';
import { Pane, type PaneGroupDeps } from '../../src/paneGroup';
import { RpcRequestError } from '../../src/rpc';
import { SettingsPanel, type SettingsPanelHost } from '../../src/settingsPanel';
import type { SharedPassword } from '../../src/shared/sharedPassword';

const LEGACY = 'calu.lastAttachedSession';

/** Open a pane as a window does at its start, and return the host's recorded arguments. */
function open(state: Map<string, unknown>, uri: string, first: boolean): (typeof fakes.hosts)[number] {
  const deps = {
    workspaceState: {
      get: (key: string) => state.get(key),
      update: (key: string, value: unknown) => {
        if (value === undefined) state.delete(key);
        else state.set(key, value);
        return Promise.resolve();
      },
    },
    chatSettings: () => ({}),
    ui: () => ({}),
    onStateChange: () => undefined,
  } as unknown as PaneGroupDeps;
  const folder = uri ? { name: 'w', index: 0, uri: { toString: () => uri } } : undefined;
  const shared = { client: () => ({}) } as unknown as SharedPassword;
  new Pane(folder as never, { uri, name: 'w' } as never, {} as never, deps, shared, first);
  return fakes.hosts.at(-1)!;
}

describe('the remembered session of a pane', () => {
  beforeEach(() => fakes.hosts.splice(0));

  it('takes the session of before requirement 85 over once, and not again after a detach', () => {
    const state = new Map<string, unknown>([[LEGACY, 'L']]);
    const host = open(state, 'file:///w', true);
    expect(host.remembered).toBe('L');
    expect(state).toEqual(new Map([[`${LEGACY}:file:///w`, 'L']]));
    host.remember(null);
    expect(open(state, 'file:///w', true).remembered).toBeUndefined();
  });

  it('drops the old session also when the folder has a session of its own', () => {
    const state = new Map<string, unknown>([[LEGACY, 'L'], [`${LEGACY}:file:///w`, 'S']]);
    const host = open(state, 'file:///w', true);
    expect(host.remembered).toBe('S');
    host.remember(null);
    expect(open(state, 'file:///w', true).remembered).toBeUndefined();
  });

  it('keeps the key for the pane without a folder and leaves it to the first pane', () => {
    const state = new Map<string, unknown>([[LEGACY, 'L']]);
    expect(open(state, 'file:///second', false).remembered).toBeUndefined();
    expect(open(state, '', true).remembered).toBe('L');
    expect(open(state, '', true).remembered).toBe('L');
  });
});

/**
 * Load the settings dialog with a bridge that refuses some methods.
 *
 * @param codes The error code per refused method; the other methods succeed.
 * @returns Each request's method and whether it could prompt, and the `data` message.
 */
async function load(codes: Record<string, number>): Promise<{ asked: [string, boolean][]; data: { problems: string[] } }> {
  const asked: [string, boolean][] = [];
  const posted: { type: string; problems: string[] }[] = [];
  let receive: (message: unknown) => unknown = () => undefined;
  const nothing = () => ({ dispose: () => undefined });
  fakes.panel = {
    webview: {
      postMessage: (m: { type: string; problems: string[] }) => posted.push(m),
      onDidReceiveMessage: (f: typeof receive) => {
        receive = f;
        return nothing();
      },
    },
    onDidDispose: nothing,
    onDidChangeViewState: nothing,
    reveal: () => undefined,
  };
  const bridge = {
    ensureStarted: () => Promise.resolve({}),
    request: (method: string, _params: unknown, interactive = true) => {
      asked.push([method, interactive]);
      const code = codes[method];
      return code === undefined ? Promise.resolve({}) : Promise.reject(new RpcRequestError(method, { code, message: 'refused' }));
    },
  };
  const host = { statusLoaded: () => undefined, serverHelp: () => ({}), rootInstallCommand: () => '' } as unknown as SettingsPanelHost;
  new SettingsPanel({} as never, () => bridge as never, host).show();
  receive({ type: 'load', project: null });
  await vi.waitFor(() => expect(posted.some((m) => m.type === 'data')).toBe(true));
  return { asked, data: posted.find((m) => m.type === 'data')! };
}

describe('loading the settings dialog', () => {
  it('asks for the password once: after a cancelled prompt the other requests do not prompt', async () => {
    const need = BridgeError.NEEDS_PASSWORD;
    const { asked, data } = await load({ 'ide.settings.get': need, 'ide.models.presets': need, 'ide.rules.list': need });
    expect(asked).toEqual([
      ['ide.settings.get', true],
      ['ide.models.presets', false],
      ['ide.status', false],
      ['ide.rules.list', false],
    ]);
    expect(data.problems).toHaveLength(3);
  });

  it('may still prompt after a request that failed for another reason', async () => {
    const { asked } = await load({ 'ide.settings.get': -32000, 'ide.models.presets': BridgeError.NEEDS_PASSWORD });
    expect(asked.map(([, interactive]) => interactive)).toEqual([true, true, false, false]);
  });
});
