import { A, B, Box as Base, Either, shared } from "./box";

export class CastInSubclass extends Base {
  swap(): void { (this as any).store = new B(); }
  run(): void { this.store.save(); }
}
export class BracketInSubclass extends Base {
  swap(): void { this["store"] = new B(); }
  run(): void { this.store.save(); }
}
export class PlainInSubclass extends Base {
  swap(): void { this.store = new B(); }
  run(): void { this.store.save(); }
}
export class Second extends PlainInSubclass {
  swapAgain(): void { this["store"] = new B(); }
  runAgain(): void { this.store.save(); }
}
export class Redeclared extends Base {
  store = new B();
  swap(): void { (this as any).store = new B(); }
  run(): void { this.store.save(); }
}
export class Auto {
  accessor store = new A();
  swap(): void { this["store"] = new B(); }
  run(): void { this.store.save(); }
}
export class Unrelated {
  swap(): void { (this as any).store = new B(); }
  run(): void { (this as any).store.save(); }
}
export class OnClass extends Base { static store = new A(); }

(shared as any).store = new B();
export function throughImport(): void { shared.store.save(); }

const local = { box: new Base() };
export function patch(): void { (local as any).box["store"] = new B(); }
export function throughPath(): void { local.box.store.save(); }

export function cast(b: Base, c: boolean): void {
  if (c) (b as any).store = new B();
  b.store.save();
}
export function bracket(b: Base): void {
  b.store.save();
  b["store"] = new B();
}
export function plain(b: Base): void {
  b.store = new B();
  b.store.save();
}
export function union(b: Either, c: boolean): void {
  if (c) (b as any).store = new B();
  b.store.save();
}
export function untyped(b: any): void {
  b.store = new B();
  b.store.save();
}
export function ofOther(b: Base, other: Base): void {
  (other as any).store = new B();
  b.store.save();
}
export function onFunction(): void {
  (onFunction as any).store = new B();
  (onFunction as any).store.save();
}
export function onClass(): void {
  (OnClass as any).store = new B();
  OnClass.store.save();
}
