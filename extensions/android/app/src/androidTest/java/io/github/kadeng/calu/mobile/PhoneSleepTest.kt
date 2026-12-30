package io.github.kadeng.calu.mobile

import android.os.ParcelFileDescriptor
import android.os.SystemClock
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.notify.PhoneSleep
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/** The waits of [PhoneSleep] with Android's real alarms and wake locks. */
@RunWith(AndroidJUnit4::class)
class PhoneSleepTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val app = instrumentation.targetContext
    private val sleep = PhoneSleep(app)

    @After
    fun letThePhoneSleep() {
        sleep.maySleep()
        shell("dumpsys deviceidle unforce")
        shell("dumpsys battery reset")
    }

    /** Run a command as `adb shell` does, and return what it writes. */
    private fun shell(command: String): String =
        ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command))
            .use { it.readBytes().decodeToString() }

    /** Whether Android counts a wake lock of the app now. */
    private fun awake(): Boolean = shell("dumpsys power").lines()
        .any { "PARTIAL_WAKE_LOCK" in it && "'calu:connection'" in it }

    /** How many alarms of the app are set, of those that wake the phone. */
    private fun alarms(): Int = shell("dumpsys alarm").lines()
        .count { Regex("""ELAPSED_WAKEUP #\d+: Alarm\{.* ${app.packageName}\}""") in it }

    /** The time the phone is awake never reaches the hour, so only the alarm can end the wait. */
    @Test
    fun aLongWaitLetsThePhoneSleepAndAnAlarmEndsIt() = runBlocking(Dispatchers.Main) {
        sleep.stayAwake()
        assertTrue(awake())
        val began = SystemClock.elapsedRealtime()
        val wait = launch { sleep.pause(3_600_000, asleepMs = 20_000) }
        kotlinx.coroutines.delay(1_000)
        assertEquals(false, awake())
        assertEquals(1, alarms())
        wait.join()
        val waited = SystemClock.elapsedRealtime() - began
        assertTrue("waited $waited ms", waited in 11_000..25_000)
        assertTrue("the caller may go on", awake())
    }

    @Test
    fun aWaitDoesNotLetThePhoneSleepWhileOtherWorkNeedsIt() = runBlocking(Dispatchers.Main) {
        val work = launch { sleep.whileAwake { kotlinx.coroutines.delay(3_000) } }
        val wait = launch { sleep.pause(60_000) }
        kotlinx.coroutines.delay(1_000)
        assertEquals(1, alarms())
        assertTrue(awake())
        work.join()
        assertEquals(false, awake())
        wait.cancelAndJoin()
    }

    @Test
    fun aCancelledWaitLeavesNoAlarm() = runBlocking(Dispatchers.Main) {
        val wait = launch { sleep.pause(60_000) }
        kotlinx.coroutines.delay(1_000)
        assertEquals(1, alarms())
        wait.cancelAndJoin()
        assertEquals(0, alarms())
        assertEquals(false, awake())
    }

    /** The first attempts after a loss come within seconds also in Doze, where an alarm would not. */
    @Test
    fun aShortWaitKeepsThePhoneAwakeInDoze() = runBlocking(Dispatchers.Main) {
        shell("dumpsys battery unplug")
        shell("dumpsys deviceidle force-idle")
        val began = SystemClock.elapsedRealtime()
        val wait = launch { sleep.pause(5_000) }
        kotlinx.coroutines.delay(1_000)
        assertTrue(awake())
        assertEquals(0, alarms())
        wait.join()
        val waited = SystemClock.elapsedRealtime() - began
        assertTrue("waited $waited ms", waited in 5_000..7_000)
    }
}
