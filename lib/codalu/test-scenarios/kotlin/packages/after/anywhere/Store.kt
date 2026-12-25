package shop.store

/** Keep a record on this machine. */
fun save(text: String): Int = text.trim().length

/** Another function of the same name for a number. */
fun save(number: Int, copies: Int): Int = number * copies

private fun check(text: String) = text.isNotEmpty()

fun checkedSave(text: String) = if (check(text)) save(text) else 0
