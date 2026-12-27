package io.github.kadeng.calu.mobile.lock

import io.github.kadeng.calu.mobile.data.MemorySettings
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AppLockTest {
    private val settings = MemorySettings()
    private var secure = true
    private var clock = 5_000L

    /** The lock of a new process of the app, whose screen is shown. */
    private fun started() = AppLock(settings, { secure }, { clock }).apply { shown() }

    private val AppLock.locked get() = state.value.locked

    /** Leave the app and come back after [away] milliseconds. */
    private fun AppLock.leaveFor(away: Long) {
        hidden()
        clock += away
        shown()
    }

    @Test
    fun aNewInstallationAsksEachTimeTheAppIsOpened() {
        val lock = started()
        assertEquals(LockState(locked = true, LockWhen.EVERY_TIME, canAsk = true), lock.state.value)
        lock.passed()
        assertFalse(lock.locked)
        lock.hidden()
        assertTrue("already before it is shown again", lock.locked)
        lock.shown()
        assertTrue(lock.locked)
    }

    @Test
    fun onceHoldsForTheProcessAndNeverForGood() {
        settings.lockWhen = LockWhen.ONCE
        val lock = started()
        assertTrue(lock.locked)
        lock.leaveFor(1_000)
        assertTrue("leaving unlocks nothing", lock.locked)
        lock.passed()
        lock.leaveFor(10L * 24 * 3600 * 1000)
        assertFalse(lock.locked)
        assertTrue("another process", started().locked)

        settings.lockWhen = LockWhen.NEVER
        assertFalse(started().apply { leaveFor(1) }.locked)
    }

    @Test
    fun aPickerOfTheAppIsNoSwitchUnlessItTakesLong() {
        val lock = started()
        lock.passed()
        lock.picking()
        lock.leaveFor(PICKER_MS)
        assertFalse(lock.locked)
        // The picker has come back: the next leaving counts.
        lock.leaveFor(1)
        assertTrue(lock.locked)

        lock.passed()
        lock.picking()
        lock.leaveFor(PICKER_MS + 1)
        assertTrue("the picker was left, and the app with it", lock.locked)
        // A picker does not unlock.
        lock.picking()
        lock.leaveFor(1)
        assertTrue(lock.locked)
    }

    @Test
    fun aDialogThatCoversTheAppWithoutHidingItChangesNothing() {
        val lock = started()
        lock.passed()
        lock.picking()
        // The permission question leaves the app on screen; later the app is left for real.
        clock += PICKER_MS + 1
        lock.leaveFor(1)
        assertTrue(lock.locked)
    }

    @Test
    fun withoutAScreenLockTheAppOpensAndWithOneItAsksAgain() {
        secure = false
        val lock = started()
        assertEquals(LockState(locked = false, LockWhen.EVERY_TIME, canAsk = false), lock.state.value)
        secure = true
        lock.leaveFor(1)
        assertTrue(lock.locked)
        secure = false
        lock.leaveFor(1)
        assertFalse(lock.locked)
    }

    @Test
    fun onlyAWeakerChoiceNeedsTheCheck() {
        val order = listOf(LockWhen.EVERY_TIME, LockWhen.ONCE, LockWhen.NEVER)
        for ((from, present) in order.withIndex()) {
            settings.lockWhen = present
            for ((to, wanted) in order.withIndex()) assertEquals("$present to $wanted", to > from, started().needsCheck(wanted))
        }
        settings.lockWhen = LockWhen.EVERY_TIME
        secure = false
        assertFalse("nothing to ask for", started().needsCheck(LockWhen.NEVER))
    }

    @Test
    fun aStricterChoiceCountsFromTheNextLeavingOn() {
        settings.lockWhen = LockWhen.NEVER
        val lock = started()
        lock.choose(LockWhen.EVERY_TIME)
        assertFalse("the user is in the app now", lock.locked)
        lock.leaveFor(1)
        assertTrue(lock.locked)
    }
}
