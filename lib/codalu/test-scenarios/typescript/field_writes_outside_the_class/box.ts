export class A { save(): void {} }
export class B { save(): void {} }

export class Box { store = new A(); }
export class Either { store: A | B = new A(); }
export const shared = new Box();
