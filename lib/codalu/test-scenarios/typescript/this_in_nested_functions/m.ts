import { A, B as Other } from "./stores";

// `store` of the class around a function is not the `store` its `this` has at run time.
export class ObjectMethod {
  store = new A();
  make() { return { store: new Other(), go() { this.store.close(); } }; }
}
export class ObjectProperty {
  store: A;
  constructor() { this.store = new A(); }
  make() { return { store: new Other(), go: function () { this.store.close(); } }; }
}
export class ArrowInObjectMethod {
  store = new A();
  make() { return { store: new Other(), go() { [1].forEach(() => this.store.close()); } }; }
}
export class Callback {
  store = new A();
  run(each: Function) { each(function () { this.store.close(); }); }
}
export class NamedFunction {
  store = new A();
  run() { function inner() { this.store.close(); } inner.call({ store: new Other() }); }
}

// The class itself, or a written type.
export class Arrow {
  store = new A();
  run() { [1].forEach(() => this.store.close()); }
}
export class FunctionField {
  store = new A();
  run = function () { this.store.close(); };
}
export class Annotated {
  store = new A();
  run() { return function (this: { store: Other }) { this.store.close(); }; }
}
