// The generator of src/protocol.generated.ts (scripts/gen-protocol.mjs), run on a small schema.
// It runs in a temporary copy of the extension's folders, so the committed file stays as it is.
import { execFileSync } from 'node:child_process';
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { expect, it } from 'vitest';

it('keeps a field named "title" and makes no type for the title of a property', { timeout: 30_000 }, () => {
  const root = join(__dirname, '..', '..');
  const dir = mkdtempSync(join(tmpdir(), 'calu-gen-protocol-'));
  try {
    for (const folder of ['scripts', 'src']) mkdirSync(join(dir, folder));
    cpSync(join(root, 'scripts', 'gen-protocol.mjs'), join(dir, 'scripts', 'gen-protocol.mjs'));
    symlinkSync(join(root, 'node_modules'), join(dir, 'node_modules'));
    const text = { type: 'string', title: 'Some Text' };
    const inner = { type: 'object', title: 'Inner', properties: { title: text, properties: text } };
    const page = { type: 'object', title: 'Page', properties: { title: text, body: text, inner }, required: ['title'] };
    const schema = join(dir, 'schema.json');
    writeFileSync(schema, JSON.stringify({ version: '1', requests: {}, results: {}, events: {}, $defs: { Page: page } }));
    execFileSync(process.execPath, [join(dir, 'scripts', 'gen-protocol.mjs')], { env: { ...process.env, CALU_SCHEMA_FILE: schema } });
    const made = readFileSync(join(dir, 'src', 'protocol.generated.ts'), 'utf8');
    const body = /export interface Page \{\n([\s\S]*?)\n\}/.exec(made)?.[1].split('\n').map((line) => line.trim());
    expect(body).toEqual(['title: string;', 'body?: string;', 'inner?: {', 'title?: string;', 'properties?: string;', '};']);
    expect(made).not.toContain('SomeText');
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
