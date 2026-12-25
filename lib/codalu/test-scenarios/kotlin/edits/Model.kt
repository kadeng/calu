package lib

interface Runner {
    /** Run once. */
    fun run(): Int
}

class Plain : Runner {
    override fun run() = 1
}

class Fast {
    fun run() = 2
}

class Forwarding(private val inner: Runner) : Runner by inner

class Model {
    companion object Tools {
        fun make() = Model()
    }
}

data class Pair2(val a: Int, val b: Int)

fun chosen() = Plain()

fun Fast.speed() = 3
