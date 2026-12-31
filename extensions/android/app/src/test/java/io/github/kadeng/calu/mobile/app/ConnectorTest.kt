package io.github.kadeng.calu.mobile.app

import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class ConnectorTest {
    /** The work goes on after the caller's timeout, as the SSH library's wait for the login does. */
    @Test
    fun workThatHangsIsLeftBehindAndWhatItMakesLateIsDiscarded() = runBlocking {
        val hangs = CountDownLatch(1)
        val discarded = LinkedBlockingQueue<String>()
        val made = withTimeoutOrNull(50) {
            onOwnThread(discarded::add) {
                hangs.await()
                "late"
            }
        }
        assertNull(made)
        assertTrue(discarded.isEmpty())
        hangs.countDown()
        assertEquals("late", discarded.poll(5, TimeUnit.SECONDS))
    }

    @Test
    fun resultsAndFailuresReachTheCaller() {
        val discarded = mutableListOf<String>()
        assertEquals("made", runBlocking { onOwnThread(discarded::add) { "made" } })
        assertTrue(discarded.isEmpty())
        val failed = assertThrows(IOException::class.java) {
            runBlocking { onOwnThread(discarded::add) { throw IOException("no route to host") } }
        }
        assertEquals("no route to host", failed.message)
    }
}
