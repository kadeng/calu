package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.json.objOrEmpty
import io.github.kadeng.calu.json.str
import io.github.kadeng.calu.mobile.testing.FakeSessionLink
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.ui.closedText
import io.github.kadeng.calu.mobile.ui.diffSummary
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
import org.junit.Test

/**
 * The chat on what a real bridge answered: `sessions/tour.json` in the test resources is the
 * answer of `ide.attach` and of `session.history` for a scripted session of calu's test
 * server (`uitest/fake_server.py`, the scenario "tour" and then "stop"), recorded through
 * `calu ide` after every step of it was decided. `extensions/android/README.md`, "Building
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
