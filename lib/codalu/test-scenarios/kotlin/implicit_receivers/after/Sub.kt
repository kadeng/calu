package app

import app.base.Base
import app.base.flush

class Sub : Base() {
    fun inherited() = flush()
    fun withThis() = this.flush()
    fun ofTheBaseClass() = reset()

    class Nested {
        fun hasNoOuterInstance() = flush()
    }

    inner class Inner {
        fun ofTheOuterInstance() = flush()
        fun byLabel() = this@Sub.flush()
    }
}

class Unrelated {
    fun flush() = 20
    fun own() = flush()
}

fun onNothing() = flush()

fun applied(sub: Sub) = sub.apply { flush() }

fun withAnother(other: Unrelated) = with(other) { flush() }

fun plainLiteral(items: List<Int>) = items.forEach { flush() }

fun parameter(flush: () -> Int) = flush()

fun localFunction(): Int {
    fun flush() = 30
    return flush()
}

fun literalParameter(items: List<() -> Int>) = items.map { flush -> flush() }

fun build(block: Sub.() -> Unit) = Sub().block()

fun ownBuilder() = build { flush() }

fun Sub.extended() = flush()
