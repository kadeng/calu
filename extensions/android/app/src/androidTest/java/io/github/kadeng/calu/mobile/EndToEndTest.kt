package io.github.kadeng.calu.mobile

import android.app.UiAutomation
import android.content.Context
import android.content.res.Configuration
import android.os.Bundle
import android.view.KeyEvent
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performScrollToKey
import androidx.compose.ui.test.performScrollToNode
import androidx.compose.ui.test.performTextReplacement
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.SshConnector
import io.github.kadeng.calu.mobile.chat.ChatPhase
import io.github.kadeng.calu.mobile.chat.ChatStatus
import io.github.kadeng.calu.mobile.chat.chatStatus
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.NeedsPassword
import io.github.kadeng.calu.mobile.ssh.AndroidKeyVault
import io.github.kadeng.calu.mobile.ssh.ChangedHostKey
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.ssh.UnknownHostKey
import io.github.kadeng.calu.mobile.ssh.authorizedKeysLine
import io.github.kadeng.calu.mobile.terminal.ShellPhase
import io.github.kadeng.calu.mobile.terminal.TerminalSize
import io.github.kadeng.calu.mobile.ui.Tags
import io.github.kadeng.calu.mobile.ui.TerminalTags
import io.github.kadeng.calu.state.AssistantItem
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.MAIN
import io.github.kadeng.calu.state.UserItem
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeFalse
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** The note the bridge test records with its denial; `scripts/e2e.sh` looks for it in the database. */
const val DENIAL_NOTE = "denied by the Android end-to-end test"

/** The note the screen test records with its approval. */
const val APPROVAL_NOTE = "allowed by the Android end-to-end test"

/** The note the chat test records with each of its approvals. */
const val CHAT_NOTE = "allowed in the chat by the Android end-to-end test"

/** The message the chat test sends to the session. */
const val CHAT_MESSAGE = "A message from the Android end-to-end test"

/** What the test writes about a changed line. */
private const val REVIEW_COMMENT = "Is the comma meant?"

/** The name the web interface test gives a session. */
private const val WEB_NAME = "named on the phone's web page"

/** The message the web interface test types into the chat pane and does not send. */
private const val PANE_DRAFT = "half a thought in the pane"

/** The command checker's instructions the test writes; `scripts/e2e.sh` reads them back from the server. */
const val INSTRUCTIONS = "# Vom Telefon – geändert\n\nDENY für „rm“ außerhalb von /tmp.\nThe third line."

/** The directory on the server in which the test starts a session; `scripts/e2e.sh` runs one there before. */
const val START_DIRECTORY = "/home/dev/phone-project"

/** The first message of the session the test starts: the scripted server's shortest scenario. */
const val START_MESSAGE = "scenario: hello"

/** What the scripted server answers to [START_MESSAGE]. */
const val START_ANSWER = "Hello from the scripted session."

/**
 * The test runs the app against a real calu server through SSH: sshd, `calu ide`, PostgreSQL
 * and a session that waits for a decision. `scripts/e2e.sh` prepares the server and passes it
 * as arguments of the instrumentation. Without them the tests that need a server are
 * skipped.
 *
 * Arguments: `caluHost`, `caluPort`, `caluUser`; optional `caluCommand` (default "calu"),
 * `caluPassword` (the calu user password, for a server that asks for one), `caluWebPort` and
 * `caluWebPassword` (the port and the password of its `calu web`) and `caluHostKeys`
 * (the fingerprints `ssh-keygen -l` prints for the server's host keys, separated by commas;
 * the key the server shows has to be one of them), `caluRestricted` ("true" if the server restricts the
 * app's key to calu; then [aRestrictedKeyGetsNoTerminal] runs instead of [aLoginShellRunsInTheTerminalTab]).
 *
 * The tests use the app's own key in the phone's key store. [reportThePublicKey] writes its
 * public half to the instrumentation's status, where the script reads it to install it on
 * the server.
 *
 * The tests change the server and the app, so they are for a test server only:
 *
 * - Three of them decide waiting steps whose command names `deploy.sh`. A decision is written to the
 *   server's database and reaches the waiting session.
 * - [theBridgeAnswersOverSsh] denies the oldest such step with [DENIAL_NOTE].
 * - [aStepIsAllowedThroughTheScreens] allows the oldest such step with [APPROVAL_NOTE].
 * - [aChatDecidesItsStepsAndSendsAMessage] allows every step that waits in the session of the
 *   newest such step with [CHAT_NOTE], and sends that session [CHAT_MESSAGE] and
 *   a comment on a changed line ([REVIEW_COMMENT]). The script starts two sessions, so that
 *   the steps of the first are left to the other two tests.
 * - [aSessionIsStartedFromThePhoneAndTheOneItReplacedShowsItsHistory] starts a session in
 *   [START_DIRECTORY] with [START_MESSAGE] and sends it [CHAT_MESSAGE]. The server ends the
 *   session that ran there.
 * - [theWebInterfaceSignsInAttachesASessionAndNamesIt] names the first session of the web interface's list
 *   [WEB_NAME].
 * - [theCheckersInstructionsAreChangedInTheWebInterface] stores [INSTRUCTIONS] as the instructions of
 *   the command checker.
 * - [aLoginShellRunsInTheTerminalTab] turns the phone and back, replaces the content of its clipboard, and
 *   runs programs on the server that change nothing there.
 * - The tests of the screens first end the app's connection and delete the app's saved
 *   settings: the server, the trusted host keys, the mute, the remembered password. The
 *   settings they enter stay afterwards.
 */
@RunWith(AndroidJUnit4::class)
class EndToEndTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val arguments: Bundle = InstrumentationRegistry.getArguments()
    private val host: String? = arguments.getString("caluHost")
    private val port: Int = arguments.getString("caluPort")?.toInt() ?: 22
    private val user: String = arguments.getString("caluUser") ?: ""
    private val command: String = arguments.getString("caluCommand") ?: "calu"
    private val webPort: String = arguments.getString("caluWebPort") ?: ""
    private val webPassword: String = arguments.getString("caluWebPassword") ?: ""
    private val password: String? = arguments.getString("caluPassword")
    private val restricted: Boolean = arguments.getString("caluRestricted") == "true"
    private val hostKeys: List<String>? = arguments.getString("caluHostKeys")?.split(',')

    /** Write the app's public key line to the instrumentation's status; the first call creates the key. */
    @Test
    fun reportThePublicKey() {
        val line = authorizedKeysLine(AndroidKeyVault().identity().publicKey)
        instrumentation.sendStatus(0, Bundle().apply { putString("caluPublicKey", line) })
        assertTrue(line.startsWith("ecdsa-sha2-nistp256 "))
    }

    /**
     * The connection without the screens: the host key check, the password, the lists, the
     * watch, and one decision. It denies one waiting `deploy.sh` step on the server. It also
     * checks that the connection counts the bytes from a login shell and, if `caluWebPort` is
     * given, those from a tunnel to `calu web`.
     */
    @Test
    fun theBridgeAnswersOverSsh() = runBlocking {
        assumeTrue("no server given (caluHost)", host != null)
        val target = SshTarget(host!!, port, user, command)
        val connector = SshConnector(AndroidKeyVault())

        // No host key is trusted yet: the connection stops and names the server's key.
        val unknown = runCatching { connector.open(target, null) }.exceptionOrNull()
        assertTrue("expected UnknownHostKey, got $unknown", unknown is UnknownHostKey)
        val hostKey = (unknown as UnknownHostKey).fingerprint
        hostKeys?.let { assertTrue("$hostKey is none of the server's host keys $it", hostKey in it) }

        // Another trusted key than the server's: refused, with both named.
        val changed = runCatching { connector.open(target, "SHA256:another") }.exceptionOrNull()
        assertTrue("expected ChangedHostKey, got $changed", changed is ChangedHostKey)
        assertEquals(hostKey, (changed as ChangedHostKey).actual)

        val connected = connector.open(target, hostKey)
        val (herd, version) = connected
        try {
            assertTrue("the server's version: $version", version.isNotBlank())
            if (password != null) {
                assertTrue(runCatching { herd.waiting() }.exceptionOrNull() is NeedsPassword)
                assertFalse(herd.unlock("not the password"))
                assertTrue(herd.unlock(password))
            }

            val step = herd.waiting().first { "deploy.sh" in it.about }
            assertTrue(step.rendered.isNotBlank())
            assertFalse(step.unanswerable)
            val session = herd.sessions(all = false).first { it.id == step.sessionId }
            assertTrue(session.openEscalations >= 1)
            val history = herd.history(session.id, 50)
            assertEquals(history.total.coerceAtMost(50), history.turns.size)

            // Before `watch` the bridge sends nothing by itself, so only the other channels add to the count.
            var expected = herd.received
            if (webPort.isNotEmpty()) {
                val page = connected.web(webPort.toInt()).use { tunnel ->
                    tunnel.output.write("GET /pane HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".toByteArray())
                    tunnel.output.flush()
                    tunnel.input.readBytes()
                }
                assertTrue("calu web answers", page.decodeToString().startsWith("HTTP/1.1 "))
                expected += page.size
                assertEquals(expected, herd.received)
            }
            val shell = connected.shell(TerminalSize(80, 24, 0, 0))
            val greeting = withTimeout(20_000) { shell.read() }!!
            shell.close()
            assertEquals(expected + greeting.size, herd.received)

            val report = async(start = CoroutineStart.UNDISPATCHED) { withTimeout(20_000) { herd.changes.first() } }
            herd.watch()
            assertTrue(step.id in report.await().waiting.map { it.id })
            herd.ping()

            val gone = async(start = CoroutineStart.UNDISPATCHED) {
                withTimeout(20_000) { herd.changes.first { report -> report.waiting.none { it.id == step.id } } }
            }
            assertTrue(herd.resolve(step.id, Decision.DENY, DENIAL_NOTE))
            assertFalse(herd.resolve(step.id, Decision.ALLOW, ""))
            gone.await()
            assertTrue(herd.waiting().none { it.id == step.id })
        } finally {
            herd.close()
        }
    }

    /**
     * Run [use] in the app's screens while the app is connected to the server, starting from
     * an app without settings.
     *
     * Before: it ends the app's connection and deletes the app's saved settings. Then it
     * connects, trusts the server's host key, enters the password if one is asked, and waits
     * until a waiting `deploy.sh` step is listed. After [use], which has to end on the tabs,
     * it disconnects through the Settings tab.
     */
    private fun connected(use: (CaluApp) -> Unit) {
        assumeTrue("no server given (caluHost)", host != null)
        val app = instrumentation.targetContext.applicationContext as CaluApp
        // The app as after its installation, except for its key: no server, no trusted host key.
        instrumentation.runOnMainSync { app.controller.disconnect() }
        app.getSharedPreferences("calu", Context.MODE_PRIVATE).edit().clear().commit()

        ActivityScenario.launch(MainActivity::class.java).use {
            compose.onNodeWithTag(Tags.HOST).performTextReplacement(host!!)
            compose.onNodeWithTag(Tags.USER).performTextReplacement(user)
            compose.onNodeWithTag(Tags.PORT).performTextReplacement(port.toString())
            compose.onNodeWithTag(Tags.COMMAND).performTextReplacement(command)
            compose.onNodeWithTag(Tags.WEB_PORT).performScrollTo().performTextReplacement(webPort)
            compose.awaitKeyboard()
            compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()

            compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.FINGERPRINT).fetchSemanticsNodes().isNotEmpty() }
            val asked = (app.controller.state.value.link as Link.HostKey).fingerprint
            hostKeys?.let { assertTrue("$asked is none of the server's host keys $it", asked in it) }
            compose.onNodeWithTag(Tags.FINGERPRINT).assertTextEquals(asked)
            compose.onNodeWithTag(Tags.CONFIRM).performClick()

            if (password != null) {
                compose.waitUntil(30_000) {
                    compose.onAllNodesWithTag(Tags.PASSWORD).fetchSemanticsNodes().isNotEmpty()
                }
                compose.type(compose.onNodeWithTag(Tags.PASSWORD), password)
                compose.onNodeWithTag(Tags.CONFIRM).performClick()
            }

            compose.waitUntil(30_000) {
                compose.onAllNodesWithText("deploy.sh", substring = true).fetchSemanticsNodes().isNotEmpty()
            }
            assertTrue(app.controller.state.value.link is Link.Online)

            use(app)

            compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
            compose.onNodeWithTag(Tags.DISCONNECT).performClick()
            compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.CONNECT).fetchSemanticsNodes().isNotEmpty() }
        }
    }

    /**
     * A decision through the list of waiting steps: it allows the oldest waiting `deploy.sh`
     * step on the server with [APPROVAL_NOTE].
     */
    @Test
    fun aStepIsAllowedThroughTheScreens() = connected { app ->
        val step = app.controller.state.value.waiting.first { "deploy.sh" in it.about }
        compose.onNodeWithTag(Tags.escalation(step.id)).performClick()
        compose.onNodeWithTag(Tags.STEP).assertIsDisplayed()
        compose.type(compose.onNodeWithTag(Tags.NOTE), APPROVAL_NOTE)
        compose.onNodeWithTag(Tags.ALLOW).performClick()
        compose.waitUntil(30_000) { app.controller.state.value.waiting.none { it.id == step.id } }
    }

    /** Wait until the chat pane has opened over the chat, and leave it for the app's own chat through its menu. */
    private fun toTheAppsOwnChat(app: CaluApp) {
        compose.waitUntil(60_000) { app.controller.state.value.web != null }
        compose.onNodeWithTag(Tags.PANE_MENU).performClick()
        compose.onNodeWithTag(Tags.OWN_CHAT).performClick()
        compose.waitUntil(30_000) { app.controller.state.value.web == null }
        compose.onNodeWithTag(Tags.CHAT).assertIsDisplayed()
    }

    /**
     * The app's own chat with a session, through `ide.attach` and `session.call` of the real bridge.
     *
     * It opens the chat of the session whose `deploy.sh` step began to wait last, which is the
     * script's second session. Its transcript has to hold the message that started it. The
     * test allows every step that waits there with [CHAT_NOTE], each on its card in the
     * transcript. When the turn has ended it sends [CHAT_MESSAGE] and waits for the session's
     * answer to it.
     *
     * Then it reviews the changes in the session's directory, which the script prepared: one
     * commit that adds `greet.py` and one uncommitted change of that file. It sends
     * [REVIEW_COMMENT] on the changed line and waits until the transcript shows the comment
     * as a user message.
     */
    @Test
    fun aChatDecidesItsStepsAndSendsAMessage() = connected { app ->
        fun chat() = app.controller.state.value.chat
        fun open() = chat()?.view?.escalations?.values.orEmpty().count { it.status == EscalationStatus.OPEN }
        fun main() = chat()?.view?.items?.get(MAIN).orEmpty()

        val step = app.controller.state.value.waiting.last { "deploy.sh" in it.about }
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.waitUntil(30_000) {
            compose.onAllNodesWithTag(Tags.session(step.sessionId)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithTag(Tags.session(step.sessionId)).performClick()
        toTheAppsOwnChat(app)
        compose.waitUntil(30_000) { chat()?.phase == ChatPhase.Attached }
        assertTrue(main().any { it is UserItem && it.text == "scenario: escalations" })
        assertEquals(ChatStatus.WaitsForYou, chatStatus(chat()!!))

        val steps = chat()!!.view.escalations.values.filter { it.status == EscalationStatus.OPEN }.map { it.key }
        assertTrue("the session of the newest step has no open step", steps.isNotEmpty())
        for ((done, key) in steps.withIndex()) {
            // Each step on its own card: the note field and the button below the card's tag.
            fun onCard(tag: String) = compose.onNode(hasTestTag(tag) and hasAnyAncestor(hasTestTag(Tags.step(key))))
            compose.onNodeWithTag(Tags.TRANSCRIPT).performScrollToNode(hasTestTag(Tags.step(key)))
            compose.type(onCard(Tags.NOTE).performScrollTo(), CHAT_NOTE)
            onCard(Tags.ALLOW).performScrollTo().performClick()
            compose.waitUntil(30_000) { open() == steps.size - done - 1 }
        }

        // With every step decided the scripted turn ends, and the session takes a message.
        compose.waitUntil(30_000) { chat()?.let(::chatStatus) == ChatStatus.Idle }
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), CHAT_MESSAGE)
        compose.onNodeWithTag(Tags.CHAT_SEND).performClick()
        compose.waitUntil(30_000) { main().any { it is AssistantItem && it.text == "Echo: $CHAT_MESSAGE" } }
        assertTrue(main().any { it is UserItem && it.text == CHAT_MESSAGE })

        // The changes in the session's directory: the script committed greet.py and edited it.
        fun review() = app.controller.state.value.review
        compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
        compose.waitUntil(30_000) { review()?.log != null }
        assertEquals(1, review()!!.log!!.uncommitted)
        compose.onNodeWithText("Add the greeting").performClick()
        compose.waitUntil(30_000) { review()?.shown?.change != null }
        assertEquals(listOf("greet.py" to "added"), review()!!.shown!!.change!!.files.map { it.path to it.status })
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.UNCOMMITTED).performClick()
        compose.waitUntil(30_000) { review()?.shown?.change != null }
        // A comment on the changed line goes to the agent, which answers it like any message.
        compose.onNodeWithText("print('hello, world')", substring = true, useUnmergedTree = true).performClick()
        compose.type(compose.onNodeWithTag(Tags.COMMENT_TEXT), REVIEW_COMMENT)
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.waitUntil(30_000) { review()?.shown?.comments?.size == 1 }
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.waitUntil(30_000) { review()?.log != null && !review()!!.loading }
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.waitUntil(30_000) {
            main().any {
                it is UserItem && it.text.startsWith("[User comment on a diff against HEAD of `greet.py`]") && REVIEW_COMMENT in it.text
            }
        }

        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.TAB_SETTINGS).fetchSemanticsNodes().isNotEmpty() }
    }

    /**
     * A new session from the phone, through `ide.start` of the real bridge, and the recorded
     * history of an ended one, through `ide.herd.history`.
     *
     * A session runs in [START_DIRECTORY] already. The dialog offers that directory, because
     * the session is one of the server the app is connected to, and warns that the session
     * there ends. The test starts a session with [START_MESSAGE], reads the scripted answer in
     * the chat and sends [CHAT_MESSAGE]. Then it opens the session the new one replaced from
     * the list of ended sessions and reads its first turn.
     */
    @Test
    fun aSessionIsStartedFromThePhoneAndTheOneItReplacedShowsItsHistory() = connected { app ->
        fun state() = app.controller.state.value
        fun main() = state().chat?.view?.items?.get(MAIN).orEmpty()
        // A session whose process is gone (an earlier run's, after the server was restarted)
        // has no end in the list and does not run.
        fun there(running: Boolean) = state().sessions.filter {
            it.where.endsWith(":$START_DIRECTORY") && !it.stale && (it.endedAt == null) == running
        }

        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.waitUntil(30_000) { there(running = true).size == 1 }
        val replaced = there(running = true).single().id
        compose.onNodeWithTag(Tags.NEW_SESSION).performClick()
        compose.onNodeWithTag(Tags.directory(START_DIRECTORY)).performClick()
        compose.onNodeWithTag(Tags.DIRECTORY_TAKEN).assertIsDisplayed()
        compose.type(compose.onNodeWithTag(Tags.NEW_MESSAGE), START_MESSAGE)
        // "Start" waits until the server has said which agents the directory has.
        compose.waitUntil(20_000) { compose.onAllNodes(hasTestTag(Tags.CONFIRM) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag(Tags.CONFIRM).performClick()

        // The server starts the session; the bridge attaches it and the chat shows its first turn.
        toTheAppsOwnChat(app)
        compose.waitUntil(60_000) { main().any { it is AssistantItem && it.text == START_ANSWER } }
        assertTrue(main().any { it is UserItem && it.text == START_MESSAGE })
        val started = state().chat!!.view.session.sessionId!!
        assertFalse("the chat shows the session that ran before", started == replaced)
        compose.waitUntil(30_000) { state().chat?.let(::chatStatus) == ChatStatus.Idle }
        compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), CHAT_MESSAGE)
        compose.onNodeWithTag(Tags.CHAT_SEND).performClick()
        compose.waitUntil(30_000) { main().any { it is AssistantItem && it.text == "Echo: $CHAT_MESSAGE" } }

        // The list names the new session as the one that runs in the directory.
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.waitUntil(30_000) { there(running = true).map { it.id } == listOf(started) }

        // The session it replaced has ended. Its history is read without attaching anything.
        compose.onNodeWithTag(Tags.SHOW_ENDED).performClick()
        compose.waitUntil(30_000) { there(running = false).any { it.id == replaced } }
        compose.onNodeWithTag(Tags.SESSION_LIST).performScrollToKey(replaced)
        compose.onNodeWithTag(Tags.session(replaced)).performClick()
        compose.waitUntil(30_000) { state().history?.turns?.isNotEmpty() == true }
        compose.onNodeWithTag(Tags.HISTORY).assertIsDisplayed()
        assertEquals(replaced, state().history?.session?.id)
        assertEquals(null, state().chat)
        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.SHOW_ENDED).performClick()
        compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.TAB_SETTINGS).fetchSemanticsNodes().isNotEmpty() }
    }

    /**
     * The real `calu web` in the app's web view, through the app's proxy and the SSH connection.
     *
     * It opens the web interface from the settings, opens the live view of the first session that has
     * one and waits until its WebSocket has attached the session. Then it renames that session on its
     * page, with a form, reads the name in the app and opens its chat. The chat pane opens by itself.
     * When it has attached the session, the test types a message without sending it, opens the review
     * over the pane, and returns. It leaves the chat with Android's back and finds the message again
     * in the next pane.
     *
     * If the server asked for the calu user password, the app signs in each time and the pane asks for
     * nothing. Otherwise the test types `caluWebPassword` into the sign-in page and into the pane.
     */
    @Test
    fun theWebInterfaceSignsInAttachesASessionAndNamesIt() = connected { app ->
        compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
        compose.onNodeWithTag(Tags.OPEN_WEB).performScrollTo().performClick()
        compose.waitUntil(30_000) { app.controller.state.value.web != null }

        if (password == null) signIn()
        compose.waitForPage("location.pathname === '/' && !!document.querySelector('a[href$=\"/live\"]')")
        inPage("document.querySelector('a[href$=\"/live\"]').click()")
        // "Stop the session" is enabled only while the page's WebSocket is attached to the session.
        compose.waitForPage("location.pathname.endsWith('/live') && document.getElementById('stop').disabled === false")
        inPage("location.pathname = location.pathname.replace(/\\/live$/, '')")
        compose.waitForPage("!!document.querySelector('form.rename [name=name]')")
        inPage(
            "document.querySelector('form.rename [name=name]').value = \"$WEB_NAME\"; " +
                "document.querySelector('form.rename button').click()",
        )
        compose.waitForPage("location.search === '?renamed=1'")

        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.waitUntil(30_000) { app.controller.state.value.sessions.any { it.name == WEB_NAME } }

        val named = app.controller.state.value.sessions.first { it.name == WEB_NAME }
        compose.onNodeWithTag(Tags.SESSION_LIST).performScrollToKey(named.id)
        compose.onNodeWithTag(Tags.session(named.id)).performClick()
        /** Wait until the pane has opened by itself and has attached the session; sign in to it if the app cannot. */
        fun paneAttaches() {
            compose.waitUntil(30_000) { app.controller.state.value.web != null }
            if (password == null) {
                // The pane's page needs no login, so the pane asks for the password itself.
                compose.waitForPage("!!document.querySelector('.pane-input')")
                inPage("document.querySelector('.pane-input').value = '$webPassword'; document.querySelector('.pane-button.primary').click()")
            }
            // The title names the directory once the session is attached. A question for a password would come before that.
            compose.waitForPage(
                "location.pathname === '/pane' && location.hash.endsWith('session=${named.id}') && document.title.includes(' · ')",
            )
            assertEquals("false", inPage("!!document.querySelector('.pane-dialog')"))
        }
        paneAttaches()
        compose.onNodeWithText(WEB_NAME).assertIsDisplayed()
        inPage(
            "const composer = document.querySelector('textarea.input'); composer.value = '$PANE_DRAFT'; " +
                "composer.dispatchEvent(new Event('input', { bubbles: true }))",
        )

        // The app's review of the changes opens over the pane, whose page is the same afterwards.
        compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
        compose.waitUntil(30_000) { app.controller.state.value.review?.loading == false }
        compose.onNodeWithTag(Tags.REVIEW).assertIsDisplayed()
        // Android's back: the covered pane has an arrow with the same tag.
        pressBack()
        // Not the controller's state: until the screen is drawn anew, the review still takes Android's back.
        compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.REVIEW).fetchSemanticsNodes().isEmpty() }
        compose.waitForPage("document.querySelector('textarea.input').value === '$PANE_DRAFT'")

        // Back leaves the chat. The next pane of the session has the unsent message again.
        pressBack()
        compose.waitUntil(30_000) { app.controller.state.value.chat == null }
        assertEquals(null, app.controller.state.value.web)
        compose.onNodeWithTag(Tags.SESSION_LIST).performScrollToKey(named.id)
        compose.onNodeWithTag(Tags.session(named.id)).performClick()
        paneAttaches()
        compose.waitForPage("document.querySelector('textarea.input').value === '$PANE_DRAFT'")
        pressBack()
        compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.TAB_SETTINGS).fetchSemanticsNodes().isNotEmpty() }
    }

    /**
     * The Terminal tab with a real login shell of the SSH user: the size of the terminal before, during
     * and after a turn of the phone and with the soft keyboard open, umlauts and wide characters, a full-screen program (`less`), Ctrl-C,
     * `exit` and a new shell. The shell starts with the tab and not before.
     * If an expected text does not come, the failure message has the last 2,000 characters of the terminal.
     */
    @Test
    fun aLoginShellRunsInTheTerminalTab() {
        assumeFalse("the key is restricted", restricted)
        connected { app ->
            fun phase() = app.controller.terminal.state.value.phase
            fun text() = terminalText(app.controller)
            fun waitFor(what: Regex) = try {
                compose.waitUntil(20_000) { what.containsMatchIn(text()) }
            } catch (late: Throwable) {
                throw AssertionError("$what is not in the terminal:\n${text().takeLast(2_000)}", late)
            }
            fun type(line: String) {
                instrumentation.sendStringSync(line)
                instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_ENTER)
            }
            fun tap(key: String) {
                compose.onNodeWithTag(TerminalTags.key(key)).performScrollTo().performClick()
            }
            /** What `stty size` says after a change of the screen, as rows and columns; [name] marks this call's answer. */
            fun size(name: String): Pair<Int, Int> {
                // The screens are laid out anew only while the test waits for them, and the size then travels.
                repeat(10) {
                    compose.waitForIdle()
                    Thread.sleep(100)
                }
                type("echo $name $(stty size)")
                val answer = Regex("""(?m)^$name (\d+) (\d+)""")
                waitFor(answer)
                val (rows, columns) = answer.find(text())!!.destructured
                return rows.toInt() to columns.toInt()
            }

            assertEquals(ShellPhase.NotStarted, phase())
            compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
            compose.waitUntil(30_000) { phase() == ShellPhase.Running }
            waitFor(Regex("""\$ ?$"""))

            val (rows, columns) = size("upright")
            instrumentation.uiAutomation.setRotation(UiAutomation.ROTATION_FREEZE_90)
            try {
                compose.waitUntil(20_000) { orientation() == Configuration.ORIENTATION_LANDSCAPE }
                compose.waitUntil(20_000) { compose.onAllNodesWithTag(TerminalTags.KEYS).fetchSemanticsNodes().isNotEmpty() }
                val (flatRows, wideColumns) = size("turned")
                assertTrue("$rows x $columns upright, $flatRows x $wideColumns turned", flatRows < rows && wideColumns > columns)
            } finally {
                instrumentation.uiAutomation.setRotation(UiAutomation.ROTATION_FREEZE_0)
            }
            compose.waitUntil(20_000) { orientation() == Configuration.ORIENTATION_PORTRAIT }
            compose.waitUntil(20_000) { compose.onAllNodesWithTag(TerminalTags.KEYS).fetchSemanticsNodes().isNotEmpty() }
            assertEquals(rows to columns, size("back"))

            // The soft keyboard takes rows and gives them back.
            compose.onNodeWithTag(TerminalTags.DISPLAY).performClick()
            compose.waitUntil(20_000) { keyboardIsOpen() }
            val (above, asWide) = size("keyboard")
            assertTrue("$rows rows without the keyboard, $above above it", above in 5 until rows - 5)
            assertEquals(columns, asWide)
            instrumentation.uiAutomation.executeShellCommand("input keyevent KEYCODE_BACK").close()
            compose.waitUntil(20_000) { !keyboardIsOpen() }
            assertEquals(rows to columns, size("closed"))

            // The box sets no locale for a login through SSH, and a shell without one counts bytes for characters.
            type("export LC_ALL=C.UTF-8")
            // Pasted, because a hardware keyboard has no key for these.
            instrumentation.runOnMainSync { app.controller.terminal.paste("echo 'Grüße, 你好 🙂' | wc -m") }
            instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_ENTER)
            waitFor(Regex("""Grüße, 你好 🙂' \| wc -m\s+12\s"""))

            // A full-screen program: the next page, and the shell's screen is back after it.
            type("seq 1 500 | less")
            waitFor(Regex("""(?m)^${rows - 1}$"""))
            tap("PgDn")
            waitFor(Regex("""(?m)^${2 * (rows - 1)}$"""))
            instrumentation.sendStringSync("q")
            waitFor(Regex("""(?m)^back $rows $columns"""))

            // Ctrl-C ends a program that would run for longer than the test waits.
            type("sleep 300; echo not reached")
            tap("Ctrl")
            instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_C)
            type("echo $((40+2)) after")
            waitFor(Regex("""(?m)^42 after"""))
            assertFalse(Regex("(?m)^not reached").containsMatchIn(text()))

            // What is no text can switch the terminal into any mode and make it answer. `reset` ends that; Ctrl-C
            // takes the answers off the shell's line.
            type("head -c 300000 /dev/urandom; sleep 1; reset")
            Thread.sleep(8_000)
            tap("Ctrl")
            instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_C)
            type("reset; echo $((40+3)) readable")
            // Not at the start of a line: a long line before the reset can go on in the first line after it.
            waitFor(Regex("43 readable"))

            type("exit")
            compose.waitUntil(20_000) { phase() is ShellPhase.Ended }
            compose.onNodeWithTag(TerminalTags.STATUS).assertTextEquals("The shell has ended.")
            assertTrue("43 readable" in text())
            compose.onNodeWithTag(TerminalTags.NEW_SHELL).performClick()
            compose.waitUntil(30_000) { phase() == ShellPhase.Running }
            type("echo $((50+5)) again")
            waitFor(Regex("""(?m)^55 again"""))
        }
    }

    /**
     * A key that the server restricts to calu, as the README recommends as an option (`caluRestricted`): the
     * Terminal tab says so, and the rest of the app goes on. If the key's line has a `command` only, the
     * server does open a terminal, with calu's bridge in it; the app sees that after the first line.
     */
    @Test
    fun aRestrictedKeyGetsNoTerminal() {
        assumeTrue("the key is not restricted (caluRestricted)", restricted)
        connected { app ->
            fun phase() = app.controller.terminal.state.value.phase
            compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
            compose.waitUntil(30_000) { phase() == ShellPhase.Running || phase() == ShellPhase.Restricted }
            if (phase() == ShellPhase.Running) {
                instrumentation.sendStringSync("ls")
                instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_ENTER)
            }
            compose.waitUntil(30_000) { phase() == ShellPhase.Restricted }
            compose.onNodeWithTag(TerminalTags.STATUS).assertIsDisplayed()

            // The lists come over the same connection.
            val message = app.controller.state.value.message
            compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
            compose.waitUntil(30_000) { !app.controller.state.value.busy }
            assertTrue(app.controller.state.value.link is Link.Online)
            assertEquals(message, app.controller.state.value.message)
        }
    }

    /** How the phone is held, as `Configuration.orientation` says it. */
    private fun orientation(): Int = instrumentation.targetContext.resources.configuration.orientation

    /**
     * The instructions of a checker, changed on the settings page of the real `calu web`.
     *
     * The button in the app's settings opens the pane of the command checker, also over a sign-in. The
     * test puts [INSTRUCTIONS] in place of the text, as typing does, and saves. The page says that it was
     * saved and has the new text after a reload.
     */
    @Test
    fun theCheckersInstructionsAreChangedInTheWebInterface() = connected { app ->
        val text = "document.querySelector('[name=\"prompt:command\"]')"
        compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
        compose.onNodeWithTag(Tags.OPEN_INSTRUCTIONS).performScrollTo().performClick()
        compose.waitUntil(30_000) { app.controller.state.value.web != null }
        if (password == null) signIn()
        compose.waitForPage("document.querySelector('.st-pane.is-active')?.id === 'checker-command' && document.readyState === 'complete'")

        inPage("$text.select(); document.execCommand('insertText', false, ${JsonPrimitive(INSTRUCTIONS)})")
        compose.waitForPage("$text.value === ${JsonPrimitive(INSTRUCTIONS)} && !document.getElementById('st-save').hidden")
        inPage("document.getElementById('st-submit').click()")
        compose.waitForPage("(document.querySelector('.st-flash')?.innerText || '').startsWith('1 change saved')")
        compose.onNodeWithText("Reload").performClick()
        compose.waitForPage("document.readyState === 'complete' && performance.getEntriesByType('navigation')[0].type === 'reload'")
        compose.waitForPage("$text.value === ${JsonPrimitive(INSTRUCTIONS)}")
        assertEquals("\"checker-command\"", inPage("document.querySelector('.st-pane.is-active').id"))

        compose.onNodeWithTag(Tags.BACK).performClick()
        compose.waitUntil(30_000) { app.controller.state.value.web == null }
    }

    /** Type `caluWebPassword` into the sign-in page of the web interface. */
    private fun signIn() {
        compose.waitForPage("!!document.getElementById('password')")
        inPage("document.getElementById('password').value = '$webPassword'; document.querySelector('form button').click()")
    }
}
