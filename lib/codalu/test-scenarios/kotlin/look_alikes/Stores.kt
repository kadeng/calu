package look

interface Store {
    /** Keep one text. */
    fun put(text: String): Int
}

open class Disk : Store {
    override fun put(text: String) = 1
}

class Memory : Store {
    override fun put(text: String) = 2
}

class Queue {
    fun put(text: String) = 3
}

fun <R> inQueue(block: Queue.() -> R): R = Queue().block()

class Checked : Disk() {
    /** `super` is the class's base also where `this` is a queue. */
    override fun put(text: String) = inQueue { super.put(text) + put(text) }
}

fun either(first: Boolean): Int {
    val store = if (first) Disk() else Memory()
    return store.put("a")
}
