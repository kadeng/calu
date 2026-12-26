// Tests the commands that install and update calu, and the report about claude.
import { spawnSync } from 'node:child_process';
import { describe, expect, it } from 'vitest';
import {
  CLAUDE_DOCS_URL,
  DEFAULT_INSTALL_SOURCE,
  claudeCheck,
  installCommand,
  installSource,
  terminalScript,
  updateCommand,
} from '../../src/shared/bootstrap';
import { shellQuote } from '../../src/shared/serverCommand';

const RAW = 'https://raw.githubusercontent.com';

describe('calu', () => {
  it.each([
    ['the default', DEFAULT_INSTALL_SOURCE, `${RAW}/kadeng/calu/main/install.sh`, ''],
    ['a fork', 'https://github.com/you/calu.git', `${RAW}/you/calu/main/install.sh`, ' --source https://github.com/you/calu'],
    ['a branch', 'git+https://github.com/kadeng/calu@fix/one', `${RAW}/kadeng/calu/fix/one/install.sh`, ' --source https://github.com/kadeng/calu --ref fix/one'],
    ['another host', 'https://git.example.org/calu', `${RAW}/kadeng/calu/main/install.sh`, ' --source https://git.example.org/calu'],
  ])('is installed as root by the script of its repository: %s', (_what, source, script, options) => {
    expect(installCommand(installSource(source))).toBe(`curl -fsSL ${script} | sudo bash -s -- --with-sandbox${options}`);
  });

  it('is updated with the rights of its installation', () => {
    expect(updateCommand('/usr/local/lib/calu/calu/bin/calu')).toBe('sudo calu upgrade');
    expect(updateCommand('/home/me/.local/share/uv/tools/calu/bin/calu')).toBe('calu upgrade');
    expect(updateCommand('/usr/local/lib/calu-other/bin/calu')).toBe('calu upgrade');
    expect(updateCommand(undefined)).toBe('calu upgrade');
  });

  it('shows its command, runs it, waits for Enter and keeps the exit code', () => {
    const command = `echo "it's" done | (cat; exit 3)`;
    const run = spawnSync('bash', ['-c', terminalScript(command)], { input: '\n', encoding: 'utf8' });
    expect(run.stdout).toBe(`$ ${command}\n\nit's done\n`);
    expect(run.status).toBe(3);
  });

  it('takes only the address of a repository, so that no setting adds to a command run as root', () => {
    expect(installSource(undefined)).toBe(DEFAULT_INSTALL_SOURCE);
    expect(installSource('  ')).toBe(DEFAULT_INSTALL_SOURCE);
    for (const wrong of ['--index-url=http://x', '/home/me/calu', 'http://example.org/calu', 'https://x.org/a b', 'https://x.org/a@$(id)', 'calu']) {
      expect(() => installSource(wrong), wrong).toThrow(/https:\/\/ address/);
    }
    const quoted = 'https://x.org/a;id;$(id)';
    expect(installCommand(installSource(quoted))).toContain(`--source ${shellQuote(quoted)}`);
    expect(shellQuote(quoted)).toBe(`'${quoted}'`);
  });
});

describe('claude', () => {
  it('is reported with its version, or with the address of its instructions', () => {
    expect(claudeCheck('/usr/bin/claude', '2.1.80 (Claude Code)\n')).toEqual({ found: true, path: '/usr/bin/claude', version: '2.1.80 (Claude Code)' });
    expect(claudeCheck('/usr/bin/claude', '')).toMatchObject({ found: true, version: 'unknown version' });
    const missing = claudeCheck(undefined, '');
    expect(missing.found).toBe(false);
    if (!missing.found) expect(missing.message).toContain(CLAUDE_DOCS_URL);
  });
});
