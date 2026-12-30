package io.github.kadeng.calu.mobile.notify

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.content.ContextCompat
import io.github.kadeng.calu.mobile.app.Sleep
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeoutOrNull

private const val ACTION_WAKE = "io.github.kadeng.calu.mobile.WAKE"

/** Up to this wait the phone stays awake: an alarm is not exact to the second, and Android counts them in Doze. */
private const val SHORT_WAIT_MS = 15_000L

/** The least time between two alarms in Doze. Android gives an app seven an hour then. */
private const val DOZE_WAIT_MS = 9 * 60_000L

/**
 * How much later than asked for an inexact alarm may come, as a part of its wait. Android wakes a sleeping phone at
 * the end of that time. Seen on Android 16; the documentation promises less.
 */
private const val ALARM_DELAY = 0.75

/** The longest time one [PhoneSleep.stayAwake] holds, whatever happens. */
private const val AWAKE_AT_MOST_MS = 3 * 60_000L

/**
 * [Sleep] with Android's alarms and a wake lock.
 *
 * A wait of more than [SHORT_WAIT_MS] sets an alarm that also goes off in Doze, the state of a phone that lies
 * idle for long. It is an inexact one: exact alarms in Doze need a permission of the user. It is set early enough
 * that its delay ends with the wait, so the wait can also end sooner, after four sevenths of its time. In Doze the
 * alarm is set for [DOZE_WAIT_MS] and can come seven minutes later. More frequent alarms would use up
 * Android's allowance and then stay away for most of an hour.
 *
 * All calls come from the main thread, and one [pause] runs at a time.
 *
 * @param context Any context of the app.
 */
class PhoneSleep(context: Context) : Sleep {
    private val context = context.applicationContext
    private val power = context.getSystemService(PowerManager::class.java)
    private val alarms = context.getSystemService(AlarmManager::class.java)
    private val lock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "calu:connection").apply { setReferenceCounted(false) }

    override suspend fun pause(ms: Long, asleepMs: Long) {
        if (minOf(ms, asleepMs) <= SHORT_WAIT_MS) {
            stayAwake()
            return delay(minOf(ms, asleepMs))
        }
        val soonest = (asleepMs / (1 + ALARM_DELAY)).toLong()
        withTimeoutOrNull(ms) { alarm(if (power.isDeviceIdleMode) maxOf(soonest, DOZE_WAIT_MS) else soonest) }
    }

    /** Whether a [stayAwake] holds. */
    private var asked = false

    /** How many [whileAwake] run. */
    private var works = 0

    override fun stayAwake() {
        asked = true
        lock.acquire(AWAKE_AT_MOST_MS)
    }

    override fun maySleep() {
        asked = false
        releaseUnlessNeeded()
    }

    override suspend fun whileAwake(work: suspend () -> Unit) {
        works += 1
        lock.acquire(AWAKE_AT_MOST_MS)
        try {
            work()
        } finally {
            works -= 1
            releaseUnlessNeeded()
        }
    }

    private fun releaseUnlessNeeded() {
        if (!asked && works == 0 && lock.isHeld) lock.release()
    }

    /**
     * Wait for an alarm that is due in [ms] at the soonest and wakes the phone. The phone may sleep once the alarm is set,
     * and is kept awake when this returns.
     */
    private suspend fun alarm(ms: Long) {
        val rang = CompletableDeferred<Unit>()
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                // Android itself keeps the phone awake only until this method returns.
                stayAwake()
                rang.complete(Unit)
            }
        }
        val wake = PendingIntent.getBroadcast(
            context,
            0,
            Intent(ACTION_WAKE).setPackage(context.packageName),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        ContextCompat.registerReceiver(context, receiver, IntentFilter(ACTION_WAKE), ContextCompat.RECEIVER_NOT_EXPORTED)
        try {
            alarms.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + ms, wake)
            // Not before: nothing would wake a phone that falls asleep without an alarm.
            maySleep()
            rang.await()
        } finally {
            alarms.cancel(wake)
            context.unregisterReceiver(receiver)
        }
    }
}
