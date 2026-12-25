package shop

/** Keeps [name]. */
fun save(name: String) = name.length

/** Keeps two names. */
fun both() = save("a") + save("b")
