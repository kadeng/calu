package shop.store

private fun check(text: String) = text.length > 1

fun nightly() = save("same package, no import")

fun checked() = check("the private function of this file")
