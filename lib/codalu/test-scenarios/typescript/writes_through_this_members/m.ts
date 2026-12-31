import { A, B, Box as Holder, C } from "./stores";

export class Private {
  #box = new Holder();
  fill(): void { (this.#box as any).store = new B(); }
  run(): void { this.#box.store.save(); }
}
export class PrivateNested {
  #outer = { inner: new Holder() };
  fill(): void { (this.#outer!.inner as any)["store"] = new B(); }
  run(): void { this.#outer.inner.store.save(); }
}
export class PrivateOfParameter {
  #box = new Holder();
  static run(p: PrivateOfParameter): void {
    (p.#box as any).store = new B();
    p.#box.store.save();
  }
}
export class Public {
  box = new Holder();
  fill(): void { (this.box as any).store = new B(); }
  run(): void { this.box.store.save(); }
  // `this` is the object literal here.
  make(): object { return { box: { store: new C() }, go() { this.box.store.save(); } }; }
}
export class OtherField {
  #box = new Holder();
  #spare = new Holder();
  fill(): void { (this.#spare as any).store = new B(); }
  run(): void { this.#box.store.save(); }
}
