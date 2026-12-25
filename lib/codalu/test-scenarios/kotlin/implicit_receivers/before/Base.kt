package app.base

open class Base {
    fun flush() = 1
    open fun close() = 2

    companion object {
        fun reset() = 3
    }
}

fun flush() = 10
