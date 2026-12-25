package math

import kotlin.reflect.KProperty

class Vec(val x: Int) {
    operator fun plus(other: Vec) = Vec(other.x + x)
    operator fun get(index: Int) = x
    operator fun set(index: Int, value: Int) {}
    operator fun contains(value: Int) = value == x
    operator fun invoke(scale: Int) = Vec(x * scale)
    operator fun component1() = x
    operator fun unaryMinus() = Vec(-x)
    operator fun compareTo(other: Vec) = x - other.x
    infix fun dot(other: Vec) = x * other.x
    override fun equals(other: Any?) = other is Vec && other.x == x
    override fun hashCode() = x
}

class Remembered {
    operator fun getValue(owner: Any?, property: KProperty<*>) = 1
    operator fun setValue(owner: Any?, property: KProperty<*>, value: Int) {}
}

fun sum(a: Vec, b: Vec) = a + b

fun numbers(a: Int, b: Int) = a + b

fun first(a: Vec) = a[0]

fun list(a: List<Int>) = a[0]

fun store(a: Vec) { a[0] = 1 }

fun holds(a: Vec) = 1 in a

fun called(a: Vec) = a(2)

fun functionCalled(a: (Int) -> Int) = a(2)

fun split(a: Vec): Int {
    val (x) = a
    return x
}

fun negated(a: Vec) = -a

fun infix(a: Vec, b: Vec) = a dot b

fun remembered(): Int {
    var value by Remembered()
    value = 2
    return value
}

fun added(a: Vec): Vec {
    var sum = a
    sum += a
    return sum
}
