// The packaged extension holds every bundle the build writes (reads esbuild.mjs and
// .vscodeignore; writes nothing).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const root = join(__dirname, '..', '..');

describe('.vscodeignore', () => {
  it('lets every bundle that esbuild.mjs writes into dist/ into the package', () => {
    const build = readFileSync(join(root, 'esbuild.mjs'), 'utf8');
    const bundles = [...build.matchAll(/outfile: '(dist\/[^']+)'/g)].map((match) => match[1]);
    expect(bundles).toContain('dist/arc.js');
    const kept = readFileSync(join(root, '.vscodeignore'), 'utf8')
      .split('\n')
      .filter((line) => line.startsWith('!'))
      .map((line) => line.slice(1).trim());
    expect(bundles.filter((bundle) => !kept.includes(bundle))).toEqual([]);
  });
});
