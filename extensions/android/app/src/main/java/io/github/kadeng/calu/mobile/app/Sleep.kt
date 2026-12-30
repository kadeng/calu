package io.github.kadeng.calu.mobile.app

import kotlinx.coroutines.delay

/**
 * The sleep of the phone, as far as the connection has to do with it. With the screen off a phone stops its
 * processor whenever no app keeps it awake. A coroutine's `delay` stands still during that time. The app's
 * implementation is [io.github.kadeng.calu.mobile.notify.PhoneSleep].
 */
interface Sleep {
    /**
     * Wait until the phone was awake for [ms], or until about [asleepMs] have passed, whichever is first. For the
     * second the phone is woken if it sleeps. Android can make that sooner by some of the time, and later while
     * the phone lies idle.
     *
     * The phone may sleep during a long wait, also after [stayAwake]. After the wait the caller calls
     * [stayAwake] at once if it goes on to use the network.
     */
    suspend fun pause(ms: Long, asleepMs: Long = ms)

    /** Keep the phone awake until [maySleep] or a long [pause], but a few minutes at most. */
    fun stayAwake()

    /** The connection needs the phone awake no longer; without a [stayAwake] before it does nothing. */
    fun maySleep()
}

/** The [Sleep] of a machine that never sleeps, for tests. */
object NeverAsleep : Sleep {
    override suspend fun pause(ms: Long, asleepMs: Long) = delay(minOf(ms, asleepMs))

    override fun stayAwake() = Unit

    override fun maySleep() = Unit
}
