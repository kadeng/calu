// The ref a diff comment carries (`refOf` in src/comment.ts), on the URIs the diff store builds.
// `vscode` exists only inside VSCode, so the two parts of it used here are replaced.
import { describe, expect, it, vi } from 'vitest';

vi.mock('vscode', () => ({ Uri: { from: (parts: object) => parts } }));
vi.mock('../../src/bridge', () => import('../../src/host/bridgeCore'));

import { refOf } from '../../src/comment';
import { DiffStore } from '../../src/diffView';
import type { EditDiff } from '../../src/protocol.generated';

/** The URI of the original side of a diff. */
function original(diff: Partial<EditDiff>) {
  return new DiffStore().uriFor({ tool_use_id: 'toolu_1', path: 'src/a.py', before: 'a', after: 'b', ...diff } as EditDiff, 'before');
}

describe('refOf', () => {
  it("names the command's call for a file a shell command changed, on one line and without the path", () => {
    expect(refOf(original({ origin: 'command' }))).toBe('edit:toolu_1');
    expect(refOf(original({ origin: 'command', path: 'src/odd\nname.py' }))).toBe('edit:toolu_1');
  });

  it("names the call of an edit tool's diff, and the ref of a git document", () => {
    expect(refOf(original({}))).toBe('edit:toolu_1');
    expect(refOf({ scheme: 'git', query: '{"path":"/w/a.py","ref":"HEAD"}' } as never)).toBe('HEAD');
    expect(refOf({ scheme: 'file', query: '' } as never)).toBeUndefined();
  });
});

describe('DiffStore.keyFor', () => {
  it("finds an edit tool's diff by the call, and a command's by the call and the path of the row", () => {
    const store = new DiffStore();
    const diff = (extra: Partial<EditDiff>) => ({ path: 'src/a.py', before: 'a', after: 'b', ...extra }) as EditDiff;
    store.record(diff({ tool_use_id: 'edit' }));
    store.record(diff({ tool_use_id: 'bash', origin: 'command' }));
    store.record(diff({ tool_use_id: 'bash', origin: 'command', path: 'src/b.py', after: 'c' }));
    expect(store.get(store.keyFor('edit', 'src/a.py') ?? '')?.tool_use_id).toBe('edit');
    expect(store.get(store.keyFor('bash', 'src/a.py') ?? '')?.after).toBe('b');
    expect(store.get(store.keyFor('bash', 'src/b.py') ?? '')?.after).toBe('c');
    expect(store.keyFor('bash', 'src/c.py')).toBeUndefined();
    expect(store.keyFor('bash', undefined)).toBeUndefined();
  });
});
