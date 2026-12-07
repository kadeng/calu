// The event emitter of the shared host code: order, failing listeners, and that ending one
// subscription leaves the others, also those of the same function.
import { describe, expect, it } from 'vitest';
import { Emitter } from '../../src/host/emitter';

describe('Emitter', () => {
  it('calls the listeners in subscription order and goes on after one that throws', () => {
    const emitter = new Emitter<number>();
    const seen: string[] = [];
    emitter.event((n) => seen.push(`a${n}`));
    emitter.event(() => {
      throw new Error('mine');
    });
    emitter.event((n) => seen.push(`b${n}`));
    emitter.fire(1);
    expect(seen).toEqual(['a1', 'b1']);
  });

  it('ends only the disposed subscription when one function is subscribed twice', () => {
    const emitter = new Emitter<number>();
    const seen: number[] = [];
    const listener = (n: number) => seen.push(n);
    const first = emitter.event(listener);
    emitter.event(listener);
    first.dispose();
    emitter.fire(7);
    expect(seen).toEqual([7]);
    first.dispose();
    emitter.fire(8);
    expect(seen).toEqual([7, 8]);
  });

  it('removes every listener with dispose()', () => {
    const emitter = new Emitter<number>();
    const seen: number[] = [];
    emitter.event((n) => seen.push(n));
    emitter.dispose();
    emitter.fire(1);
    expect(seen).toEqual([]);
  });
});
