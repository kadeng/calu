export class Foo { run(): void {} }

export function called(f: Foo, k: string): void { f[k](); }
export function optional(f: Foo, k: string): void { f?.[k](); }
export function constructed(f: any, k: string): void { new (f[k])(); }
export function read(f: Foo, k: string): void { const g = f[k]; }
export function literal(f: Foo): void { f["run"](); }
