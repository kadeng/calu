export class Box {
  private n = 0;
  get count(): number { return this.n; }
  set count(v: number) { this.n = v; }
}
export class Other {
  private n = 0;
  get count(): number { return this.n; }
  set count(v: number) { this.n = v; }
}

export function plain(b: Box): void { b.count++; }
export function nonNull(b: Box): void { b.count!++; }
export function cast(b: Box): void { --(b.count as number); }
export function nested(b: Box): void { ((b.count as any)!) += 1; }
export function bracket(b: Box): void { (<any>b["count"])++; }
export function forOf(b: Box, xs: number[]): void { for (b.count of xs) {} }
export function forIn(b: Box, o: object): void { for ((b.count as any) in o) {} }
export function objectPattern(b: Box, p: { n: number }): void { ({ n: b.count } = p); }
export function arrayPattern(b: Box, p: number[]): void { [b.count = 3] = p; }
export function restPattern(b: Box, p: any[]): void { [, ...(b.count as any)] = p; }
export function onlyReads(b: Box, o: Other): void { [o.count = b.count] = [1]; }
export function removed(b: Box): void { delete (b.count); }
export function removedOptional(b?: Box): void { delete (b?.count)!; }
