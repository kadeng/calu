package look

class Page private constructor(val text: String) {
    companion object {
        operator fun invoke(number: Int, size: Int) = Page("$number of $size")
    }
}

fun paged() = Page(1, 2)

abstract class Counter {
    abstract var count: Int
}

class Kept : Counter() {
    override var count: Int = 0
        set(value) { field = value + 1 }
}

fun raise(counter: Counter) { counter.count = 1 }

class Printer {
    fun print(number: Int) = number
    fun print(text: String) = text.length
}

fun printed(printer: Printer) = printer.print("a")
