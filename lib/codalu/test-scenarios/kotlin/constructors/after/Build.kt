package build

fun log(text: String) = text.length

open class Task(val name: String, retries: Int = 1) {
    val total = log(name) + retries

    init {
        log("begin")
    }

    constructor(number: Int, name: String, last: Boolean) : this(name, number) {
        log("second")
    }
}

class Special(name: String) : Task(name)

class Later : Task {
    constructor() : super(1, "later", true)
}

data class Point(val y: Int, val x: Int)

class Pixel(val x: Int, val y: Int)

enum class Mode(val code: Int) {
    FAST(1),
    SLOW(2) {
        override fun label() = "slower"
    };

    open fun label() = "mode"
}

fun one() = Task("one")

fun named() = Task(retries = 2, name = "two")

fun three() = Task(3, "three", false)

fun maker() = listOf("a").map(::Task)

fun special() = Special("special")

fun moved(point: Point) = point.copy(y = 2)

fun parts(point: Point): Int {
    val (x, y) = point
    return x + y
}

fun point() = Point(1, 2)

fun mode() = Mode.SLOW.label()
