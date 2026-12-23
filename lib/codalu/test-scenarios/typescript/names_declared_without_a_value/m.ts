export class Foo { run(): void {} }
export class Other { run(): void {} }

export function caught(e: Other): void { try { e.run(); } catch (e) { e.run(); } }
export function caughtPattern(e: Other): void { try {} catch ({ e }) { e.run(); } }
export function keys(e: Other, o: object): void { for (const e in o) { e.run(); } }
export function reused(e: Other, o: object): void { for (e in o) {} e.run(); }
export function declared(e: Other): void { { let e; e.run(); } }
export function counted(e: Other): void { { let e; e += 1; e.run(); } }
export function assigned(e: Other): void {
  { let e; [1].forEach(() => { e = new Foo(); }); e.run(); }
}
export function parameter(e: Other): void { { let f; e.run(); } }
