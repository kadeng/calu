export class A { save(): void {} }
export class B { save(): void {} }

export class Bracket {
  store = new A();
  swap(): void { this["store"] = new B(); }
  run(): void { this.store.save(); }
}
export class BracketNonNull {
  store = new A();
  swap(): void { this["store"]! = new B(); }
  run(): void { this.store.save(); }
}
export class BracketPattern {
  store = new A();
  swap(b: B): void { [this["store"]] = [b]; }
  run(): void { this.store.save(); }
}
export class AsAny {
  store = new A();
  swap(): void { (this as any).store = new B(); }
  run(): void { this.store.save(); }
}
export class AngleAny {
  store = new A();
  swap(): void { (<any>this)["store"] = new B(); }
  run(): void { this.store.save(); }
}
export class Satisfies {
  #store = new A();
  swap(): void { (this satisfies Satisfies).#store = new B(); }
  run(): void { this.#store.save(); }
}
export class StaticBlock {
  static store = new A();
  static { for (const k of [1]) { this.store = new B(); } }
  static run(): void { this.store.save(); }
}
export class FieldCallback {
  store = new A();
  xs = [1].map(x => { this.store = new B(); return x; });
  run(): void { this.store.save(); }
}
export class Outer {
  store = new A();
  make(): void {
    class Nested {
      store = new A();
      xs = [1].map(x => { this.store = new B(); return x; });
      run(): void { this.store.save(); }
    }
  }
  run(): void { this.store.save(); }
}
export class Untouched {
  store = new A();
  other = new A();
  swap(): void { this["other"] = new B(); }
  run(): void { this.store.save(); }
}

const box = { inner: { store: new A() } };
box["inner"].store = new B();
export function throughObject(): void { box.inner.store.save(); }
