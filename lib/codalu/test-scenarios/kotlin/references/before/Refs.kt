package refs

annotation class Marker(val text: String)

fun save(text: String) = text.length

object Files {
    fun open(name: String) = name.length
}

class Reader {
    fun read(name: String) = name.length

    companion object Factory {
        fun create() = Reader()
    }
}
