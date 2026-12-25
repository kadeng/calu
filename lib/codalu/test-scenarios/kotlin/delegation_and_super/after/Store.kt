package store

interface Store {
    /** Keep the text. */
    fun put(text: String): Int
    fun size(): Int = 0
}

class Disk : Store {
    override fun put(text: String) = text.trim().length
    override fun size() = 1
}

class Counting(private val inner: Store) : Store by inner {
    override fun size() = inner.size() + 1
}

class Other {
    fun put(text: String) = 0
}

open class Logged : Store {
    override fun put(text: String) = 2
}

class Louder : Logged(), Store {
    override fun put(text: String) = super.put(text) + 1
    override fun size() = super<Store>.size()
}

fun counted(store: Counting) = store.put("goes to the inner store")

fun countedSize(store: Counting) = store.size()

fun other(store: Other) = store.put("another class")
