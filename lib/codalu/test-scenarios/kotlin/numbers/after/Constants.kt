package app

import units.Vec
import units.contains
import units.times as times
import units.unaryPlus
import units.draw
import units.show

fun double(vec: Vec) = 2.0 * vec

fun long(vec: Vec) = 2L * vec

fun variable(factor: Double, vec: Vec) = factor * vec

fun drawn(vec: Vec) = (2.0 * vec).draw()

fun line() {
    (+"text").end()
}

fun inside(vec: Vec) = vec in 3

fun showFloat() = 1.5f.show()

fun showDouble() = 1.5.show()

fun showInt() = 1_000.show()

fun showLong() = 0xFFFF_FFFF.show()

fun showUInt() = 1u.show()

fun showULong() = 1UL.show()
