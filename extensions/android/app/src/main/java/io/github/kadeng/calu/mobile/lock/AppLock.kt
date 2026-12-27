package io.github.kadeng.calu.mobile.lock

import io.github.kadeng.calu.mobile.data.SettingsStore
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/** When the user has to unlock the app, from the strictest choice to the weakest. */
enum class LockWhen {
    /** Each time the app comes back to the screen. */
    EVERY_TIME,

    /** Once after the app's process has started. */
    ONCE,

    NEVER,
}

/**
 * The app's lock.
 *
 * @property locked True while nothing of the app may be seen or operated.
 * @property choice When the user wants to be asked.
 * @property canAsk False if the phone has no screen lock: Android has nothing to ask for then, and the
 *   app is never locked.
 */
data class LockState(val locked: Boolean, val choice: LockWhen, val canAsk: Boolean)

/** How long a picker the app opened may be on screen before coming back from it counts as opening the app. */
const val PICKER_MS = 120_000L

/**
 * Decides when the app is locked. It asks nobody and draws nothing: the activity tells it what
 * happens ([shown], [hidden], [picking], [passed]) and shows [state].
 *
 *     process starts                 locked, unless the choice is NEVER
 *     hidden, EVERY_TIME             locked, unless a picker of the app covers it
 *     shown                          locked if a picker of the app took longer than [PICKER_MS]
 *     passed                         unlocked
 *     the phone has no screen lock   never locked; looked up each time the app is shown
 *
 * One lock lives as long as the app's process. A new process begins locked.
 *
 * @param settings Keeps the choice.
 * @param canAsk Whether the phone has a screen lock now.
 * @param now Milliseconds of a clock that only goes forward, also while the phone sleeps.
 */
class AppLock(
    private val settings: SettingsStore,
    private val canAsk: () -> Boolean,
    private val now: () -> Long,
) {
    /** Whether the user has unlocked the app since it was last locked. */
    private var open = false

    /** When the app opened a picker that is still to come back; null for none. */
    private var pickedAt: Long? = null

    private val current = MutableStateFlow(look())

    /** The lock as the screens show it. */
    val state: StateFlow<LockState> = current

    private fun look() = canAsk().let { LockState(locked = it && !open && settings.lockWhen != LockWhen.NEVER, settings.lockWhen, it) }

    /** The app is on the screen again. */
    fun shown() {
        pickedAt?.let { if (now() - it > PICKER_MS) open = false }
        pickedAt = null
        current.value = look()
    }

    /** The app has left the screen; not called for a rotation, which only makes the screen anew. */
    fun hidden() {
        if (pickedAt == null && settings.lockWhen == LockWhen.EVERY_TIME) open = false
        current.value = look()
    }

    /** The app opens a dialog or picker of Android and gets its answer: covered by it, the app stays unlocked. */
    fun picking() {
        pickedAt = now()
    }

    /** The user has passed Android's check. */
    fun passed() {
        open = true
        current.value = look()
    }

    /** Whether [choice] protects less than the present one, so that the user has to pass the check first. */
    fun needsCheck(choice: LockWhen): Boolean = choice > settings.lockWhen && canAsk()

    /** Keep a choice; the caller has asked for the check if it [needsCheck]. The app stays unlocked now. */
    fun choose(choice: LockWhen) {
        open = true
        settings.lockWhen = choice
        current.value = look()
    }
}
