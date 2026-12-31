package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.json.objOrEmpty
import io.github.kadeng.calu.json.str
import io.github.kadeng.calu.mobile.testing.FakeSessionLink
import io.github.kadeng.calu.mobile.testing.jsonOf
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.testing.sessionEvent
import io.github.kadeng.calu.mobile.ui.closedText
import io.github.kadeng.calu.mobile.ui.diffSummary
import io.github.kadeng.calu.mobile.ui.literalInput
import io.github.kadeng.calu.state.AssistantItem
import io.github.kadeng.calu.state.EscalationItem
import io.github.kadeng.calu.state.MAIN
import io.github.kadeng.calu.state.ThinkingItem
import io.github.kadeng.calu.state.ToolItem
import io.github.kadeng.calu.state.UserItem
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The chat on what a real bridge answered: `sessions/tour.json` in the test resources is the
 * answer of `ide.attach` and of `session.history` for a scripted session of calu's test
 * server (`uitest/fake_server.py`), recorded through `calu ide`. It has the first two turns of
 * the scenario "tour". The second message says "scenario: stop", but only the first message of
 * a session chooses a scenario. Every step of the first turn was decided; the second turn was
 * interrupted while its step waited for the user. `extensions/android/README.md`, "Building
 * and testing", says how to record it again.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class RecordedSessionTest {
    private val recording: JsonObject =
        Json.parseToJsonElement(javaClass.getResource("/sessions/tour.json")!!.readText()) as JsonObject

    /** One line per row of a transcript: what the screen shows of it, without the layout. */
    private fun outline(chat: ChatState, tab: String): List<String> = TranscriptRows().of(chat.view, tab).map { entry ->
        val row = entry.row
        when (val item = entry.item) {
            is UserItem -> "user: ${row.text}"
            is AssistantItem -> "claude: ${row.text.lineSequence().first()}"
            is ThinkingItem -> "thinking"
            is ToolItem -> listOfNotNull(
                row.title,
                row.linkText.ifEmpty { row.text },
                chat.diffs[item.toolUseId]?.joinToString { diffSummary(it) },
                "FAILED".takeIf { row.failed },
                row.chip,
            ).joinToString(" | ")
            is EscalationItem -> "escalation: ${closedText(row.escalation!!)}"
            else -> "${item.kind}: ${row.title.ifEmpty { row.text }}"
        }
    }

    @Test
    fun theRecordedSessionIsShownAsTheScreenListsIt() = runTest {
        val link = FakeSessionLink().apply {
            recordedAttach = recording.objOrEmpty("attach")
            history = recording.objOrEmpty("history")
        }
        val chat = ChatSession(session("recorded"), backgroundScope, StandardTestDispatcher(testScheduler), {}, {})

        chat.follow(link)
        runCurrent()

        assertEquals(ChatPhase.Attached, chat.state.phase)
        assertEquals(recording.objOrEmpty("attach").str("session_id"), chat.state.view.session.sessionId)
        assertEquals(
            """
            user: scenario: tour
            thinking
            claude: I will rework the greeting and run the tests.
            Read | greeter.py | PASS
            Edit | greeter.py | +1 −1 | PASS
            Bash | python -m pytest -q | PASS
            Bash | git status --short  # calu:allow | ALLOW
            Bash | rm -rf build dist  # calu:deny | DENY
            checker: Command checker
            Bash | git push origin main  # calu:escalate | ESCALATE
            escalation: Allowed.
            Agent | Review the greeter | PASS
            Agent | Watch the test run | PASS
            AskUserQuestion |  | ESCALATE
            escalation: Answered: Good day
            claude: Done: `greeter.py` now says **Good day**. The push went through.
            turn: turn done
            user: scenario: stop
            claude: I will tag the release. That needs your approval in a moment.
            Bash | git tag v1.0 && git push origin v1.0  # calu:escalate | FAILED | ESCALATE
            escalation: This step no longer waits.
            turn: turn interrupted
            """.trimIndent().lines(),
            outline(chat.state, MAIN),
        )
        // Each subagent has a transcript of its own, which begins with what it was asked to do.
        assertEquals(
            listOf(
                "launch: Subagent (general-purpose)",
                "claude: I will search for the greeting.",
                "Grep | Good day | PASS",
                "claude: `greeter.py` uses the greeting in one place.",
            ),
            outline(chat.state, "fake-tool-d4343a7a-8"),
        )
        assertEquals(
            listOf("launch: Subagent (general-purpose), background", "Bash | python -m pytest -q | PASS", "claude: No failures."),
            outline(chat.state, "fake-tool-d4343a7a-12"),
        )
        // The session ended its last turn and nothing waits: the chat takes the next message.
        assertEquals(ChatStatus.Idle, chatStatus(chat.state))
    }

    @Test
    fun aStepThatWaitsInASubagentIsFoundFromTheMainTranscript() = runTest {
        val link = FakeSessionLink().apply { recordedAttach = recording.objOrEmpty("attach") }
        val chat = ChatSession(session("recorded"), backgroundScope, StandardTestDispatcher(testScheduler), {}, {})
        chat.follow(link)
        runCurrent()
        val reviewer = "fake-tool-d4343a7a-8"
        val watcher = "fake-tool-d4343a7a-12"
        fun tool(id: String) = chat.state.view.tools.getValue(id)
        val bash = chat.state.view.tools.values.first { it.name == "Bash" }

        // Nothing waits: the calls that started a subagent lead to its transcript, no other does.
        assertEquals(0, waitingInSubagent(chat.state.view, tool(reviewer)))
        assertEquals(0, waitingInSubagent(chat.state.view, tool(watcher)))
        assertNull(waitingInSubagent(chat.state.view, bash))
        assertNull(waitingInSubagent(chat.state.view, null))

        // A call the checker denies starts no subagent. The view holds the task it was to
        // get and nothing else, so no line leads to a transcript.
        link.emit(
            sessionEvent(
                "tool.use", 8001,
                "tool_use_id" to "denied-agent", "name" to "Agent",
                "input" to jsonOf("description" to "Delete the backups", "prompt" to "Do it.", "subagent_type" to "general-purpose"),
            ),
        )
        link.emit(
            sessionEvent(
                "check.result", 8002,
                "tool_use_id" to "denied-agent", "tool_name" to "Agent", "route" to "subagent", "decision" to "DENY",
                "reason" to "Not asked for.",
            ),
        )
        runCurrent()
        assertEquals(1, chat.state.view.items.getValue("denied-agent").size)
        assertNull(waitingInSubagent(chat.state.view, tool("denied-agent")))

        // The same for a call that was put to the user, who denied it.
        link.emit(
            sessionEvent(
                "tool.use", 8003,
                "tool_use_id" to "asked-agent", "name" to "Agent",
                "input" to jsonOf("description" to "Push the branch", "prompt" to "Do it.", "subagent_type" to "general-purpose"),
            ),
        )
        link.emit(
            sessionEvent(
                "escalation.request", 8004,
                "escalation_id" to "ask-1", "tool_use_id" to "asked-agent", "tool_name" to "Agent",
                "tool_input" to jsonOf("description" to "Push the branch"), "reason" to "A push.",
            ),
        )
        runCurrent()
        // While the user has not decided, the call may still start its subagent.
        assertEquals(0, waitingInSubagent(chat.state.view, tool("asked-agent")))
        link.emit(sessionEvent("escalation.resolved", 8005, "escalation_id" to "ask-1", "decision" to "deny"))
        runCurrent()
        assertNull(waitingInSubagent(chat.state.view, tool("asked-agent")))

        link.emit(sessionEvent("session.state", 9001, "state" to "running"))
        runCurrent()
        assertTrue(canStop(chat.state))
        link.emit(
            sessionEvent(
                "escalation.request", 9002,
                "escalation_id" to "sub-1",
                "agent_id" to reviewer,
                "tool_name" to "Bash",
                "tool_input" to jsonOf("command" to "git push ‮niam nigiro", "timeout" to 5),
                "reason" to "A push.",
                "rendered" to "```\ngit push\n```",
            ),
        )
        link.emit(sessionEvent("session.state", 9003, "state" to "escalated"))
        runCurrent()

        // The main transcript has no card for it; the line of the reviewer's call says that one waits.
        assertEquals(ChatStatus.WaitsForYou, chatStatus(chat.state))
        assertEquals(0, stepsWaitingIn(chat.state.view, MAIN))
        assertEquals(1, stepsWaitingIn(chat.state.view, reviewer))
        assertEquals(1, waitingInSubagent(chat.state.view, tool(reviewer)))
        assertEquals(0, waitingInSubagent(chat.state.view, tool(watcher)))
        // While a step waits, the turn ends by denying it; the chat offers no stop.
        assertFalse(canStop(chat.state))
        // The card also shows the input as it was sent, with the direction mark made visible.
        assertEquals(
            "Command:\ngit push ⟦RLO⟧niam nigiro\n\nInput (JSON):\n{\n  \"command\": \"git push ⟦RLO⟧niam nigiro\",\n  \"timeout\": 5\n}",
            literalInput(chat.state.view.escalations.getValue("sub-1")),
        )
    }

    @Test
    fun aLookIntoASubagentKeepsTheRowsOfTheMainTranscript() = runTest {
        val link = FakeSessionLink().apply { recordedAttach = recording.objOrEmpty("attach") }
        val chat = ChatSession(session("recorded"), backgroundScope, StandardTestDispatcher(testScheduler), {}, {})
        chat.follow(link)
        runCurrent()
        val rows = TranscriptRows()
        val main = rows.of(chat.state.view, MAIN)

        val subagent = rows.of(chat.state.view, "fake-tool-d4343a7a-8")
        val again = rows.of(chat.state.view, MAIN)

        assertEquals(4, subagent.size)
        assertEquals(main.size, again.size)
        assertTrue(main.zip(again).all { (before, after) -> before === after })
        assertEquals(emptyList<TranscriptRow>(), rows.of(chat.state.view, "no such transcript"))

        // An event changes one entry; every other row stays the object it was.
        link.emit(sessionEvent("assistant.text", 9001, "text" to "One more.", "message_id" to "m9001"))
        runCurrent()
        val grown = rows.of(chat.state.view, MAIN)
        assertEquals(main.size + 1, grown.size)
        assertTrue(main.zip(grown).all { (before, after) -> before === after })
    }

    @Test
    fun theRecordedEditHasItsDiffWithTheLinesAroundTheChange() = runTest {
        val link = FakeSessionLink().apply { recordedAttach = recording.objOrEmpty("attach") }
        val chat = ChatSession(session("recorded"), backgroundScope, StandardTestDispatcher(testScheduler), {}, {})
        chat.follow(link)
        runCurrent()

        val diff = chat.state.diffs.values.single().single()
        assertEquals("greeter.py", diff.path)
        assertEquals(
            listOf(
                "1   def greet(name: str) -> str:",
                "2       \"\"\"Return the greeting for `name`.\"\"\"",
                "3 -     return f\"Hello, {name}!\"",
                "3 +     return f\"Good day, {name}!\"",
                "4   ",
                "5   ",
                "6   def greet_all(names: list[str]) -> list[str]:",
            ),
            diff.hunks.single().map { line ->
                val sign = mapOf(LineKind.SAME to " ", LineKind.ADDED to "+", LineKind.REMOVED to "-").getValue(line.kind)
                "${line.newNumber ?: line.oldNumber} $sign ${line.text}"
            },
        )
    }
}
