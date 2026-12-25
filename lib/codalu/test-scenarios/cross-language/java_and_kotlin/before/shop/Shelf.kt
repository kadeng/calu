package shop

/** A shelf written in Kotlin. */
open class Shelf(val size: Int) {
    /** What the shelf is called. */
    var label: String
        get() = "shelf"
        set(value) { println(value) }

    /** Fills it. */
    open fun fill(count: Int = 1) = count

    companion object {
        /** Builds one. */
        @JvmStatic
        fun build() = Shelf(1)
    }
}

/** Counts shelves. */
fun count(shelves: List<Shelf>) = shelves.size

/** Describes a shelf. */
fun Shelf.describe(prefix: String) = prefix + label
