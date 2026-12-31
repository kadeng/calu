package mixed

import units.show

fun intDouble() = (1 * 2.5).show()

fun intLong(a: Int, b: Long): Int {
    val product = a * b
    return product.show()
}

fun doubleInt(a: Double) = (a / 2).show()

fun chars(c: Char) = (c - 'a').show()

fun moved(c: Char) = (c + 1).show()

fun joined(c: Char) = (c + "text").show()

fun unread(a: Int) = (a * missing()).show()
