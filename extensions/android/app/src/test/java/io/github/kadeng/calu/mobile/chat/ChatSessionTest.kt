package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.mobile.rpc.RpcError
import io.github.kadeng.calu.mobile.testing.FakeSessionLink
import io.github.kadeng.calu.mobile.testing.jsonOf
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.testing.sessionEvent
import io.github.kadeng.calu.state.AssistantItem
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.Item
import io.github.kadeng.calu.state.MAIN
import io.github.kadeng.calu.state.UserItem
import io.github.kadeng.calu.state.ViewEvent
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonArray
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class ChatSessionTest {
    private val reported = mutableListOf<String>()

    /** A chat with the session "s1" on the test's virtual time. */
    private fun TestScope.chat() = ChatSession(
        session = session("s1"),
        scope = backgroundScope,
        compute = StandardTestDispatcher(testScheduler),
        publish = {},
        report = reported::add,
    )

    /** The session's event for a message of the user, with the sequence number [seq]. */
    private fun asked(text: String, seq: Int): ViewEvent = sessionEvent("user.input", seq, "text" to text)

    /** The session's event for a text of Claude, with the sequence number [seq] and the message id "m[seq]". */
    private fun said(text: String, seq: Int): ViewEvent =
        sessionEvent("assistant.text", seq, "text" to text, "message_id" to "m$seq")

    /** What the main transcript says, one text per user message and per text of Claude. */
    private fun ChatSession.texts(): List<String> = state.view.items[MAIN].orEmpty().mapNotNull(::textOf)

    private fun textOf(item: Item): String? = when (item) {
        is UserItem -> "user: ${item.text}"
        is AssistantItem -> "claude: ${item.text}"
        else -> null
    }

    /** The open escalation "e1" about a Bash command, in the form of an `escalation.request`'s params. */
    private fun waitingStep() = jsonOf(
        "escalation_id" to "e1",
        "tool_use_id" to "t1",
        "tool_name" to "Bash",
        "tool_input" to jsonOf("command" to "rm -rf build"),
        "reason" to "The command deletes files.",
    )

    @Test
    fun anAttachShowsWhatTheSessionHoldsAndFollowsWhatComesAfter() = runTest {
        val link = FakeSessionLink().apply {
            recorded += asked("Fix the bug", 1)
            recorded += said("Done.", 2)
        }
        val chat = chat()
        assertEquals(ChatPhase.Attaching, chat.state.phase)

        chat.follow(link)
        runCurrent()

        assertEquals(ChatPhase.Attached, chat.state.phase)
        assertEquals(listOf("s1" to 0), link.attached)
        assertEquals(listOf("user: Fix the bug", "claude: Done."), chat.texts())
        assertEquals("s1", chat.state.view.session.sessionId)
        // The earlier turns of the conversation are asked for once the session is attached.
        assertEquals(listOf("session.history"), link.calls.map { it.first })

        link.emit(said("One more thing.", 3))
        runCurrent()
        assertEquals(listOf("user: Fix the bug", "claude: Done.", "claude: One more thing."), chat.texts())
    }

    @Test
    fun aStepWaitsNoLongerOnceItsSessionHasEndedButStillAfterALostLink() = runTest {
        for ((cause, over) in listOf("unreachable" to true, "revoked" to false)) {
            val link = FakeSessionLink().apply { escalations += waitingStep() }
            val chat = chat()
            chat.follow(link)
            runCurrent()
            assertFalse(sessionOver(chat.state.view))
            assertEquals(1, stepsWaitingIn(chat.state.view, MAIN))
            link.emit(ViewEvent("ui.link", jsonOf("state" to "lost", "session_id" to "s1", "cause" to cause)))
            runCurrent()
            assertEquals(cause, over, sessionOver(chat.state.view))
            assertEquals(cause, if (over) 0 else 1, stepsWaitingIn(chat.state.view, MAIN))
        }
    }

    @Test
    fun anEventThatArrivesBeforeTheAttachIsAppliedIsNotLost() = runTest {
        val link = FakeSessionLink().apply { recorded += asked("Hello", 1) }
        // The session reports the answer while the attach's own answer travels to the app.
        link.whileAttaching = { link.emit(said("Hi.", 2)) }
        val chat = chat()

        chat.follow(link)
        runCurrent()

        assertEquals(listOf("user: Hello", "claude: Hi."), chat.texts())
        assertEquals(2, chat.state.view.lastSeq)
    }

    @Test
    fun anEventTheSnapshotCountedButTheReplayDidNotHoldIsShown() = runTest {
        // The session counted event 2 in its snapshot before it sent it: the bridge's replay
        // ends at 1 and the event arrives live, with a number that is not above the snapshot's.
        val link = FakeSessionLink().apply { recorded += asked("Hello", 1) }
        link.recordedAttach = jsonOf(
            "attached" to true,
            "session_id" to "s1",
            "complete" to true,
            "events" to JsonArray(listOf(jsonOf("method" to "user.input", "params" to asked("Hello", 1).params))),
            "snapshot" to jsonOf("state" to "running", "last_seq" to 2),
        )
        val chat = chat().apply { follow(link) }
        runCurrent()
        assertEquals(2, chat.state.view.lastSeq)

        link.emit(said("Hi.", 2))
        runCurrent()
        assertEquals(listOf("user: Hello", "claude: Hi."), chat.texts())
    }

    @Test
    fun anAttachDetachesFirstSoThatNothingOfAnEarlierAttachmentIsTakenForTheNewOne() = runTest {
        val link = FakeSessionLink().apply { recorded += asked("Hello", 1) }
        // The session attached before still sends an event while the detach is answered. It
        // belongs to that session. A chat that listened before it detached would take it.
        link.whileDetaching = {
            link.emit(said("From the session shown before.", 900))
            link.recorded.removeLast()
        }
        val chat = chat().apply { follow(link) }
        runCurrent()

        assertEquals(listOf("detach", "attach s1"), link.log)
        assertEquals(listOf("user: Hello"), chat.texts())
        assertEquals(1, chat.state.view.lastSeq)
    }

    @Test
    fun aSessionOlderThanItsEventBufferIsAttachedOnce() = runTest {
        // Every attach of such a session says that events are missing, and the bridge's
        // "attached" after it says so again. That is no reason to attach anew.
        val link = FakeSessionLink().apply {
            wrapped = true
            recorded += said("The newest the session still holds.", 7000)
        }
        val chat = chat().apply { follow(link) }
        runCurrent()

        assertEquals(listOf("s1" to 0), link.attached)
        assertEquals(ChatPhase.Attached, chat.state.phase)
        assertEquals(ChatStatus.Idle, chatStatus(chat.state))
        assertEquals(listOf("claude: The newest the session still holds."), chat.texts())
    }

    @Test
    fun aBridgeThatReconnectedToItsSessionWithAGapMakesTheChatAttachAnew() = runTest {
        val link = FakeSessionLink().apply { recorded += asked("Hello", 1) }
        val chat = chat().apply { follow(link) }
        runCurrent()

        link.emit(ViewEvent("ui.link", jsonOf("state" to "reconnecting", "session_id" to "s1", "message" to "…")))
        runCurrent()
        assertEquals(ChatStatus.Reconnecting, chatStatus(chat.state))
        // Meanwhile the session went on, and the bridge missed what it no longer holds.
        link.recorded += said("Much later.", 9000)
        link.emit(
            ViewEvent("ui.link", jsonOf("state" to "attached", "session_id" to "s1", "complete" to false, "message" to "…")),
        )
        runCurrent()

        assertEquals(listOf("s1" to 0, "s1" to 0), link.attached)
        assertEquals(listOf(false, true), link.automatic)
        assertEquals(ChatPhase.Attached, chat.state.phase)
        assertEquals(listOf("user: Hello", "claude: Much later."), chat.texts())

        // A reconnect without a gap continues the transcript where it was.
        link.emit(ViewEvent("ui.link", jsonOf("state" to "reconnecting", "session_id" to "s1", "message" to "…")))
        link.emit(ViewEvent("ui.link", jsonOf("state" to "attached", "session_id" to "s1", "complete" to true, "message" to "…")))
        runCurrent()
        assertEquals(2, link.attached.size)
        assertEquals(ChatStatus.Idle, chatStatus(chat.state))
    }

    @Test
    fun theLinkOfAnotherSessionSaysNothingAboutThisOne() = runTest {
        val link = FakeSessionLink()
        val chat = chat().apply { follow(link) }
        runCurrent()

        link.emit(ViewEvent("ui.link", jsonOf("state" to "lost", "session_id" to "another", "cause" to "revoked", "message" to "…")))
        runCurrent()
        assertEquals(ChatStatus.Idle, chatStatus(chat.state))

        link.emit(ViewEvent("ui.link", jsonOf("state" to "lost", "session_id" to "s1", "cause" to "revoked", "message" to "…")))
        runCurrent()
        assertEquals(ChatStatus.Lost, chatStatus(chat.state))
        assertFalse(takesInput(chat.state))
    }

    @Test
    fun aMessageIsWrittenIntoARunningTurnAndStartsATurnOtherwise() = runTest {
        val idle = FakeSessionLink()
        val working = FakeSessionLink().apply { sessionState = "running" }
        val first = chat().apply { follow(idle) }
        val second = chat().apply { follow(working) }
        runCurrent()

        first.send("next task")
        second.send("also this")
        first.send("   ")
        runCurrent()

        val sent = jsonOf("text" to "next task", "delivery" to "queued", "to" to "main")
        assertEquals(listOf("chat.send" to sent), idle.calls.filter { it.first == "chat.send" })
        assertEquals(
            listOf("chat.send" to jsonOf("text" to "also this", "delivery" to "inject", "to" to "main")),
            working.calls.filter { it.first == "chat.send" },
        )
        assertFalse(first.state.sending)
        assertNull(first.state.unsent)
    }

    @Test
    fun aMessageTheSessionRefusesComesBackForTheInput() = runTest {
        val link = FakeSessionLink()
        val chat = chat().apply { follow(link) }
        runCurrent()
        link.failure = RpcError(-32000, "the session is stopping")

        chat.send("please wait")
        runCurrent()

        assertEquals("please wait", chat.state.unsent)
        assertFalse(chat.state.sending)
        assertEquals(listOf("The message was not sent: the session is stopping"), reported)

        chat.takeUnsent()
        assertNull(chat.state.unsent)
    }

    @Test
    fun withoutAnAttachedSessionNothingIsSentAndTheUserIsTold() = runTest {
        val link = FakeSessionLink()
        val chat = chat().apply { follow(link) }
        runCurrent()
        chat.offline()

        chat.send("lost words")
        chat.interrupt()
        runCurrent()

        assertEquals(ChatPhase.Offline, chat.state.phase)
        assertEquals("lost words", chat.state.unsent)
        assertEquals(emptyList<String>(), link.calls.map { it.first }.filter { it != "session.history" })
        assertEquals(
            listOf(
                "The message was not sent: the session is not attached.",
                "The turn was not interrupted: the session is not attached.",
            ),
            reported,
        )
    }

    @Test
    fun aDecisionMarksTheCardAndReachesTheSessionWithItsNote() = runTest {
        val link = FakeSessionLink().apply { escalations += waitingStep() }
        val chat = chat().apply { follow(link) }
        runCurrent()
        assertEquals(EscalationStatus.OPEN, chat.state.view.escalations.getValue("e1").status)

        chat.decide("e1", allow = false, note = "keep the build folder")
        runCurrent()

        assertEquals(
            listOf(
                "escalation.decide" to
                    jsonOf("escalation_id" to "e1", "decision" to "deny", "note" to "keep the build folder"),
            ),
            link.calls.filter { it.first == "escalation.decide" },
        )
        assertEquals(true, chat.state.view.escalations.getValue("e1").pending)

        link.emit(sessionEvent("escalation.resolved", 1, "escalation_id" to "e1", "decision" to "deny", "note" to "keep the build folder"))
        runCurrent()
        val closed = chat.state.view.escalations.getValue("e1")
        assertEquals(EscalationStatus.DENY, closed.status)
        assertEquals(false, closed.pending)

        // A closed step takes no second decision.
        chat.decide("e1", allow = true, note = "")
        runCurrent()
        assertEquals(1, link.calls.count { it.first == "escalation.decide" })
    }

    @Test
    fun twoQuickTapsDecideOnce() = runTest {
        val link = FakeSessionLink().apply { escalations += waitingStep() }
        val chat = chat().apply { follow(link) }
        runCurrent()

        // The second tap comes before the first request is on its way, and before the screen
        // has drawn the card with its buttons off.
        chat.decide("e1", allow = true, note = "")
        chat.decide("e1", allow = false, note = "")
        runCurrent()

        assertEquals(
            listOf("escalation.decide" to jsonOf("escalation_id" to "e1", "decision" to "allow")),
            link.calls.filter { it.first == "escalation.decide" },
        )
    }

    @Test
    fun aDecisionThatCannotBeSentLeavesTheCardOpen() = runTest {
        val link = FakeSessionLink().apply { escalations += waitingStep() }
        val chat = chat().apply { follow(link) }
        runCurrent()
        link.failure = RpcError(-32000, "no such escalation")

        chat.decide("e1", allow = true, note = "")
        runCurrent()

        val card = chat.state.view.escalations.getValue("e1")
        assertEquals(EscalationStatus.OPEN, card.status)
        assertEquals(false, card.pending)
        assertEquals(listOf("The decision was not sent: no such escalation"), reported)
    }

    @Test
    fun anAnswerToClaudesQuestionIsSentAsTheAnswer() = runTest {
        val question = jsonOf(
            "escalation_id" to "q1",
            "tool_name" to "AskUserQuestion",
            "questions" to kotlinx.serialization.json.JsonArray(
                listOf(
                    jsonOf(
                        "question" to "Which colour?",
                        "header" to "Colour",
                        "options" to kotlinx.serialization.json.JsonArray(listOf(jsonOf("label" to "Blue", "description" to ""))),
                        "multiSelect" to false,
                    ),
                ),
            ),
        )
        val link = FakeSessionLink().apply { escalations += question }
        val chat = chat().apply { follow(link) }
        runCurrent()

        chat.answer("q1", "Blue")
        runCurrent()

        assertEquals(
            listOf("escalation.decide" to jsonOf("escalation_id" to "q1", "answer" to "Blue")),
            link.calls.filter { it.first == "escalation.decide" },
        )
        assertEquals("Blue", chat.state.view.escalations.getValue("q1").answer)
    }

    @Test
    fun afterALostConnectionTheChatContinuesBehindItsLastEvent() = runTest {
        val before = FakeSessionLink().apply {
            recorded += asked("Fix the bug", 1)
            recorded += said("Working on it.", 2)
        }
        val chat = chat().apply { follow(before) }
        runCurrent()
        chat.offline()
        assertEquals(ChatPhase.Offline, chat.state.phase)
        assertEquals(listOf("user: Fix the bug", "claude: Working on it."), chat.texts())

        val after = FakeSessionLink().apply {
            recorded += before.recorded
            recorded += said("Done.", 3)
        }
        chat.follow(after)
        runCurrent()

        assertEquals(listOf("s1" to 2), after.attached)
        assertEquals(listOf("user: Fix the bug", "claude: Working on it.", "claude: Done."), chat.texts())
        // The transcript was continued, so the earlier turns are not asked for again.
        assertEquals(emptyList<String>(), after.calls.map { it.first })
        // Events of the connection that ended no longer reach the chat.
        before.emit(said("A late word.", 4))
        runCurrent()
        assertEquals(3, chat.texts().size)
    }

    @Test
    fun missingEventsRebuildTheTranscript() = runTest {
        val before = FakeSessionLink().apply { recorded += asked("Fix the bug", 1) }
        val chat = chat().apply { follow(before) }
        runCurrent()
        chat.offline()

        // The session no longer holds what came directly after event 1.
        val after = FakeSessionLink().apply {
            complete = false
            recorded += said("Much later.", 40)
        }
        // While the first of the two attaches is answered, the session says one thing more.
        // The second attach replays it, so what the first attachment sent live is dropped.
        after.whileAttaching = {
            after.emit(said("And this.", 41))
            // And one thing more while the detach between the two attaches is answered. The
            // answer is there before the chat's listener had its turn with that event; the
            // chat waits for the listener before it drops what the first attachment sent.
            after.whileDetaching = { after.emit(said("And this too.", 42)) }
        }
        chat.follow(after)
        runCurrent()

        assertEquals(listOf("s1" to 1, "s1" to 0), after.attached)
        assertEquals(listOf("detach", "attach s1", "detach", "attach s1"), after.log)
        assertEquals(listOf("claude: Much later.", "claude: And this.", "claude: And this too."), chat.texts())
        assertEquals(listOf("session.history"), after.calls.map { it.first })
    }

    @Test
    fun aSessionTheServerContinuedReplacesTheTranscript() = runTest {
        val before = FakeSessionLink().apply { recorded += asked("Fix the bug", 1) }
        val chat = chat().apply { follow(before) }
        runCurrent()
        chat.offline()

        val after = FakeSessionLink().apply {
            continuedAs = "s2"
            recorded += asked("And now the tests", 1)
        }
        chat.follow(after)
        runCurrent()

        assertEquals("s2", chat.state.view.session.sessionId)
        assertEquals(listOf("user: And now the tests"), chat.texts())
    }

    @Test
    fun theDiffOfAnEditIsKeptForItsToolCall() = runTest {
        val link = FakeSessionLink().apply {
            recorded += sessionEvent("edit.diff", 1, "tool_use_id" to "t1", "path" to "a.py", "before" to "x = 1\n", "after" to "x = 2\n")
        }
        val chat = chat().apply { follow(link) }
        runCurrent()
        assertEquals(listOf(1 to 1), chat.state.diffs.getValue("t1").map { it.added to it.removed })

        // A command that changed two files reports each; a second report of a file replaces the first.
        link.emit(sessionEvent("edit.diff", 2, "tool_use_id" to "t2", "path" to "a.py", "before" to "", "after" to "one\n"))
        link.emit(sessionEvent("edit.diff", 3, "tool_use_id" to "t2", "path" to "b.py", "before" to "", "after" to "one\ntwo\n"))
        link.emit(sessionEvent("edit.diff", 4, "tool_use_id" to "t2", "path" to "a.py", "before" to "", "after" to "one\ntwo\nthree\n"))
        runCurrent()

        assertEquals(listOf("b.py" to 2, "a.py" to 3), chat.state.diffs.getValue("t2").map { it.path to it.added })
        assertEquals("a.py", chat.state.view.tools.getValue("t2").diffPath)
    }

    @Test
    fun anAttachTheBridgeRefusesSaysWhyAndCanBeTriedAgain() = runTest {
        val link = FakeSessionLink().apply { failure = RpcError(-32013, "No calu server runs on this machine.") }
        val chat = chat()

        chat.follow(link)
        runCurrent()
        assertEquals(ChatPhase.Failed("No calu server runs on this machine."), chat.state.phase)
        assertEquals(ChatStatus.Failed("No calu server runs on this machine."), chatStatus(chat.state))

        chat.follow(link)
        runCurrent()
        assertEquals(ChatPhase.Attached, chat.state.phase)
    }

    /** A chat with a session that the server is asked to start in `~/work/api`. */
    private fun TestScope.newChat(prompt: String): ChatSession {
        val start = NewSession("~/work/api", prompt)
        return ChatSession(
            session = placeholderFor(start),
            scope = backgroundScope,
            compute = StandardTestDispatcher(testScheduler),
            publish = {},
            report = reported::add,
            start = start,
        )
    }

    @Test
    fun aNewSessionIsStartedOnceAndAttachedLikeAnyOtherAfterwards() = runTest {
        val link = FakeSessionLink()
        val chat = newChat("Add a health check")
        assertEquals("~/work/api", chat.state.session.where)

        chat.follow(link)
        runCurrent()

        assertEquals(ChatPhase.Attached, chat.state.phase)
        assertEquals(listOf<Pair<String, String?>>("~/work/api" to "Add a health check"), link.started)
        assertEquals(emptyList<Pair<String, Int>>(), link.attached)
        assertEquals("started-1", chat.state.view.session.sessionId)
        assertEquals(listOf("user: Add a health check"), chat.texts())

        // After a lost connection the chat attaches the session it started; it starts no second one.
        chat.offline()
        val after = FakeSessionLink().apply { recorded += link.recorded }
        chat.follow(after, automatic = true)
        runCurrent()
        assertEquals(listOf("started-1" to 1), after.attached)
        assertEquals(emptyList<Pair<String, String?>>(), after.started)
    }

    @Test
    fun aBlankFirstMessageStartsASessionThatWaitsForOne() = runTest {
        val link = FakeSessionLink()
        val chat = newChat("   ")

        chat.follow(link)
        runCurrent()

        assertEquals(listOf<Pair<String, String?>>("~/work/api" to null), link.started)
        assertEquals(emptyList<String>(), chat.texts())
        assertTrue(takesInput(chat.state))
    }

    @Test
    fun aStartTheServerRefusesSaysWhyAndIsSentAgainOnlyWhenTheUserAsks() = runTest {
        val link = FakeSessionLink().apply {
            failure = RpcError(-32014, "the server did not start the session: /srv/api is not a directory on buildbox")
        }
        val chat = newChat("Add a health check")

        chat.follow(link)
        runCurrent()
        assertEquals(
            ChatPhase.Failed("the server did not start the session: /srv/api is not a directory on buildbox"),
            chat.state.phase,
        )
        assertEquals(1, link.started.size)

        // The app attaches by itself after a reconnect: that must not ask for the session again,
        // because the first request may have started it although its answer never arrived.
        chat.follow(link, automatic = true)
        runCurrent()
        assertEquals(1, link.started.size)
        assertEquals(
            ChatPhase.Failed(
                "The connection ended while the session was being started. It may run already: " +
                    "look at the session list, or try again here.",
            ),
            chat.state.phase,
        )

        chat.follow(link)
        runCurrent()
        assertEquals(2, link.started.size)
        assertEquals(ChatPhase.Attached, chat.state.phase)
    }

    @Test
    fun aChatClosedWhileTheServerStartsItsSessionTakesTheRequestBack() = runTest {
        val link = FakeSessionLink().apply { holdStart = CompletableDeferred() }
        val chat = newChat("Add a health check")
        chat.follow(link)
        runCurrent()
        assertEquals(listOf("detach", "start ~/work/api"), link.log)
        assertEquals(ChatPhase.Attaching, chat.state.phase)

        // The bridge answers no detach while it waits for the server, and the server would
        // start a session that nobody opens.
        chat.close()
        runCurrent()
        assertEquals(listOf("detach", "start ~/work/api", "cancel start", "detach"), link.log)
    }

    @Test
    fun afterAReconnectAnUnstartedSessionIsNotAskedForAgainAndARefusalStays() = runTest {
        // The request was on its way when the connection ended: it may have started the session.
        val first = FakeSessionLink().apply { holdStart = CompletableDeferred() }
        val waiting = newChat("Add a health check").apply { follow(first) }
        runCurrent()
        waiting.offline()
        val second = FakeSessionLink()
        waiting.reconnected(second) { false }
        runCurrent()
        assertEquals(ChatPhase.Failed(START_INTERRUPTED), waiting.state.phase)
        assertEquals(emptyList<String>(), second.log)

        // The server had refused the start before the connection ended: its reason stays.
        val refusing = FakeSessionLink().apply { failure = RpcError(-32014, "/srv/api is not a directory on buildbox") }
        val refused = newChat("Add a health check").apply { follow(refusing) }
        runCurrent()
        refused.offline()
        val third = FakeSessionLink()
        refused.reconnected(third) { false }
        runCurrent()
        assertEquals(ChatPhase.Failed("/srv/api is not a directory on buildbox"), refused.state.phase)
        assertEquals(emptyList<String>(), third.log)

        // "Try again" is the user's request.
        refused.follow(third)
        runCurrent()
        assertEquals(listOf("detach", "start ~/work/api"), third.log)
        assertEquals(ChatPhase.Attached, refused.state.phase)
    }

    @Test
    fun aLinkTheServerLostStaysLostWithItsCauseAfterAReconnect() = runTest {
        val first = FakeSessionLink()
        val chat = chat().apply { follow(first) }
        runCurrent()
        first.emit(ViewEvent("ui.link", jsonOf("state" to "lost", "session_id" to "s1", "cause" to "revoked", "message" to "…")))
        runCurrent()
        assertEquals(ChatStatus.Lost, chatStatus(chat.state))
        chat.offline()

        // The session runs; the chat still says what happened and leaves the attach to the user.
        val second = FakeSessionLink()
        chat.reconnected(second) { true }
        runCurrent()
        assertEquals(ChatStatus.Lost, chatStatus(chat.state))
        assertEquals(emptyList<String>(), second.log)
    }

    @Test
    fun closingDetachesTheSessionAndTheClosedChatSaysNothingMore() = runTest {
        val link = FakeSessionLink()
        val chat = chat().apply { follow(link) }
        runCurrent()
        assertEquals(listOf("detach", "attach s1"), link.log)
        // A request is on its way when the chat is closed, and the bridge refuses it.
        link.failure = RpcError(-32015, "no session is attached")
        chat.send("too late")

        chat.close()
        runCurrent()
        assertEquals(listOf("detach", "attach s1", "detach"), link.log)
        // Its failure belongs to a screen that is gone.
        assertEquals(emptyList<String>(), reported)

        link.emit(said("Nobody listens.", 1))
        chat.follow(link)
        runCurrent()
        assertEquals(emptyList<String>(), chat.texts())
        assertEquals(1, link.attached.size)
    }

    @Test
    fun afterAReconnectOnlyASessionThatStillRunsIsAttachedByItself() = runTest {
        val first = FakeSessionLink().apply { recorded += asked("Fix the bug", 1) }
        val chat = chat().apply { follow(first) }
        runCurrent()
        chat.offline()

        // The session ended while the phone was away: attaching it would make the server
        // continue it, and nobody asked for that.
        val second = FakeSessionLink().apply { recorded += first.recorded }
        chat.reconnected(second) { false }
        runCurrent()
        assertEquals(emptyList<Pair<String, Int>>(), second.attached)
        assertEquals(ChatStatus.Ended, chatStatus(chat.state))
        assertEquals(listOf("user: Fix the bug"), chat.texts())
        assertFalse(takesInput(chat.state))

        // "Continue" is the user's own request.
        chat.follow(second)
        runCurrent()
        assertEquals(listOf("s1" to 1), second.attached)
        assertEquals(listOf(false), second.automatic)
        assertEquals(ChatStatus.Idle, chatStatus(chat.state))

        // A session that runs is attached again, and the bridge is told that nobody asked.
        chat.offline()
        val third = FakeSessionLink().apply { recorded += first.recorded }
        chat.reconnected(third) { it == "s1" }
        runCurrent()
        assertEquals(listOf("s1" to 1), third.attached)
        assertEquals(listOf(true), third.automatic)
    }

    @Test
    fun aSessionThatEndedInTheChatIsNotAttachedAgainByAReconnect() = runTest {
        val first = FakeSessionLink()
        val chat = chat().apply { follow(first) }
        runCurrent()
        first.emit(sessionEvent("session.state", 1, "state" to "stopped"))
        runCurrent()
        chat.offline()

        // The list may still name the session as running; the chat saw it stop.
        val second = FakeSessionLink()
        chat.reconnected(second) { true }
        runCurrent()

        assertEquals(emptyList<Pair<String, Int>>(), second.attached)
        assertEquals(ChatStatus.Ended, chatStatus(chat.state))
    }

    @Test
    fun theStatusLineFollowsTheSession() = runTest {
        val link = FakeSessionLink()
        val chat = chat()
        assertEquals(ChatStatus.Opening, chatStatus(chat.state))
        chat.follow(link)
        runCurrent()
        assertEquals(ChatStatus.Idle, chatStatus(chat.state))
        assertTrue(takesInput(chat.state))

        link.emit(sessionEvent("session.state", 1, "state" to "running"))
        runCurrent()
        assertEquals(ChatStatus.Working, chatStatus(chat.state))
        assertTrue(isWorking(chat.state.view))

        link.emit(sessionEvent("escalation.request", 2, "escalation_id" to "e1", "tool_name" to "Bash", "reason" to "asks"))
        runCurrent()
        assertEquals(ChatStatus.WaitsForYou, chatStatus(chat.state))

        link.emit(sessionEvent("session.state", 3, "state" to "stopped"))
        runCurrent()
        assertEquals(ChatStatus.Ended, chatStatus(chat.state))
        assertFalse(takesInput(chat.state))

        chat.offline()
        assertEquals(ChatStatus.Offline, chatStatus(chat.state))
    }

    @Test
    fun rowsAreBuiltOnceAndAgainOnlyForWhatChanged() = runTest {
        val link = FakeSessionLink().apply {
            recorded += asked("Run the tests", 1)
            recorded += sessionEvent("tool.use", 2, "tool_use_id" to "t1", "name" to "Bash", "input" to jsonOf("command" to "pytest"))
        }
        val chat = chat().apply { follow(link) }
        runCurrent()
        val rows = TranscriptRows()
        val first = rows.of(chat.state.view, MAIN)
        assertEquals(listOf("You", "Bash"), first.map { it.row.title })
        assertEquals("", first[1].row.chip)

        link.emit(sessionEvent("check.result", 3, "tool_use_id" to "t1", "tool_name" to "Bash", "route" to "command", "decision" to "ALLOW"))
        runCurrent()
        val second = rows.of(chat.state.view, MAIN)

        assertSame(first[0], second[0])
        assertEquals("ALLOW", second[1].row.chip)
        assertEquals(TranscriptRows().of(chat.state.view, MAIN), second)
    }
}
