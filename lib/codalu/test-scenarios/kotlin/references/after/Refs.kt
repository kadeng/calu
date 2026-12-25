package refs

annotation class Marker(val text: String = "")

fun save(text: String) = 0

object Files {
    fun open(name: String) = 0
}

class Reader {
    fun read(name: String) = 0

    companion object Factory {
        fun create() = Reader().also { }
    }
}
