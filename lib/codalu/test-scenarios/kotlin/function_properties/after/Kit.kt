package shop

class Store { fun save() = 1 }

class Shelf { fun save() = 2 }

class Opener { operator fun invoke() = Store() }

val make: () -> Store get() = { Store() }

val opener: Opener get() = Opener()

class Kit { val make: () -> Store get() = { Store() } }

fun topLevel() = make().save()

fun byOperator() = opener().save()

fun member(kit: Kit) = kit.make().save()
