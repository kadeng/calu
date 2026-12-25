package look

fun limit() = 1

fun create() = 1

fun help() = 1

fun transform(text: String) = text

class Bounds(limit: () -> Int) {
    val first = limit()
    val later get() = limit()
}

interface Made {
    companion object {
        fun create() = 2
    }
}

class Maker : Made {
    fun make() = create()
}

object Tools {
    fun help() = 2

    class Nested {
        fun ask() = help()
    }
}

fun String.transform(block: (String) -> String) = block(this)

fun String.shout(transform: Boolean) = if (transform) transform { it.uppercase() } else this
