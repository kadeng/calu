// The browser pane of `calu web`: its login subprotocols, the diff of an edit, Escape in a dialog
// (in a headless browser, skipped without one), and that the committed bundle matches the
// sources (PLAN.md D261).
import { existsSync, readFileSync } from 'node:fs';
import * as esbuild from 'esbuild';
import { describe, expect, it } from 'vitest';
import { reportAttached, savedState } from '../../pane/androidApp';
import type { IdeAttachResult } from '../../src/bridgeProtocol';
import { base64url, keptFragment, loginKey, loginProtocols, readPaneConfig } from '../../pane/config';
import { diffLineKind } from '../../pane/dialogs';
import { unifiedDiff } from '../../pane/diff';
import { PANE_OPTIONS, PANE_OUT } from '../../scripts/pane-options.mjs';
import { BROWSER, PAGE_TIMEOUT, inPage } from './webviewPage';

/** A storage in memory. */
function memory(): Storage {
  const items = new Map<string, string>();
  return {
    get length() {
      return items.size;
    },
    clear: () => items.clear(),
    getItem: (k: string) => items.get(k) ?? null,
    key: (i: number) => [...items.keys()][i] ?? null,
    removeItem: (k: string) => void items.delete(k),
    setItem: (k: string, v: string) => void items.set(k, v),
  };
}

describe('the pane login', () => {
  it('reads dir and session from the fragment and drops anything else from the address', () => {
    const config = readPaneConfig('#token=abc&dir=%2Fhome%2Fme%2Fp');
    expect(config).toEqual({ dir: '/home/me/p', session: '' });
    expect(keptFragment(config)).toBe('#dir=%2Fhome%2Fme%2Fp');
    expect(keptFragment({ dir: '', session: '' })).toBe('');
  });

  it('reads the address as the Android app writes it (form encoding)', () => {
    expect(readPaneConfig('#dir=%2Fhome%2Fme%2Fa+b%2B%26%C3%A4&session=4f1c').dir).toBe('/home/me/a b+&ä');
  });

  it('keeps the session a sessions-list link names', () => {
    const config = readPaneConfig('#dir=%2Fw&session=4f1c-77');
    expect(config.session).toBe('4f1c-77');
    expect(keptFragment(config)).toBe('#dir=%2Fw&session=4f1c-77');
  });

  it('offers the key of a calu web login and a typed password as WebSocket subprotocols', () => {
    const local = memory();
    expect(loginKey(local)).toBe('');
    local.setItem('calu-key', 'k1');
    expect(loginKey(local)).toBe('k1');
    expect(loginProtocols('k1')).toEqual(['calu', 'calu.key.k1']);
    expect(loginProtocols('k1', 'pässwort/+')).toEqual(['calu', 'calu.key.k1', `calu.password.${base64url('pässwort/+')}`]);
    expect(loginProtocols('', '')).toEqual(['calu', 'calu.password.']);
  });

  it('encodes the password in base64url without padding (subprotocol characters only)', () => {
    expect(base64url('p&ss')).toBe('cCZzcw');
    expect(base64url('ä?>')).toBe(Buffer.from('ä?>', 'utf-8').toString('base64url'));
    expect(base64url('ä?>')).toMatch(/^[A-Za-z0-9_-]*$/);
  });

  it('works without storage (a frame whose storage the browser blocks)', () => {
    const blocked = { getItem: () => { throw new Error('blocked'); } } as unknown as Storage;
    expect(loginKey(blocked)).toBe('');
    expect(loginKey(undefined)).toBe('');
  });
});

describe('unifiedDiff', () => {
  it('shows the changed lines with three lines of context', () => {
    expect(unifiedDiff('a\nb\nc', 'a\nB\nc', 'x.py')).toBe('--- a/x.py\n+++ b/x.py\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c');
    expect(unifiedDiff('same', 'same', 'x.py')).toBe('');
  });

  it('splits distant changes into hunks with the right line numbers', () => {
    const before = Array.from({ length: 20 }, (_, i) => `l${i + 1}`).join('\n');
    const after = before.replace('l2\n', 'L2\n').replace('l18\n', 'L18\n');
    const diff = unifiedDiff(before, after, 'f');
    expect(diff).toContain('@@ -1,5 +1,5 @@');
    expect(diff).toContain('@@ -15,6 +15,6 @@');
    expect(diff).toContain('-l18\n+L18');
  });
});

describe.skipIf(!BROWSER)('a dialog of the pane', () => {
  it('closes on Escape after a click on its text took the focus from the button', { timeout: PAGE_TIMEOUT }, async () => {
    const seen = await inPage(
      `const { showText } = await import('./pane/dialogs');
      let closed = false;
      void showText('a log', { text: 'one' }).then(() => { closed = true; });
      await frame();
      const out = [document.activeElement.textContent];
      // What a click on the text does: the focus leaves the button and goes to the nearest
      // element around the text that can have it.
      document.activeElement.blur();
      for (let e = document.querySelector('.pane-code'); e && document.activeElement === document.body; e = e.parentElement) e.focus();
      document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      await frame();
      return [...out, closed, document.querySelectorAll('.pane-dialog').length];`,
    );
    expect(seen).toEqual(['Close', true, 0]);
  });
});

describe('the pane in the Android app', () => {
  /** An app that notes what the pane tells it. */
  const app = (kept: string) => {
    const told: string[][] = [];
    return { told, attached: (...said: string[]) => void told.push(said), keep: () => undefined, kept: () => kept };
  };

  it('tells the app the session it attached and where that works', () => {
    const phone = app('');
    reportAttached({ session_id: 's2', snapshot: { workspace: '/srv/api' } } as unknown as IdeAttachResult, phone);
    expect(phone.told).toEqual([['s2', '/srv/api']]);
    // A browser has no app.
    expect(() => reportAttached({ session_id: 's2' } as unknown as IdeAttachResult)).not.toThrow();
  });

  it('takes the text the app kept only where the tab has none of its own', () => {
    expect(savedState(null, app('{"ui":1}'))).toEqual({ ui: 1 });
    expect(savedState('{"ui":2}', app('{"ui":1}'))).toEqual({ ui: 2 });
    expect(savedState(null, app(''))).toBeNull();
    expect(savedState(null, app('{broken'))).toBeNull();
    expect(savedState(null, undefined)).toBeNull();
  });
});

describe('the committed pane bundle', () => {
  // Skipped where the extension is used without the Python package beside it (the Docker test
  // image copies the extension alone).
  it.skipIf(!existsSync(PANE_OUT))('is what the sources build to (run `npm run build:pane` after a change)', async () => {
    const built = await esbuild.build({ ...PANE_OPTIONS, write: false, outfile: 'pane.js' });
    const fresh = built.outputFiles[0].text;
    expect(fresh === readFileSync(`${PANE_OUT}/pane.js`, 'utf8'), 'src/calu/web/static/pane/pane.js is out of date').toBe(true);
    for (const [source, name] of [['media/chat.css', 'chat.css'], ['pane/theme.css', 'theme.css'], ['pane/pane.css', 'pane.css']]) {
      expect(readFileSync(source, 'utf8') === readFileSync(`${PANE_OUT}/${name}`, 'utf8'), `${name} is out of date`).toBe(true);
    }
  }, 30_000);
});

describe('diffLineKind', () => {
  /** The kind of each line of a diff, as `showText` colours it. */
  const kinds = (diff: string): string[] => diff.split('\n').map(diffLineKind);

  it('colours a removed "-- " line and an added "++ " line as removed and added, not as file headers', () => {
    const diff = unifiedDiff('-- old comment\nselect 1;', '++ new\nselect 1;', 'q.sql');
    expect(diff.split('\n').slice(3, 5)).toEqual(['--- old comment', '+++ new']);
    expect(kinds(diff)).toEqual(['file', 'file', 'hunk', 'removed', 'added', '']);
  });

  it('tells the header, the hunks and the changes apart in an ordinary diff', () => {
    expect(kinds(unifiedDiff('a\nb', 'a\nB', 'x.py'))).toEqual(['file', 'file', 'hunk', '', 'removed', 'added']);
    expect(kinds('(no change)')).toEqual(['']);
  });
});
