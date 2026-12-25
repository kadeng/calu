package settings

interface Settings {
    /** Largest number of retries. */
    val limit: Int
    var level: Int
}

class Stored : Settings {
    override val limit get() = 4
    override var level: Int = 0
        get() = field
        set(value) { field = value + 1 }
    val plain = 1
    val cached by lazy { Stored() }
}

class Fixed(override val limit: Int) : Settings {
    override var level = 1
}

val started: Stored = Stored()

var counter = 1

fun reads(stored: Stored) = stored.limit

fun readsContract(settings: Settings) = settings.limit

fun readsFixed(fixed: Fixed) = fixed.limit

fun writes(stored: Stored) { stored.level = 1 }

fun readsAndWrites(stored: Stored) { stored.level += 1 }

fun readsLevel(stored: Stored) = stored.level

fun topLevel() = started.limit

fun counts() { counter++ }

fun throughDelegate(stored: Stored) = stored.cached.limit

fun shadowed(started: Fixed) = started.limit
