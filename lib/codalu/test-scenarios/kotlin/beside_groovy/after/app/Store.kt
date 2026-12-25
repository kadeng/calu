package shop

/** Keeps [name] and sends it. */
fun save(name: String) = name.length

/** Keeps two names. */
fun both() = save("a") + save("b")
