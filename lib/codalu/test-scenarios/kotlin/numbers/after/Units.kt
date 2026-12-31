package units

class Vec(val x: Double)

/** Scales a vector. */
operator fun Double.times(vec: Vec) = Vec(this * vec.x)

operator fun Long.times(vec: Vec) = Vec(vec.x)

/** Adds a line. */
operator fun String.unaryPlus() = Line()

class Line {
    fun end() {}
}

operator fun Int.contains(vec: Vec) = vec.x > 0

fun Vec.draw() = x

fun Float.show() = 1

fun Double.show() = 2

fun Long.show() = 3

fun Int.show() = 4

fun UInt.show() = 5

fun ULong.show() = 6

fun Char.show() = 7

fun String.show() = 8
