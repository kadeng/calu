package app.base

open class Base {
    fun flush() = 1 + 1
    open fun close() = 2

    companion object {
        fun reset() = 4
    }
}

fun flush() = 11
