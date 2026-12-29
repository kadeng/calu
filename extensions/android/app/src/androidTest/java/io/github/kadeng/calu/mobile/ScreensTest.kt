package io.github.kadeng.calu.mobile

import android.content.ClipboardManager
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertContentDescriptionEquals
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.assertIsNotSelected
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performImeAction
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextReplacement
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.swipeDown
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.review.CommitInfo
import io.github.kadeng.calu.mobile.rpc.RpcError
import io.github.kadeng.calu.mobile.ssh.KeyVault
import io.github.kadeng.calu.mobile.ssh.SshIdentity
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.testing.jsonOf
import io.github.kadeng.calu.mobile.testing.question
import io.github.kadeng.calu.mobile.testing.reviewFile
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.testing.sessionEvent
import io.github.kadeng.calu.mobile.ui.CaluScreen
import io.github.kadeng.calu.mobile.ui.Tags
import io.github.kadeng.calu.state.ViewEvent
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.serialization.json.JsonArray
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

private const val HOST_KEY = "SHA256:Zm9yIHRoZSB0ZXN0cyBvZiB0aGUgc2NyZWVucw"

/**
 * The test runs the app's screens on a device against a scripted server. The controller and
 * the Compose screens are the real ones. [FakeHerd] takes the place of the SSH connection.
 */
@RunWith(AndroidJUnit4::class)
class ScreensTest {
    @get:Rule
    val compose = createComposeRule()

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val settings = MemorySettings()
    private val vault = FakeVault()
    private val notifier = RecordingNotifier()

    @After
    fun endTheController() {
        scope.cancel()
    }

    /** Show the app with a controller that hands out [herds], one per connection. */
    private fun show(vararg herds: FakeHerd): Controller {
        val controller = Controller(settings, vault, FakeConnector(HOST_KEY, *herds), notifier, scope)
        compose.setContent { CaluScreen(controller) }
        return controller
    }

    /** Show the app online on [herd]: the server is entered and its host key trusted already. */
    private fun online(herd: FakeHerd, vararg later: FakeHerd): Controller {
        settings.connection = ConnectionSettings("buildbox", 22, "kai")
        settings.trustHostKey("buildbox", 22, HOST_KEY)
        val controller = show(herd, *later)
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()
        compose.await(Tags.TAB_WAITING)
        return controller
    }

    /** Wait until a node with [tag] exists. */
    private fun ComposeContentTestRule.await(tag: String) =
        waitUntil(5_000) { onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty() }

    /** Wait until a node with [text] in it exists. */
    private fun ComposeContentTestRule.awaitText(text: String) =
        waitUntil(5_000) { onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty() }

    /** Wait until no node with [tag] exists. */
    private fun ComposeContentTestRule.awaitGone(tag: String) =
        waitUntil(5_000) { onAllNodesWithTag(tag).fetchSemanticsNodes().isEmpty() }

    /**
     * The public key is on the screen, and the copy button puts it on the device's clipboard.
     * The test replaces the clipboard's content and reads it back. If the clipboard holds
     * another text than the key, the failure message shows that text.
     */
    @Test
    fun thePublicKeyIsShownAndCopied() {
        val controller = show()
        compose.awaitText("ecdsa-sha2-nistp256 ")
        val line = controller.state.value.publicKey
        compose.onNodeWithTag(Tags.PUBLIC_KEY).performScrollTo().assertTextEquals(line)

        compose.onNodeWithTag(Tags.COPY_KEY).performScrollTo().performClick()
        compose.waitForIdle()
        val clipboard = InstrumentationRegistry.getInstrumentation().targetContext
            .getSystemService(ClipboardManager::class.java)
        // Android lets an app read the clipboard only while its window has the focus, which
        // it gets a moment after the start.
        var copied: String? = null
        compose.waitUntil(5_000) {
            compose.runOnUiThread { copied = clipboard.primaryClip?.getItemAt(0)?.text?.toString() }
            copied != null
        }
        assertEquals(line, copied)
        assertTrue(line.endsWith(" calu-android"))
    }

    @Test
    fun aNewKeyIsMadeOnlyAfterTheQuestion() {
        val controller = show()
        compose.awaitText("ecdsa-sha2-nistp256 ")
        val before = controller.state.value.publicKey

        compose.onNodeWithTag(Tags.REGENERATE_KEY).performScrollTo().performClick()
        compose.onNodeWithText("Create a new key?").assertIsDisplayed()
        compose.onNodeWithTag(Tags.CANCEL).performClick()
        compose.waitForIdle()
        assertEquals(before, controller.state.value.publicKey)
        assertEquals(1, vault.created)

        compose.onNodeWithTag(Tags.REGENERATE_KEY).performClick()
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.waitUntil(5_000) { controller.state.value.publicKey != before }
        assertNotEquals(before, controller.state.value.publicKey)
        compose.onNodeWithTag(Tags.PUBLIC_KEY).assertTextEquals(controller.state.value.publicKey)
    }

    @Test
    fun connectNeedsAServerAndAUser() {
        show(FakeHerd())
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().assertIsNotEnabled()
        compose.type(compose.onNodeWithTag(Tags.HOST), "buildbox")
        compose.onNodeWithTag(Tags.CONNECT).assertIsNotEnabled()
        compose.type(compose.onNodeWithTag(Tags.USER), "kai")
        compose.onNodeWithTag(Tags.CONNECT).assertIsEnabled()
        compose.onNodeWithTag(Tags.PORT).performTextReplacement("0")
        compose.onNodeWithTag(Tags.CONNECT).assertIsNotEnabled()
    }

    @Test
    fun theFirstConnectionAsksForTheHostKeyAndThePassword() {
        val herd = FakeHerd(password = "user-pw").apply { open.add(escalation(1, about = "git push origin main")) }
        val controller = show(herd)
        compose.type(compose.onNodeWithTag(Tags.HOST), "buildbox")
        compose.type(compose.onNodeWithTag(Tags.USER), "kai")
        compose.onNodeWithTag(Tags.PORT).performTextReplacement("2222")
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()

        compose.await(Tags.FINGERPRINT)
        compose.onNodeWithText("Trust this server?").assertIsDisplayed()
        compose.onNodeWithTag(Tags.FINGERPRINT).assertTextEquals(HOST_KEY)
        assertNull(settings.trustedHostKey("buildbox", 2222))
        compose.onNodeWithTag(Tags.CONFIRM).performClick()

        compose.await(Tags.PASSWORD)
        compose.onNodeWithTag(Tags.PASSWORD).assertIsFocused()
        compose.onNodeWithTag(Tags.CONFIRM).assertIsNotEnabled()
        compose.type(compose.onNodeWithTag(Tags.PASSWORD), "guess")
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.awaitText("The server did not accept this password.")

        compose.type(compose.onNodeWithTag(Tags.PASSWORD), "user-pw")
        // The text is a part of the switch, and the keyboard's done key confirms.
        compose.onNodeWithText("Remember on this phone", substring = true).performClick()
        compose.onNodeWithTag(Tags.PASSWORD).performImeAction()

        compose.await(Tags.escalation(1))
        compose.onNodeWithText("git push origin main").assertIsDisplayed()
        assertEquals(ConnectionSettings("buildbox", 2222, "kai", "calu"), settings.connection)
        assertEquals(HOST_KEY, settings.trustedHostKey("buildbox", 2222))
        assertEquals("user-pw", settings.password)
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
    }

    @Test
    fun cancelAtTheHostKeyQuestionTrustsNothing() {
        val controller = show(FakeHerd())
        compose.type(compose.onNodeWithTag(Tags.HOST), "buildbox")
        compose.type(compose.onNodeWithTag(Tags.USER), "kai")
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()
        compose.await(Tags.FINGERPRINT)
        compose.onNodeWithTag(Tags.CANCEL).performClick()
        compose.awaitGone(Tags.FINGERPRINT)
        assertNull(settings.trustedHostKey("buildbox", 22))
        assertEquals(Link.Offline, controller.state.value.link)
        compose.onNodeWithTag(Tags.CONNECT).assertIsEnabled()
    }

    @Test
    fun aFailedConnectionShowsItsReason() {
        settings.connection = ConnectionSettings("buildbox", 22, "kai")
        val controller = Controller(
            settings,
            vault,
            FakeConnector(HOST_KEY).apply { failure = java.io.IOException("No route to host") },
            notifier,
            scope,
        )
        compose.setContent { CaluScreen(controller) }
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()
        compose.await(Tags.LINK_STATUS)
        compose.onNodeWithTag(Tags.LINK_STATUS).assertTextEquals("No route to host")
        compose.onNodeWithTag(Tags.CONNECT).assertIsEnabled()
    }

    @Test
    fun aStepIsAllowedWithANote() {
        val herd = FakeHerd().apply {
            open.add(escalation(1, about = "git push origin main", reason = "The command publishes commits."))
            open.add(escalation(2, about = "rm -rf build"))
        }
        online(herd)
        compose.onNodeWithTag(Tags.escalation(1)).performClick()

        compose.onNodeWithText("The command publishes commits.").assertIsDisplayed()
        compose.onNodeWithTag(Tags.STEP).assertIsDisplayed()
        compose.type(compose.onNodeWithTag(Tags.NOTE), "only this once")
        compose.onNodeWithTag(Tags.ALLOW).performClick()

        // The view closes when the step waits no longer; the list has the other one.
        compose.await(Tags.escalation(2))
        compose.onAllNodesWithTag(Tags.escalation(1)).assertCountEquals(0)
        assertEquals(listOf(Triple(1, Decision.ALLOW, "only this once")), herd.resolved)
    }

    @Test
    fun aStepIsDeniedAndTheListIsEmptyAfterwards() {
        val herd = FakeHerd().apply { open.add(escalation(7)) }
        online(herd)
        compose.onNodeWithTag(Tags.escalation(7)).performClick()
        compose.onNodeWithTag(Tags.DENY).performClick()

        compose.awaitText("Nothing waits for you.")
        assertEquals(listOf(Triple(7, Decision.DENY, "")), herd.resolved)
    }

    @Test
    fun backLeavesAStepUndecided() {
        val herd = FakeHerd().apply { open.add(escalation(7)) }
        online(herd)
        compose.onNodeWithTag(Tags.escalation(7)).performClick()
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.escalation(7)).assertIsDisplayed()
        assertTrue(herd.resolved.isEmpty())
    }

    @Test
    fun aStepWithoutItsSessionCanOnlyBeDismissed() {
        val herd = FakeHerd().apply { open.add(escalation(3, unanswerable = true)) }
        online(herd)
        compose.onNodeWithText("The session is gone.").assertIsDisplayed()
        compose.onNodeWithTag(Tags.escalation(3)).performClick()

        compose.onAllNodesWithTag(Tags.ALLOW).assertCountEquals(0)
        compose.onAllNodesWithTag(Tags.DENY).assertCountEquals(0)
        compose.onNodeWithTag(Tags.DISMISS).performClick()
        compose.awaitText("Nothing waits for you.")
        assertEquals(listOf(Triple(3, Decision.CANCEL, "")), herd.resolved)
    }

    @Test
    fun newStepAppearsAndADecisionElsewhereIsSaidAndKeepsTheNote() {
        val herd = FakeHerd()
        online(herd)
        compose.onNodeWithText("Nothing waits for you.").assertIsDisplayed()

        compose.runOnUiThread { herd.add(escalation(5, about = "./deploy.sh production")) }
        compose.await(Tags.escalation(5))
        // The tab says how many steps wait.
        compose.onNodeWithTag(Tags.TAB_WAITING).assertContentDescriptionEquals("Waiting, 1 step")

        compose.onNodeWithTag(Tags.escalation(5)).performClick()
        compose.type(compose.onNodeWithTag(Tags.NOTE), "only on Monday")
        compose.runOnUiThread { herd.remove(5) }
        compose.await(Tags.STEP_GONE)
        compose.onNodeWithTag(Tags.STEP_GONE).assertIsDisplayed()
        compose.onNodeWithTag(Tags.NOTE).assertTextContains("only on Monday")
        compose.onNodeWithTag(Tags.ALLOW).assertIsNotEnabled()
        compose.onNodeWithTag(Tags.DENY).assertIsNotEnabled()
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.awaitText("Nothing waits for you.")
        assertTrue(herd.resolved.isEmpty())
    }

    @Test
    fun aQuestionIsAnsweredFromTheListWithItsOptions() {
        val questions = listOf(question("Which greeting?", "Hello", "Good day"), question("Which checks?", "lint", "types", multiSelect = true))
        val herd = FakeHerd().apply {
            open.add(escalation(1, about = "Which greeting?", rendered = "Judge it by its name and input", questions = questions))
            open.add(escalation(2))
        }
        online(herd)
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.await(Tags.ANSWER)
        // Nothing is chosen, so nothing can be sent; and there is nothing to allow.
        compose.onNodeWithTag(Tags.ANSWER).performScrollTo().assertIsNotEnabled()
        compose.onAllNodesWithTag(Tags.ALLOW).assertCountEquals(0)
        compose.onAllNodesWithTag(Tags.DENY).assertCountEquals(0)
        compose.onAllNodesWithText("Judge it by its name", substring = true).assertCountEquals(0)

        compose.onNodeWithTag(Tags.option("Hello")).performScrollTo().performClick()
        compose.onNodeWithTag(Tags.option("Good day")).performScrollTo().performClick()
        compose.onNodeWithTag(Tags.option("types")).performScrollTo().performClick()
        // Back keeps what was chosen.
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.await(Tags.ANSWER)
        compose.onNodeWithTag(Tags.option("lint")).performScrollTo().performClick()
        compose.onNodeWithTag(Tags.ANSWER).performScrollTo().performClick()
        compose.await(Tags.escalation(2))
        assertEquals(
            listOf(Triple(1, Decision.ANSWER, "Which greeting?: Good day\nWhich checks?: types, lint")),
            herd.resolved,
        )
    }

    @Test
    fun aQuestionWhoseSessionIsGoneCanStillBeRead() {
        val questions = listOf(question("Which greeting?", "Hello", "Good day"), question("Which checks?", "lint"))
        online(FakeHerd().apply { open.add(escalation(1, unanswerable = true, questions = questions)) })
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.await(Tags.DISMISS)
        for (text in listOf("Which greeting?", "Which checks?")) compose.onNodeWithText(text).assertIsDisplayed()
        compose.onAllNodesWithTag(Tags.ANSWER).assertCountEquals(0)
    }

    @Test
    fun aCommentThatIsBeingWrittenIsThereAfterALookAtAStep() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            review!!.commits += CommitInfo("1a2b3c4d", "Count the jobs", "Ada", System.currentTimeMillis() / 1000 - 7200)
            review!!.changes["1a2b3c4d"] = listOf(reviewFile("app/jobs.py", "return 1\n", "return 2\n"))
        }
        val controller = online(herd)
        openChat()
        compose.await(Tags.OPEN_REVIEW)
        compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
        compose.await(Tags.commit("1a2b3c4d"))
        compose.onNodeWithTag(Tags.commit("1a2b3c4d")).performClick()
        compose.await(Tags.REVIEW_DIFFS)
        compose.onNodeWithText("1 + return 2", useUnmergedTree = true).performClick()
        compose.type(compose.onNodeWithTag(Tags.COMMENT_TEXT), "Why 2?")

        // As a tap on its notification does.
        compose.runOnUiThread { herd.add(escalation(7)) }
        compose.waitUntil(5_000) { controller.state.value.waiting.any { it.id == 7 } }
        compose.runOnUiThread { controller.openStep(7) }
        compose.await(Tags.ALLOW)
        compose.runOnUiThread { controller.closeStep() }
        compose.await(Tags.COMMENT_TEXT)
        compose.onNodeWithTag(Tags.COMMENT_TEXT).assertTextContains("Why 2?")
    }

    @Test
    fun theCommandAndTheButtonsAreOnScreenWhileTheNoteIsWritten() {
        val herd = FakeHerd().apply { open.add(escalation(1, about = "git push origin main")) }
        online(herd)
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.onNodeWithTag(Tags.NOTE).performClick()
        compose.awaitKeyboard()
        compose.type(compose.onNodeWithTag(Tags.NOTE), "only this once")
        compose.onNodeWithTag(Tags.STEP).assertIsDisplayed()
        compose.onNodeWithTag(Tags.NOTE).assertIsDisplayed()
        compose.onNodeWithTag(Tags.ALLOW).assertIsDisplayed()
    }

    @Test
    fun aMessageAndANoteAreThereAgainAfterBackAndGoneOnceSent() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            allSessions.add(session("b"))
            open.add(escalation(1))
            open.add(escalation(2))
        }
        online(herd)
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.type(compose.onNodeWithTag(Tags.NOTE), "not on a Friday")
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.escalation(2)).performClick()
        compose.onNodeWithTag(Tags.NOTE).assert(!hasText("not on a Friday"))
        compose.onNodeWithTag(Tags.BACK).performClick()

        openChat()
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "half a thought")
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.session("b"))
        compose.onNodeWithTag(Tags.session("b")).performClick()
        compose.await(Tags.CHAT_INPUT)
        compose.onNodeWithTag(Tags.CHAT_INPUT).assert(!hasText("half a thought"))
        compose.onNodeWithTag(Tags.BACK).performClick()
        openChat()
        compose.onNodeWithTag(Tags.CHAT_INPUT).assertTextContains("half a thought")
        compose.onNodeWithTag(Tags.CHAT_SEND).performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "chat.send" } }
        compose.onNodeWithTag(Tags.BACK).performClick()
        openChat()
        compose.onNodeWithTag(Tags.CHAT_INPUT).assert(!hasText("half a thought"))
        compose.onNodeWithTag(Tags.BACK).performClick()

        compose.onNodeWithTag(Tags.TAB_WAITING).performClick()
        compose.await(Tags.escalation(1))
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.onNodeWithTag(Tags.NOTE).assertTextContains("not on a Friday")
        compose.onNodeWithTag(Tags.DENY).performClick()
        compose.awaitGone(Tags.STEP_VIEW)
        assertEquals(listOf(Triple(1, Decision.DENY, "not on a Friday")), herd.resolved)
    }

    @Test
    fun aMessageSentFromFurtherUpBringsTheChatToItsEnd() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a"))
            chat.recorded += (1..60).map { sessionEvent("assistant.text", it, "text" to "Part $it.", "message_id" to "m$it") }
        }
        online(herd)
        openChat()
        compose.awaitText("Part 60.")
        repeat(3) { compose.onNodeWithTag(Tags.TRANSCRIPT).performTouchInput { swipeDown() } }
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "Go on")
        compose.onAllNodesWithText("Part 60.").assertCountEquals(0)
        compose.onNodeWithTag(Tags.CHAT_SEND).performClick()
        compose.awaitText("Part 60.")
        // It follows from there.
        herd.chat.emit(sessionEvent("user.input", 61, "text" to "Go on"))
        compose.await(Tags.USER_MESSAGE)
        compose.onNodeWithTag(Tags.USER_MESSAGE).assertIsDisplayed()
    }

    @Test
    fun anOpenStepOfAnEndedSessionSaysThatItNoLongerWaits() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            chat.sessionState = "escalated"
            chat.escalations += jsonOf("escalation_id" to "e1", "tool_name" to "Bash", "tool_input" to jsonOf("command" to "ls"), "reason" to "why")
        }
        online(herd)
        openChat()
        compose.await(Tags.ESCALATION_CARD)
        // The bridge finds nobody at the session's address any more, e.g. after the server was started again.
        herd.chat.emit(ViewEvent("ui.link", jsonOf("state" to "lost", "session_id" to "a", "cause" to "unreachable")))
        compose.awaitGone(Tags.ESCALATION_CARD)
        compose.onNodeWithTag(Tags.ESCALATION_CLOSED).assertTextEquals("This step no longer waits: its session has ended.")
    }

    @Test
    fun theChangesSayThatAStepWaitsAndShowIt() {
        val herd = FakeHerd().apply { holdsAnEdit() }
        online(herd)
        openChat()
        compose.await(Tags.OPEN_REVIEW)
        compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
        compose.await(Tags.COMMITS)
        compose.onAllNodesWithTag(Tags.WAITING_LINE).assertCountEquals(0)
        compose.runOnUiThread { herd.add(escalation(1, about = "./deploy.sh")) }
        compose.awaitText("1 step waits for you.")
        compose.onNodeWithTag(Tags.SHOW_WAITING).performClick()
        compose.await(Tags.STEP_VIEW)
        compose.onNodeWithTag(Tags.ALLOW).performScrollTo().performClick()
        compose.await(Tags.COMMITS)
        compose.awaitGone(Tags.WAITING_LINE)
    }

    @Test
    fun anEndedSessionShowsItsHistoryAndIsContinuedInAChat() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a", name = "release", openEscalations = 2))
            allSessions.add(session("b", where = "buildbox:/home/kai/old", endedAt = "2026-12-03T09:30:00+00:00"))
            turns["b"] = (1..60).map {
                Turn(it, "## Turn $it\n\nThe user asked for step **$it**.\n\n```\nmake test-$it\n```", "")
            }
            // The server continues the ended session as a new one.
            chat.continuedAs = "c"
        }
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.session("a"))
        compose.onNodeWithText("release").assertIsDisplayed()
        compose.onAllNodesWithTag(Tags.session("b")).assertCountEquals(0)

        compose.onNodeWithTag(Tags.SHOW_ENDED).performClick()
        compose.await(Tags.session("b"))
        compose.onNodeWithText("old").assertIsDisplayed()

        compose.onNodeWithTag(Tags.session("b")).performClick()
        compose.await(Tags.HISTORY)
        compose.onNodeWithText("The newest 50 of 60 turns.").assertIsDisplayed()
        compose.onNodeWithText("Turn 11", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithTag(Tags.MORE_HISTORY).performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.MORE_HISTORY).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Turn 1", useUnmergedTree = true).assertIsDisplayed()
        // Reading the history attaches nothing: only "Continue" asks the server for a session.
        assertEquals(emptyList<Pair<String, Int>>(), herd.chat.attached)

        compose.onNodeWithTag(Tags.CONTINUE_CHAT).performClick()
        compose.await(Tags.CHAT_INPUT)
        assertEquals(listOf("b" to 0), herd.chat.attached)
        assertEquals(listOf(false), herd.chat.automatic)

        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.session("a"))
        compose.onAllNodesWithTag(Tags.HISTORY).assertCountEquals(0)
    }

    /**
     * Add the running session "a", named "release", to the server's list, and record the events
     * of a short conversation: a request, an edit the checkers allowed, and the answer.
     */
    private fun FakeHerd.holdsAnEdit() {
        allSessions.add(session("a", name = "release"))
        chat.recorded += listOf(
            sessionEvent("user.input", 1, "text" to "Rename the flag"),
            sessionEvent("assistant.text", 2, "text" to "I will **rename** it.", "message_id" to "m1"),
            sessionEvent(
                "tool.use", 3,
                "tool_use_id" to "t1", "name" to "Edit", "input" to jsonOf("file_path" to "/home/kai/project/app.py"),
            ),
            sessionEvent(
                "edit.diff", 4,
                "tool_use_id" to "t1", "path" to "app.py",
                "before" to "import sys\ndebug = True\nprint(debug)\n",
                "after" to "import sys\nverbose = True\nprint(debug)\n",
            ),
            sessionEvent(
                "check.result", 5,
                "tool_use_id" to "t1", "tool_name" to "Edit", "route" to "edit", "decision" to "ALLOW",
                "reason" to "The edit renames one variable.",
            ),
            sessionEvent("tool.result", 6, "tool_use_id" to "t1", "content" to "The file was updated."),
            sessionEvent("assistant.text", 7, "text" to "Renamed.", "message_id" to "m2"),
            sessionEvent("turn.result", 8, "subtype" to "success"),
        )
    }

    /** Open the chat with the session "a" from the session list. */
    private fun openChat() {
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.session("a"))
        compose.onNodeWithTag(Tags.session("a")).performClick()
        compose.await(Tags.CHAT_INPUT)
    }

    @Test
    fun theChangesOfACommitAreReviewedAndACommentOnALineGoesIntoTheChat() {
        val jobs = reviewFile("app/jobs.py", "def run():\n    return 1\n", "def run():\n    return 2\n")
        val notes = reviewFile("notes.txt", null, "remember\n" + "a long line ".repeat(30) + "\n")
        val herd = FakeHerd().apply {
            holdsAnEdit()
            review!!.commits += CommitInfo("1a2b3c4d", "Count the jobs", "Ada", System.currentTimeMillis() / 1000 - 7200)
            review!!.changes["1a2b3c4d"] = listOf(jobs, notes)
        }
        online(herd)
        openChat()
        compose.await(Tags.OPEN_REVIEW)
        compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
        compose.await(Tags.COMMITS)

        // Nothing is uncommitted, so that row opens nothing; the commit does.
        compose.onNodeWithTag(Tags.UNCOMMITTED).assertIsNotEnabled()
        compose.onNodeWithText("1a2b3c4 · Ada · 2 h ago", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithTag(Tags.commit("1a2b3c4d")).performClick()
        compose.await(Tags.REVIEW_DIFFS)

        // Both files are on one page, one below the other, with their removed and added lines.
        compose.onNodeWithText("2 files +3 −1").assertIsDisplayed()
        compose.onNodeWithText("app/jobs.py").assertIsDisplayed()
        compose.onNodeWithText("notes.txt").assertIsDisplayed()
        compose.onNodeWithText("2 −     return 1", useUnmergedTree = true).assertIsDisplayed()

        // A tap on a line opens the comment. It stays open with its text when sending fails.
        compose.onNodeWithText("2 +     return 2", useUnmergedTree = true).performClick()
        compose.onNodeWithText("app/jobs.py, line 2").assertIsDisplayed()
        compose.onNodeWithTag(Tags.CONFIRM).assertIsNotEnabled()
        compose.type(compose.onNodeWithTag(Tags.COMMENT_TEXT), "Why 2?")
        herd.review!!.failure = RpcError(-32015, "no session is attached")
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.awaitText("no session is attached")
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.await(Tags.SENT_COMMENT)
        compose.onNodeWithText("You: Why 2?").assertIsDisplayed()
        val sent = herd.review!!.comments.single()
        assertEquals(listOf("1a2b3c4d", "app/jobs.py", "Why 2?"), listOf(sent.commit, sent.path, sent.text))
        assertEquals(2, sent.line.newNumber)

        // Back leads to the list, and from there to the chat.
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.COMMITS)
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.CHAT_INPUT)
    }

    @Test
    fun theUncommittedChangesOfTheAgentAreReadAgainOnReload() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            review!!.uncommitted = listOf(reviewFile("a.py", null, "one\n"))
        }
        online(herd)
        openChat()
        compose.await(Tags.OPEN_REVIEW)
        compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
        compose.awaitText("1 file")
        compose.onNodeWithTag(Tags.UNCOMMITTED).performClick()
        compose.awaitText("1 + one")
        herd.review!!.uncommitted = listOf(reviewFile("a.py", null, "one\ntwo\n"))
        compose.onNodeWithTag(Tags.REVIEW_RELOAD).performClick()
        compose.awaitText("2 + two")
    }

    @Test
    fun aServerWithoutTheReviewOffersNone() {
        online(FakeHerd().apply { holdsAnEdit(); review = null })
        openChat()
        compose.awaitText("Renamed.")
        compose.onAllNodesWithTag(Tags.OPEN_REVIEW).assertCountEquals(0)
    }

    @Test
    fun aChatShowsTheConversationWithTheDiffOfAnEdit() {
        val herd = FakeHerd().apply { holdsAnEdit() }
        online(herd)
        openChat()

        compose.awaitText("Renamed.")
        compose.onNodeWithTag(Tags.USER_MESSAGE).assertTextEquals("Rename the flag")
        compose.onNodeWithText("I will rename it.").assertIsDisplayed()
        // The edit's line names the file, the size of the change and the checkers' decision.
        compose.onNodeWithText("app.py", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("+1 −1", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("ALLOW", useUnmergedTree = true).assertIsDisplayed()
        // The diff is in the transcript without a tap: the removed and the added line.
        compose.onNodeWithTag(Tags.DIFF).assertIsDisplayed()
        compose.onNodeWithText("2 − debug = True", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("2 + verbose = True", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithText("turn done", useUnmergedTree = true).assertIsDisplayed()

        // A tap on the edit's line opens what the checker said and what the tool returned.
        compose.onAllNodesWithTag(Tags.DETAIL).assertCountEquals(0)
        compose.onNodeWithTag(Tags.OPENING).performClick()
        compose.onNodeWithTag(Tags.DETAIL).assertTextContains("Reason: The edit renames one variable.", substring = true)
        compose.onNodeWithTag(Tags.DETAIL).assertTextContains("The file was updated.", substring = true)
    }

    @Test
    fun aMessageIsSentAndShownWhileItWaitsAndWhenClaudeTookIt() {
        val herd = FakeHerd().apply { holdsAnEdit() }
        online(herd)
        openChat()
        compose.onNodeWithTag(Tags.CHAT_SEND).assertIsNotEnabled()

        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "Now run the tests")
        compose.onNodeWithTag(Tags.CHAT_SEND).assertIsEnabled().performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "chat.send" } }
        assertEquals(
            jsonOf("text" to "Now run the tests", "delivery" to "queued", "to" to "main"),
            herd.chat.calls.single { it.first == "chat.send" }.second,
        )
        // The field is empty again, so the button has nothing to send.
        compose.onNodeWithTag(Tags.CHAT_SEND).assertIsNotEnabled()

        val waiting = JsonArray(listOf(jsonOf("id" to "q1", "text" to "Now run the tests", "delivery" to "queued", "to" to "main")))
        herd.chat.emit(sessionEvent("chat.queue", 9, "messages" to waiting))
        compose.await(Tags.QUEUED_MESSAGE)
        compose.onNodeWithTag(Tags.QUEUED_MESSAGE).assertTextEquals("Now run the tests")

        herd.chat.emit(sessionEvent("chat.queue", 10, "messages" to JsonArray(emptyList())))
        herd.chat.emit(sessionEvent("user.input", 11, "text" to "Now run the tests"))
        herd.chat.emit(sessionEvent("session.state", 12, "state" to "running"))
        compose.awaitGone(Tags.QUEUED_MESSAGE)
        compose.onAllNodesWithTag(Tags.USER_MESSAGE).assertCountEquals(2)
        compose.onNodeWithTag(Tags.CHAT_STATUS).assertTextContains("Claude is working…")
    }

    @Test
    fun whileClaudeWorksTheButtonStopsTheTurnUnlessTextIsWritten() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            chat.sessionState = "running"
        }
        online(herd)
        openChat()

        compose.onAllNodesWithTag(Tags.CHAT_SEND).assertCountEquals(0)
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "Use the staging database")
        compose.onAllNodesWithTag(Tags.CHAT_STOP).assertCountEquals(0)
        compose.onNodeWithTag(Tags.CHAT_SEND).performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "chat.send" } }
        // A message during a turn is written into the turn.
        assertEquals(
            jsonOf("text" to "Use the staging database", "delivery" to "inject", "to" to "main"),
            herd.chat.calls.single { it.first == "chat.send" }.second,
        )

        compose.onNodeWithTag(Tags.CHAT_STOP).performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "interrupt" } }
    }

    @Test
    fun aStepThatWaitsIsDeniedInTheChatWithANote() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            chat.sessionState = "escalated"
            chat.escalations += jsonOf(
                "escalation_id" to "e1",
                "tool_use_id" to "t9",
                "tool_name" to "Bash",
                "tool_input" to jsonOf("command" to "rm -rf build"),
                "reason" to "The command deletes files.",
                "rendered" to "```\nrm -rf build\n```",
            )
        }
        online(herd)
        openChat()

        compose.await(Tags.ESCALATION_CARD)
        compose.onNodeWithText("The command deletes files.").assertIsDisplayed()
        compose.onNodeWithTag(Tags.CHAT_STATUS).assertTextContains("Claude waits for you.")
        // No stop button below Allow: this turn ends by denying the step.
        compose.onAllNodesWithTag(Tags.CHAT_STOP).assertCountEquals(0)
        // The card opens the tool's input itself, beside calu's rendering of the step.
        compose.onNodeWithText("The input as Claude sent it").performClick()
        compose.onNodeWithText("Command:\nrm -rf build", substring = true).assertIsDisplayed()
        compose.onNodeWithText("The input as Claude sent it").performClick()
        compose.type(compose.onNodeWithTag(Tags.NOTE), "keep the build folder")
        compose.onNodeWithTag(Tags.DENY).performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "escalation.decide" } }
        assertEquals(
            jsonOf("escalation_id" to "e1", "decision" to "deny", "note" to "keep the build folder"),
            herd.chat.calls.single { it.first == "escalation.decide" }.second,
        )
        // Until the session says so, the card stays, with its buttons off.
        compose.onNodeWithTag(Tags.ALLOW).assertIsNotEnabled()

        herd.chat.emit(
            sessionEvent("escalation.resolved", 9, "escalation_id" to "e1", "decision" to "deny", "note" to "keep the build folder"),
        )
        compose.awaitGone(Tags.ESCALATION_CARD)
        compose.onNodeWithTag(Tags.ESCALATION_CLOSED).assertTextEquals("Denied: keep the build folder")
    }

    @Test
    fun whileAWaitingStepIsOnScreenTheListHoldsStillAndThenGoesToTheNextOne() {
        fun step(key: String): Array<Pair<String, Any?>> = arrayOf(
            "escalation_id" to key,
            "tool_name" to "Bash",
            "tool_input" to jsonOf("command" to "./deploy.sh $key"),
            "reason" to "Deploys $key.",
            "rendered" to "```\n./deploy.sh $key\n```",
        )
        val herd = FakeHerd().apply {
            holdsAnEdit()
            chat.sessionState = "escalated"
            chat.escalations += jsonOf(*step("e1"))
        }

        /** Six entries, each several lines high: together more than a screen. */
        fun later(from: Int, word: String) = (from until from + 6).forEach {
            val text = "$word, part ${it - from + 1}.\n\nA second paragraph.\n\nA third paragraph."
            herd.chat.emit(sessionEvent("assistant.text", it, "text" to text, "message_id" to "m$it"))
        }
        online(herd)
        openChat()
        compose.onNode(inStep("e1", Tags.ALLOW)).assertIsDisplayed()

        // Newer entries arrive below the card. Its buttons stay where they are, and the
        // button at the lower edge shows that there is more.
        later(20, "Meanwhile")
        compose.await(Tags.TO_END)
        compose.onNode(inStep("e1", Tags.ALLOW)).assertIsDisplayed()
        compose.onAllNodesWithText("Meanwhile, part 6.", substring = true).assertCountEquals(0)

        // A second step waits further down, and more is said after it.
        herd.chat.emit(sessionEvent("escalation.request", 30, *step("e2")))
        later(40, "Afterwards")
        compose.waitForIdle()
        compose.onNode(inStep("e1", Tags.ALLOW)).assertIsDisplayed()

        // The first step is decided: the list goes to the second one, not past it to the end.
        herd.chat.emit(sessionEvent("escalation.resolved", 50, "escalation_id" to "e1", "decision" to "allow"))
        compose.waitUntil(5_000) { compose.onAllNodes(inStep("e2", Tags.ALLOW)).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasTestTag(Tags.step("e2"))).assertIsDisplayed()
        compose.onAllNodesWithText("Afterwards, part 6.", substring = true).assertCountEquals(0)

        // Nothing waits any more: the list follows its end again.
        herd.chat.emit(sessionEvent("escalation.resolved", 51, "escalation_id" to "e2", "decision" to "allow"))
        compose.awaitText("Afterwards, part 6.")
        compose.awaitGone(Tags.TO_END)
    }

    @Test
    fun withSeveralStepsWaitingEachIsDecidedOnItsOwnCard() {
        val herd = FakeHerd().apply {
            holdsAnEdit()
            chat.sessionState = "escalated"
            for (n in 1..3) {
                chat.escalations += jsonOf(
                    "escalation_id" to "e$n",
                    "tool_use_id" to "t9$n",
                    "tool_name" to "Bash",
                    "tool_input" to jsonOf("command" to "./deploy.sh region-$n"),
                    "reason" to "Deploys to region $n.",
                    // As tall as a real card: with the keyboard open it does not fit the list.
                    "rendered" to "Tool call by the main agent: `Bash`\nWorking directory: `/home/kai/project`\n" +
                        "Command:\n```\n./deploy.sh region-$n\n```",
                )
            }
        }
        online(herd)
        openChat()
        compose.await(Tags.ESCALATION_CARD)

        // The keyboard opens over a list in which other steps wait too; the screen has to
        // come to rest, with the buttons of the card that is written in on it. The first card
        // decided is not the newest: the list holds still while it is on screen.
        for ((done, key) in listOf("e2", "e3", "e1").withIndex()) {
            // A note of two lines: the card grows while it is written.
            val note = "allowed by the test of several waiting steps, as number ${done + 1}"
            compose.onNodeWithTag(Tags.TRANSCRIPT).performScrollToNode(hasTestTag(Tags.step(key)))
            compose.type(compose.onNode(inStep(key, Tags.NOTE)).performScrollTo(), note)
            compose.onNode(inStep(key, Tags.ALLOW)).performScrollTo().performClick()
            compose.waitUntil(5_000) { herd.chat.calls.count { it.first == "escalation.decide" } == done + 1 }
            assertEquals(
                jsonOf("escalation_id" to key, "decision" to "allow", "note" to note),
                herd.chat.calls.last { it.first == "escalation.decide" }.second,
            )
            herd.chat.emit(
                sessionEvent("escalation.resolved", 20 + done, "escalation_id" to key, "decision" to "allow", "note" to note),
            )
            compose.waitUntil(5_000) { compose.onAllNodes(hasTestTag(Tags.step(key))).fetchSemanticsNodes().isEmpty() }
        }
        compose.onAllNodesWithTag(Tags.ESCALATION_CARD).assertCountEquals(0)
    }

    /** The node with [tag] on the card of the waiting step [key]: its note field or one of its buttons. */
    private fun inStep(key: String, tag: String) = hasTestTag(tag) and hasAnyAncestor(hasTestTag(Tags.step(key)))

    @Test
    fun aStepThatWaitsInASubagentIsReachedFromTheMainTranscript() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a"))
            chat.sessionState = "running"
            chat.recorded += listOf(
                sessionEvent("user.input", 1, "text" to "Review the change"),
                sessionEvent(
                    "tool.use", 2,
                    "tool_use_id" to "ag1", "name" to "Agent",
                    "input" to jsonOf("description" to "Review the change", "prompt" to "Look at it.", "subagent_type" to "general-purpose"),
                ),
                sessionEvent("assistant.text", 3, "agent_id" to "ag1", "text" to "I will look.", "message_id" to "m3"),
            )
        }
        online(herd)
        openChat()
        compose.onNodeWithText("Show what the subagent does").assertIsDisplayed()

        herd.chat.emit(
            sessionEvent(
                "escalation.request", 4,
                "escalation_id" to "e-sub", "agent_id" to "ag1", "tool_name" to "Bash",
                "tool_input" to jsonOf("command" to "git push"), "reason" to "A push.", "rendered" to "```\ngit push\n```",
            ),
        )
        herd.chat.emit(sessionEvent("session.state", 5, "state" to "escalated"))

        // The main transcript has no card for it; its line and the call's line say where it is.
        compose.awaitText("A step of the subagent waits for you")
        compose.onNodeWithTag(Tags.CHAT_STATUS).assertTextContains("A step of a subagent waits for you.")
        compose.onAllNodesWithTag(Tags.ESCALATION_CARD).assertCountEquals(0)

        compose.onNodeWithTag(Tags.SUBAGENT).performClick()
        compose.await(Tags.ESCALATION_CARD)
        compose.onNodeWithTag(Tags.CHAT_STATUS).assertTextContains("Claude waits for you.")
        compose.onAllNodesWithTag(Tags.CHAT_INPUT).assertCountEquals(0)
        compose.onNodeWithTag(Tags.ALLOW).performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "escalation.decide" } }
        assertEquals(
            jsonOf("escalation_id" to "e-sub", "decision" to "allow"),
            herd.chat.calls.single { it.first == "escalation.decide" }.second,
        )

        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.CHAT_INPUT)
        compose.onNodeWithTag(Tags.USER_MESSAGE).assertTextEquals("Review the change")
    }

    @Test
    fun backFromASubagentReturnsToWhereTheMainTranscriptWas() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a"))
            // The call that started the subagent is in the middle of a long transcript.
            chat.recorded += (1..30).map { sessionEvent("assistant.text", it, "text" to "Before, part $it.", "message_id" to "m$it") }
            chat.recorded += sessionEvent(
                "tool.use", 31,
                "tool_use_id" to "ag1", "name" to "Agent",
                "input" to jsonOf("description" to "Review the change", "prompt" to "Look at it.", "subagent_type" to "general-purpose"),
            )
            chat.recorded += sessionEvent("assistant.text", 32, "agent_id" to "ag1", "text" to "I will look.", "message_id" to "m32")
            chat.recorded += (33..62).map { sessionEvent("assistant.text", it, "text" to "After, part $it.", "message_id" to "m$it") }
        }
        online(herd)
        openChat()
        compose.awaitText("After, part 62.")

        compose.onNodeWithTag(Tags.TRANSCRIPT).performScrollToNode(hasTestTag(Tags.SUBAGENT))
        compose.onNodeWithTag(Tags.SUBAGENT).performClick()
        compose.await(Tags.SUBAGENT_TASK)
        compose.onNodeWithText("I will look.").assertIsDisplayed()

        // The subagent's transcript has two entries; the main one is not put at its beginning
        // or its end for that.
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.CHAT_INPUT)
        compose.onNodeWithTag(Tags.SUBAGENT).assertIsDisplayed()
        compose.onAllNodesWithText("After, part 62.").assertCountEquals(0)
        compose.onAllNodesWithText("Before, part 1.").assertCountEquals(0)
    }

    @Test
    fun aDiffShowsACharacterThatTurnsTheWritingAroundAsASign() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a"))
            chat.recorded += listOf(
                sessionEvent("tool.use", 1, "tool_use_id" to "t1", "name" to "Edit", "input" to jsonOf("file_path" to "run.sh")),
                sessionEvent(
                    "edit.diff", 2,
                    "tool_use_id" to "t1", "path" to "run.sh",
                    "before" to "open report.txt\n",
                    // Drawn as written, the name would read "report-exe.txt".
                    "after" to "open report-‮txt.exe\n",
                ),
            )
        }
        online(herd)
        openChat()

        compose.await(Tags.DIFF)
        compose.onNodeWithText("open report-⟦RLO⟧txt.exe", substring = true).assertIsDisplayed()
    }

    @Test
    fun aSessionOfAnotherHostShowsItsHistoryAndIsNotAttachedHere() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a"))
            // The list names the sessions of every host; this server reaches only its own.
            allSessions.add(session("x", where = "laptop:/home/kai/notes"))
            turns["x"] = listOf(Turn(1, "The user asked for the notes.", ""))
        }
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.session("x"))

        compose.onNodeWithTag(Tags.session("x")).performClick()
        compose.await(Tags.HISTORY)
        compose.onNodeWithText("The user asked for the notes.").assertIsDisplayed()
        compose.onAllNodesWithTag(Tags.CONTINUE_CHAT).assertCountEquals(0)
        assertEquals(emptyList<String>(), herd.chat.log)
    }

    @Test
    fun aNewSessionIsStartedFromTheSessionListInADirectoryTheUserNames() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a", where = "buildbox:/home/kai/project"))
            allSessions.add(session("b", where = "laptop:/home/kai/notes"))
        }
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.NEW_SESSION)
        compose.onNodeWithTag(Tags.NEW_SESSION).performClick()

        // Without a directory nothing can be started.
        compose.onNodeWithTag(Tags.CONFIRM).assertIsNotEnabled()
        // The directory of this server's session is offered, the other host's is not.
        compose.onAllNodesWithTag(Tags.directory("/home/kai/notes")).assertCountEquals(0)
        compose.onNodeWithTag(Tags.directory("/home/kai/project")).performClick()
        compose.onNodeWithTag(Tags.NEW_DIRECTORY).assertTextContains("/home/kai/project")
        // A session runs there, and a new one would end it.
        compose.onNodeWithTag(Tags.DIRECTORY_TAKEN).assertIsDisplayed()

        compose.onNodeWithTag(Tags.NEW_DIRECTORY).performTextReplacement("~/work/api")
        compose.onAllNodesWithTag(Tags.DIRECTORY_TAKEN).assertCountEquals(0)
        compose.type(compose.onNodeWithTag(Tags.NEW_MESSAGE), "Add a health check")
        // The dialog first asks which agents the directory has. There is nothing to choose from here.
        compose.waitUntil(5_000) { compose.onAllNodes(hasTestTag(Tags.CONFIRM) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithText("Agent and model").assertCountEquals(0)
        compose.onNodeWithTag(Tags.CONFIRM).performClick()

        compose.await(Tags.CHAT_INPUT)
        compose.await(Tags.USER_MESSAGE)
        assertEquals(listOf<Pair<String, String?>>("~/work/api" to "Add a health check"), herd.chat.started)
        assertEquals(listOf<AgentChoice?>(null), herd.chat.startedOn)
        compose.onNodeWithTag(Tags.USER_MESSAGE).assertTextEquals("Add a health check")
        // Until the list is read again, the chat names the session by its directory.
        compose.onNodeWithText("api").assertIsDisplayed()
    }

    @Test
    fun theAgentOfANewSessionIsChosenAmongThoseOfItsDirectory() {
        val claude = AgentChoice("claude", "Claude Code", "opus")
        val savant = AgentChoice("pydantic_ai", "Pydantic AI", "subq:subq-savant-latest")
        val herd = FakeHerd().apply {
            allSessions.add(session("a", where = "buildbox:/srv/one"))
            allSessions.add(session("b", where = "buildbox:/srv/two"))
            agents["/srv/one"] = listOf(claude, savant)
            agents["/srv/two"] = listOf(claude)
        }
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.NEW_SESSION)
        compose.onNodeWithTag(Tags.NEW_SESSION).performClick()

        compose.onNodeWithTag(Tags.directory("/srv/one")).performClick()
        compose.await(Tags.agent(savant.key))
        // The server's default is chosen until the user chooses.
        compose.onNodeWithTag(Tags.agent(claude.key)).assertIsSelected()
        compose.onNodeWithTag(Tags.agent(savant.key)).performScrollTo().performClick().assertIsSelected()
        compose.onNodeWithTag(Tags.agent(claude.key)).assertIsNotSelected()

        // A directory with one agent has nothing to choose from; the choice is there again afterwards.
        compose.onNodeWithTag(Tags.directory("/srv/two")).performScrollTo().performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.agent(savant.key)).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithTag(Tags.directory("/srv/one")).performScrollTo().performClick()
        compose.await(Tags.agent(savant.key))
        compose.onNodeWithTag(Tags.agent(savant.key)).assertIsSelected()

        compose.waitUntil(5_000) { compose.onAllNodes(hasTestTag(Tags.CONFIRM) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.await(Tags.CHAT_INPUT)
        assertEquals(listOf<Pair<String, String?>>("/srv/one" to null), herd.chat.started)
        assertEquals(listOf<AgentChoice?>(savant), herd.chat.startedOn)
    }

    @Test
    fun aServerThatCannotStartASessionInANamedDirectoryOffersNoNewSession() {
        val herd = FakeHerd().apply {
            canStart = false
            allSessions.add(session("a"))
        }
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.session("a"))
        compose.onAllNodesWithTag(Tags.NEW_SESSION).assertCountEquals(0)
    }

    @Test
    fun backClosesTheChatAndASessionThatCannotBeAttachedSaysWhy() {
        val herd = FakeHerd().apply { holdsAnEdit() }
        online(herd)
        openChat()
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.await(Tags.session("a"))
        compose.waitUntil(5_000) { herd.chat.log == listOf("detach", "attach a", "detach") }

        herd.chat.failure = RpcError(-32013, "No calu server runs on buildbox.")
        compose.onNodeWithTag(Tags.session("a")).performClick()
        compose.await(Tags.CHAT_RETRY)
        compose.onNodeWithTag(Tags.CHAT_STATUS).assertTextContains("No calu server runs on buildbox.")
        // Nothing can be written to a session that is not attached.
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "hello")
        compose.onNodeWithTag(Tags.CHAT_SEND).assertIsNotEnabled()

        compose.onNodeWithTag(Tags.CHAT_RETRY).performClick()
        compose.awaitText("Renamed.")
        compose.onNodeWithTag(Tags.CHAT_SEND).assertIsEnabled()
    }

    @Test
    fun theMuteIsSetAndLifted() {
        val herd = FakeHerd()
        val controller = online(herd)
        compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
        compose.onNodeWithTag(Tags.MUTE_STATE).assertTextEquals("Notifications are on.")
        compose.onNodeWithTag(Tags.UNMUTE).assertIsNotEnabled()

        compose.onNodeWithTag(Tags.MUTE_FOREVER).performClick()
        compose.onNodeWithTag(Tags.MUTE_STATE).assertTextEquals("Notifications are muted.")
        assertEquals(MUTED_FOREVER, settings.muteUntil)
        compose.runOnUiThread { herd.add(escalation(1)) }
        compose.waitUntil(5_000) { controller.state.value.waiting.size == 1 }
        assertTrue(notifier.posted.isEmpty())

        compose.onNodeWithTag(Tags.MUTE_HOUR).performClick()
        compose.onNodeWithTag(Tags.MUTE_STATE).assertTextContains("Notifications are muted until", substring = true)

        compose.onNodeWithTag(Tags.UNMUTE).performClick()
        compose.onNodeWithTag(Tags.MUTE_STATE).assertTextEquals("Notifications are on.")
        assertEquals(0L, settings.muteUntil)
        compose.runOnUiThread { herd.add(escalation(2)) }
        compose.waitUntil(5_000) { notifier.posted == listOf(2) }
    }

    @Test
    fun disconnectReturnsToTheFirstScreen() {
        val herd = FakeHerd()
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
        compose.onNodeWithText("kai@buildbox:22").assertIsDisplayed()
        compose.onNodeWithText("calu 1.2.3 on the server").assertIsDisplayed()
        compose.onNodeWithTag(Tags.DISCONNECT).performClick()
        compose.await(Tags.CONNECT)
        assertTrue(herd.closed)
        compose.onNode(hasText("buildbox")).assertIsDisplayed()
    }

    @Test
    fun lostConnectionIsShownAndRestored() {
        val first = FakeHerd().apply { open.add(escalation(1)) }
        val second = FakeHerd().apply { open.add(escalation(1)) }
        val controller = online(first, second)

        compose.runOnUiThread { first.fail("The connection was lost: Broken pipe") }
        compose.await(Tags.LINK_STATUS)
        compose.onNodeWithTag(Tags.LINK_STATUS)
            .assertTextEquals("Connection lost, trying again. The connection was lost: Broken pipe")
        // The list stays while the connection is restored.
        compose.onNodeWithTag(Tags.escalation(1)).assertIsDisplayed()

        compose.onNodeWithText("Connect now").performClick()
        compose.awaitGone(Tags.LINK_STATUS)
        assertEquals(Link.Online("1.2.3"), controller.state.value.link)
    }

    @Test
    fun aMessageStaysOnScreenForAWhileAndIsShownOnce() {
        val herd = FakeHerd().apply { open.add(escalation(1)) }
        val controller = online(herd)
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        // Decided elsewhere, and the watch has not reported it yet.
        compose.runOnUiThread { herd.open.clear() }
        compose.onNodeWithTag(Tags.ALLOW).performClick()

        compose.awaitText("This step was decided already.")
        compose.mainClock.advanceTimeBy(1_000)
        compose.onNodeWithText("This step was decided already.").assertIsDisplayed()
        compose.mainClock.advanceTimeBy(20_000)
        compose.waitUntil(5_000) { controller.state.value.message == null }
        compose.onNodeWithText("This step was decided already.").assertDoesNotExist()
    }

    @Test
    fun aKeyThatCannotBeReadIsSaidOnTheConnectionScreen() {
        val broken = object : KeyVault {
            override fun identity(): SshIdentity = throw java.io.IOException("the key store is locked")
            override fun regenerate(): SshIdentity = identity()
        }
        val controller = Controller(settings, broken, FakeConnector(HOST_KEY), notifier, scope)
        compose.setContent { CaluScreen(controller) }

        compose.awaitText("the key store is locked")
        compose.mainClock.advanceTimeBy(1_000)
        compose.onNodeWithText("The app's SSH key could not be read: the key store is locked").assertIsDisplayed()
        compose.onNodeWithTag(Tags.CONNECT).assertExists()
    }

    @Test
    fun aDecisionThatCannotBeSentKeepsItsViewAndTheNote() {
        val step = escalation(1, about = "git push origin main")
        val first = FakeHerd().apply { open.add(step) }
        val second = FakeHerd().apply { open.add(step) }
        online(first, second)
        compose.onNodeWithTag(Tags.escalation(1)).performClick()
        compose.type(compose.onNodeWithTag(Tags.NOTE), "use a branch")

        // The server refuses the request: the step still waits.
        first.resolveFailure = RpcError(-32000, "the database is away")
        compose.onNodeWithTag(Tags.DENY).performClick()
        compose.awaitText("the database is away")
        compose.onNodeWithTag(Tags.NOTE).assertTextContains("use a branch")

        // Without a connection nothing can be decided.
        compose.runOnUiThread { first.fail("Broken pipe") }
        compose.await(Tags.LINK_STATUS)
        compose.onNodeWithTag(Tags.DENY).assertIsNotEnabled()
        compose.onNodeWithTag(Tags.ALLOW).assertIsNotEnabled()
        compose.onNodeWithTag(Tags.NOTE).assertTextContains("use a branch")

        compose.onNodeWithText("Connect now").performClick()
        compose.awaitGone(Tags.LINK_STATUS)
        compose.onNodeWithTag(Tags.DENY).assertIsEnabled().performClick()
        compose.awaitText("Nothing waits for you.")
        assertEquals(emptyList<Triple<Int, Decision, String>>(), first.resolved)
        assertEquals(listOf(Triple(1, Decision.DENY, "use a branch")), second.resolved)
    }

    @Test
    fun aMessageThatIsNotTakenComesBackAboveWhatWasTypedMeanwhile() {
        val herd = FakeHerd().apply { holdsAnEdit() }
        online(herd)
        openChat()
        // The app's own request comes first, so that the failure meets the message.
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "session.history" } }
        val answer = CompletableDeferred<Unit>()
        herd.chat.holdCall = answer
        herd.chat.failure = RpcError(-32000, "the session is stopping")

        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "Run the tests")
        compose.onNodeWithTag(Tags.CHAT_SEND).performClick()
        compose.waitUntil(5_000) { herd.chat.calls.any { it.first == "chat.send" } }
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "Then commit")
        compose.runOnUiThread { answer.complete(Unit) }

        compose.awaitText("the session is stopping")
        compose.onNodeWithTag(Tags.CHAT_INPUT).assertTextContains("Run the tests\nThen commit")
        // The user types on where they were, not inside the message that came back.
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), " and push")
        compose.onNodeWithTag(Tags.CHAT_INPUT).assertTextContains("Run the tests\nThen commit and push")
    }
}
