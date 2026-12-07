package io.github.kadeng.calu.mobile

import android.content.ClipboardManager
import androidx.compose.ui.test.assertContentDescriptionEquals
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.ui.CaluScreen
import io.github.kadeng.calu.mobile.ui.Tags
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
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
        compose.onNodeWithTag(Tags.HOST).performTextInput("buildbox")
        compose.onNodeWithTag(Tags.CONNECT).assertIsNotEnabled()
        compose.onNodeWithTag(Tags.USER).performTextInput("kai")
        compose.onNodeWithTag(Tags.CONNECT).assertIsEnabled()
        compose.onNodeWithTag(Tags.PORT).performTextReplacement("0")
        compose.onNodeWithTag(Tags.CONNECT).assertIsNotEnabled()
    }

    @Test
    fun theFirstConnectionAsksForTheHostKeyAndThePassword() {
        val herd = FakeHerd(password = "user-pw").apply { open.add(escalation(1, about = "git push origin main")) }
        val controller = show(herd)
        compose.onNodeWithTag(Tags.HOST).performTextInput("buildbox")
        compose.onNodeWithTag(Tags.USER).performTextInput("kai")
        compose.onNodeWithTag(Tags.PORT).performTextReplacement("2222")
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()

        compose.await(Tags.FINGERPRINT)
        compose.onNodeWithText("Trust this server?").assertIsDisplayed()
        compose.onNodeWithTag(Tags.FINGERPRINT).assertTextEquals(HOST_KEY)
        assertNull(settings.trustedHostKey("buildbox", 2222))
        compose.onNodeWithTag(Tags.CONFIRM).performClick()

        compose.await(Tags.PASSWORD)
        compose.onNodeWithTag(Tags.CONFIRM).assertIsNotEnabled()
        compose.onNodeWithTag(Tags.PASSWORD).performTextInput("guess")
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.awaitText("The server did not accept this password.")

        compose.onNodeWithTag(Tags.PASSWORD).performTextInput("user-pw")
        compose.onNodeWithTag(Tags.REMEMBER).performClick()
        compose.onNodeWithTag(Tags.CONFIRM).performClick()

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
        compose.onNodeWithTag(Tags.HOST).performTextInput("buildbox")
        compose.onNodeWithTag(Tags.USER).performTextInput("kai")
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
        compose.onNodeWithTag(Tags.NOTE).performTextInput("only this once")
        compose.onNodeWithTag(Tags.ALLOW).performClick()

        compose.awaitGone(Tags.escalation(1))
        assertEquals(listOf(Triple(1, Decision.ALLOW, "only this once")), herd.resolved)
        compose.onNodeWithTag(Tags.escalation(2)).assertIsDisplayed()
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
    fun newStepAppearsAndADecisionElsewhereClosesItsView() {
        val herd = FakeHerd()
        online(herd)
        compose.onNodeWithText("Nothing waits for you.").assertIsDisplayed()

        compose.runOnUiThread { herd.add(escalation(5, about = "./deploy.sh production")) }
        compose.await(Tags.escalation(5))
        // The tab says how many steps wait.
        compose.onNodeWithTag(Tags.TAB_WAITING).assertContentDescriptionEquals("Waiting, 1 step")

        compose.onNodeWithTag(Tags.escalation(5)).performClick()
        compose.onNodeWithTag(Tags.ALLOW).assertIsDisplayed()
        compose.runOnUiThread { herd.remove(5) }
        compose.awaitText("Nothing waits for you.")
        compose.onAllNodesWithTag(Tags.ALLOW).assertCountEquals(0)
    }

    @Test
    fun sessionsAndHistory() {
        val herd = FakeHerd().apply {
            allSessions.add(session("a", name = "release", openEscalations = 2))
            allSessions.add(session("b", where = "buildbox:/home/kai/old", endedAt = "2026-12-03T09:30:00+00:00"))
            turns["a"] = (1..60).map {
                Turn(it, "## Turn $it\n\nThe user asked for step **$it**.\n\n```\nmake test-$it\n```", "")
            }
        }
        online(herd)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.await(Tags.session("a"))
        compose.onNodeWithText("release").assertIsDisplayed()
        compose.onAllNodesWithTag(Tags.session("b")).assertCountEquals(0)

        compose.onNodeWithTag(Tags.SHOW_ENDED).performClick()
        compose.await(Tags.session("b"))
        compose.onNodeWithText("old").assertIsDisplayed()

        compose.onNodeWithTag(Tags.session("a")).performClick()
        compose.await(Tags.HISTORY)
        compose.onNodeWithText("The newest 50 of 60 turns.").assertIsDisplayed()
        compose.onNodeWithText("Turn 11", useUnmergedTree = true).assertIsDisplayed()
        compose.onNodeWithTag(Tags.MORE_HISTORY).performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.MORE_HISTORY).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Turn 1", useUnmergedTree = true).assertIsDisplayed()

        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.session("a")).assertIsDisplayed()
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
}
