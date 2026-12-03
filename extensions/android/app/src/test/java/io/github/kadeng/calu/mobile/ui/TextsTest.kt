package io.github.kadeng.calu.mobile.ui

import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.data.isMuted
import io.github.kadeng.calu.mobile.notify.connectionText
import io.github.kadeng.calu.mobile.notify.notificationTexts
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.testing.session
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.OffsetDateTime
import java.time.ZoneOffset

class TextsTest {
    private val now = OffsetDateTime.parse("2026-12-03T12:00:00+00:00").toInstant().toEpochMilli()

    @Test
    fun ageUsesTheLargestFittingUnit() {
        assertEquals("just now", age("2026-12-03T11:59:30+00:00", now))
        assertEquals("5 min ago", age("2026-12-03T11:55:00+00:00", now))
        assertEquals("3 h ago", age("2026-12-03T09:00:00+00:00", now))
        assertEquals("47 h ago", age("2026-12-01T12:30:00+00:00", now))
        assertEquals("2 d ago", age("2026-12-01T12:00:00+00:00", now))
        // Another offset names the same moment; fractions of a second are read too.
        assertEquals("5 min ago", age("2026-12-03T13:54:59.500000+02:00", now))
        // Minutes that are not full yet do not count.
        assertEquals("4 min ago", age("2026-12-03T11:55:00.123456+00:00", now))
        // A clock that runs ahead on the server gives no negative age.
        assertEquals("just now", age("2026-12-03T12:00:20+00:00", now))
        assertEquals("", age("yesterday", now))
        assertEquals("", age("", now))
    }

    @Test
    fun theMuteTextNamesItsEnd() {
        assertEquals("Notifications are on.", muteText(0, now, ZoneOffset.UTC))
        assertEquals("Notifications are on.", muteText(now, now, ZoneOffset.UTC))
        assertEquals("Notifications are muted.", muteText(MUTED_FOREVER, now, ZoneOffset.UTC))
        assertEquals("Notifications are muted until 13:00.", muteText(now + 3_600_000, now, ZoneOffset.UTC))
        assertEquals("Notifications are muted until 4 Dec, 06:00.", muteText(now + 18 * 3_600_000, now, ZoneOffset.UTC))
    }

    @Test
    fun aMuteHoldsUntilItsEnd() {
        assertFalse(isMuted(0, now))
        assertTrue(isMuted(now + 1, now))
        assertFalse(isMuted(now, now))
        assertTrue(isMuted(MUTED_FOREVER, now))
    }

    @Test
    fun unnamedSessionUsesItsDirectory() {
        assertEquals("release", sessionTitle(session("s1", name = "release")))
        assertEquals("project", sessionTitle(session("s1", where = "buildbox:/home/kai/project")))
        assertEquals("project", sessionTitle(session("s1", where = "buildbox:/home/kai/project/")))
        assertEquals("s1", sessionTitle(session("s1", where = "buildbox:/")))
    }

    @Test
    fun theStatusOfASessionSaysWhenItStartedOrEnded() {
        assertEquals("running · started 3 h ago", sessionStatus(session("a"), now))
        assertEquals(
            "ended · ended 5 min ago",
            sessionStatus(session("a", endedAt = "2026-12-03T11:55:00+00:00"), now),
        )
        assertEquals(
            "running · started 3 h ago · its process seems gone",
            sessionStatus(session("a").copy(stale = true), now),
        )
    }

    @Test
    fun aTabIsReadWithTheNumberOfWaitingSteps() {
        assertEquals("Sessions", tabDescription("Sessions", 0))
        assertEquals("Waiting, 1 step", tabDescription("Waiting", 1))
        assertEquals("Waiting, 12 steps", tabDescription("Waiting", 12))
    }

    @Test
    fun aNotificationShowsWhereWhatAndWhy() {
        assertEquals(
            "buildbox:/home/kai/project" to "git push\nIt publishes.",
            notificationTexts(escalation(1, about = "git push", reason = "It publishes.")),
        )
        val bare = escalation(1, about = "git push", reason = "", where = "")
        assertEquals("calu" to "git push", notificationTexts(bare))
    }

    @Test
    fun aLongStepIsCutInItsNotificationAndTheReasonStays() {
        val script = (1..90).joinToString("\n") { "echo step $it" }
        assertEquals(
            "echo step 1\necho step 2\necho step 3 …\nIt runs a long script.",
            notificationTexts(escalation(1, about = script, reason = "It runs a long script.")).second,
        )
        val oneLine = "x".repeat(500)
        val long = escalation(1, about = oneLine, reason = "Why.")
        assertEquals("x".repeat(240) + " …\nWhy.", notificationTexts(long).second)
        // Three short lines are not cut.
        assertEquals("a\nb\nc\nWhy.", notificationTexts(escalation(1, about = "a\nb\nc", reason = "Why.")).second)
    }

    @Test
    fun connectionTextCoversEachState() {
        val online = AppState(link = Link.Online("1.2.3"))
        assertEquals("Connected. Nothing waits.", connectionText(online))
        assertEquals("Connected. 1 step waits for you.", connectionText(online.copy(waiting = listOf(escalation(1)))))
        assertEquals(
            "Connected. 2 steps wait for you.",
            connectionText(online.copy(waiting = listOf(escalation(1), escalation(2)))),
        )
        val lost = AppState(link = Link.Failed("x", retrying = true))
        assertEquals("Connection lost. Trying again.", connectionText(lost))
        assertEquals("Not connected.", connectionText(AppState(link = Link.Failed("x", retrying = false))))
        assertEquals("Not connected.", connectionText(AppState()))
        assertEquals("Connecting.", connectionText(AppState(link = Link.Connecting)))
        assertEquals("The server needs the calu password.", connectionText(AppState(link = Link.Password(false))))
        assertEquals(
            "The server's host key has to be confirmed.",
            connectionText(AppState(link = Link.HostKey("SHA256:k", null))),
        )
    }
}
