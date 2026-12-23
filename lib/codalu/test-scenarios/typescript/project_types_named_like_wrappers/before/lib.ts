export class Foo { get(): number { return 1 } }
export class Optional<T> { get(): T { return null as any } }
export class Union<A, B> { get(): A { return null as any } }
