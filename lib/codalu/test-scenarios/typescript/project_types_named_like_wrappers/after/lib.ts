export class Foo { get(): number { return 2 } }
export class Optional<T> { get(): T { return undefined as any } }
export class Union<A, B> { get(): A { return undefined as any } }
