package io.github.kadeng.calu.logic

import io.github.kadeng.calu.state.MAIN
import io.github.kadeng.calu.state.ViewEvent
import io.github.kadeng.calu.state.ViewState
import io.github.kadeng.calu.state.applyEvents
import io.github.kadeng.calu.state.ev
import io.github.kadeng.calu.state.initialViewState
import io.github.kadeng.calu.state.jo
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

/**
 * Tests of what the session view makes of a lost connection to the session
 * (`ServerLoss.kt`), ported from `extensions/vscode/test/unit/serverLoss.test.ts`.
 */
class ServerLossTest {
    private val running = ev("bridge.status", "status" to "running")
    private val attached = ev(
        "ui.attached",
        "session_id" to "s1", "initialize" to mapOf("workspace" to "/w"),
        "snapshot" to mapOf("state" to "running", "conversation_id" to "c-1"), "events" to emptyList<Any>(),
    )
    private val said = ev("assistant.text", "text" to "hello", "agent_id" to null)
    private val escalate = ev(
        "escalation.request",
        "escalation_id" to "e1", "tool_use_id" to "t1", "tool_name" to "Bash", "tool_input" to mapOf("command" to "deploy"),
        "reason" to "r", "rendered" to "", "opened_at" to "2026-11-19T10:00:00+00:00",
    )
    private val unreachable = ev(
        "ui.link",
        "state" to "lost", "message" to "nothing answers at the session's address: the session or its calu server stopped", "cause" to "unreachable",
    )

    /**
     * Build a state from events.
     *
     * @param events The events in order.
     * @return The state.
     */
    private fun stateOf(vararg events: ViewEvent): ViewState = applyEvents(initialViewState(), events.toList())

    /**
     * Build an `ide.status` result with server counts.
     *
     * @param sessions `sessions_running`.
     * @param servers `servers_running`; `null` writes JSON null, `missing` leaves it out.
     * @param missing True to leave `servers_running` out (an older calu).
     * @param reachable `database.reachable`.
     * @return The result.
     */
    private fun status(sessions: Int, servers: Int?, missing: Boolean = false, reachable: Boolean = true): JsonObject = jo(
        "findings" to emptyList<Any>(),
        "database" to mapOf("reachable" to reachable, "place" to "local", "problem" to ""),
        "server" to if (missing) mapOf("sessions_running" to sessions) else mapOf("sessions_running" to sessions, "servers_running" to servers),
    )

    @Test
    fun `a session that ended with its server marks subagents stopped`() {
        val open = stateOf(running, attached, escalate)
        val ended = applyEvents(open, listOf(unreachable))
        assertTrue(transcriptEnded(ended))
        val withAgent = applyEvents(open, listOf(ev("agents.update", "agents" to listOf(mapOf("agent_id" to "A", "description" to "lint", "status" to "running"))), unreachable))
        assertEquals(listOf("stopped"), tabList(withAgent, MAIN, emptyMap()).drop(1).map { it.status })
    }

    @Test
    fun `reads the cause, and for an older bridge the sentence of a refused connection`() {
        assertEquals("revoked", lostCause(JsonPrimitive("revoked"), JsonPrimitive("x")))
        assertEquals("unreachable", lostCause(null, JsonPrimitive("nothing answers at the session's address: the session or its calu server stopped")))
        assertNull(lostCause(null, JsonPrimitive("the session did not answer in time")))
        assertNull(lostCause(JsonPrimitive("something new"), JsonPrimitive("nothing answers at the session's address")))
        assertNull(lostCause(JsonPrimitive(3), null))
    }

    @Test
    fun `tells a stopped server from a running one by ide status`() {
        assertEquals(ServerCheck.RUNNING, serverCheck(status(0, 1)))
        assertEquals(ServerCheck.RUNNING, serverCheck(status(2, null)))
        assertEquals(ServerCheck.STOPPED, serverCheck(status(0, 0)))
        assertEquals(ServerCheck.UNKNOWN, serverCheck(status(0, 0, reachable = false)))
        assertEquals(ServerCheck.UNKNOWN, serverCheck(status(0, null)))
        assertEquals(ServerCheck.UNKNOWN, serverCheck(status(0, null, missing = true)))
        assertEquals(ServerCheck.UNKNOWN, serverCheck(null))
        assertTrue(serverStoppedAfterLoss("unreachable", ServerCheck.STOPPED))
        assertTrue(serverStoppedAfterLoss("unreachable", ServerCheck.UNKNOWN))
        assertFalse(serverStoppedAfterLoss("unreachable", ServerCheck.RUNNING))
        assertFalse(serverStoppedAfterLoss("revoked", ServerCheck.STOPPED))
    }

    @Test
    fun `keeps the transcript, marked as ended, and the open card does not count as waiting`() {
        val s = stateOf(running, attached, said, escalate, unreachable)
        assertTrue(transcriptEnded(s))
        assertTrue(s.items["main"].orEmpty().isNotEmpty())
        assertEquals("open", s.escalations.values.single().status)
        assertEquals(0, decisionsWaiting(s))
        assertTrue(otherOpenEscalations(s, "other").isEmpty())
        assertEquals(0, tabList(s, "main", emptyMap()).single().openEscalations)
        val live = stateOf(running, attached, escalate)
        assertEquals(1, decisionsWaiting(live))
    }

    @Test
    fun `says when a Retry found no server`() {
        assertTrue(serverStoppedMessage("14:02:11").endsWith("Checked at 14:02:11: no server runs yet."))
        assertEquals(10, serverCheckInterval(true))
        assertEquals(30, serverCheckInterval(false))
    }

    @Test
    fun `a new attach ends the mark, another kind of loss keeps link cause`() {
        assertFalse(transcriptEnded(stateOf(running, attached, said, unreachable, attached)))
        val revoked = stateOf(running, attached, ev("ui.link", "state" to "lost", "message" to "the token was revoked", "cause" to "revoked"))
        assertFalse(transcriptEnded(revoked))
        assertEquals("revoked", revoked.link.cause)
    }

    @Test
    fun `a detach or a bridge restart is not an ended session`() {
        assertFalse(transcriptEnded(stateOf(running, attached, unreachable, ev("ui.detached"))))
        assertFalse(transcriptEnded(stateOf(running, attached, unreachable, ev("bridge.status", "status" to "exited"))))
    }
}
