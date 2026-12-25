package uses

import shop.Store

class Special : Store() {
    override fun save(name: String) = 1
}

fun members(store: Store): Int {
    store.title = store.title + "b"
    return store.save("a")
}

fun accessors(store: Store) = store.getTitle()

fun opened() = Store.open().save("b")

fun lent(store: Store) = store.lend { it.save("c") }

fun unrelated(title: String) = title.length
