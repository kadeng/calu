import { Optional, Union as Either, Foo } from "./lib"
export function optional(x: Optional<Foo>) { return x.get() }
export function either(x: Either<Foo, string>) { return x.get() }
export function plain(x: Foo) { return x.get() }
