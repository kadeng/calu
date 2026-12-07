package io.github.kadeng.calu.mobile

import android.content.Context
import android.os.Bundle
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.SshConnector
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.NeedsPassword
import io.github.kadeng.calu.mobile.ssh.AndroidKeyVault
import io.github.kadeng.calu.mobile.ssh.ChangedHostKey
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.ssh.UnknownHostKey
import io.github.kadeng.calu.mobile.ssh.authorizedKeysLine
import io.github.kadeng.calu.mobile.ui.Tags
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/** The note the bridge test records with its denial; `scripts/e2e.sh` looks for it in the database. */
const val DENIAL_NOTE = "denied by the Android end-to-end test"

/** The note the screen test records with its approval. */
const val APPROVAL_NOTE = "allowed by the Android end-to-end test"

/**
 * The test runs the app against a real calu server through SSH: sshd, `calu ide`, PostgreSQL
 * and a session that waits for a decision. `scripts/e2e.sh` prepares the server and passes it
 * as arguments of the instrumentation. Without them the two tests that need a server are
 * skipped.
 *
 * Arguments: `caluHost`, `caluPort`, `caluUser`; optional `caluCommand` (default "calu"),
 * `caluPassword` (the calu user password, for a server that asks for one) and `caluHostKeys`
 * (the fingerprints `ssh-keygen -l` prints for the server's host keys, separated by commas;
 * the key the server shows has to be one of them).
 *
 * Both tests use the app's own key in the phone's key store. [reportThePublicKey] writes its
 * public half to the instrumentation's status, where the script reads it to install it on
 * the server.
 *
 * The two tests change the server and the app, so they are for a test server only:
 *
 * - Each decides one waiting step whose command names `deploy.sh`. The decision is written
 *   to the server's database and reaches the waiting session.
 * - [theBridgeAnswersOverSsh] denies its step with [DENIAL_NOTE].
 * - [aStepIsAllowedThroughTheScreens] allows its step with [APPROVAL_NOTE].
 * - [aStepIsAllowedThroughTheScreens] first ends the app's connection and deletes the app's
 *   saved settings: the server, the trusted host keys, the mute, the remembered password.
 *   The settings it enters stay afterwards.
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
    private val password: String? = arguments.getString("caluPassword")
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
     * watch, and one decision. It denies one waiting `deploy.sh` step on the server.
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

        val (herd, version) = connector.open(target, hostKey)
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
     * The same through the app's screens, from an app without settings.
     *
     * Before: it ends the app's connection and deletes the app's saved settings.
     * Then: it connects, trusts the server's host key and enters the password if one is asked.
     * It allows one waiting `deploy.sh` step on the server and opens the session's history.
     * At the end it disconnects.
     */
    @Test
    fun aStepIsAllowedThroughTheScreens() {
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
                compose.onNodeWithTag(Tags.PASSWORD).performTextInput(password)
                compose.onNodeWithTag(Tags.CONFIRM).performClick()
            }

            compose.waitUntil(30_000) {
                compose.onAllNodesWithText("deploy.sh", substring = true).fetchSemanticsNodes().isNotEmpty()
            }
            assertTrue(app.controller.state.value.link is Link.Online)
            val step = app.controller.state.value.waiting.first { "deploy.sh" in it.about }
            compose.onNodeWithTag(Tags.escalation(step.id)).performClick()
            compose.onNodeWithTag(Tags.STEP).assertIsDisplayed()
            compose.onNodeWithTag(Tags.NOTE).performTextInput(APPROVAL_NOTE)
            compose.onNodeWithTag(Tags.ALLOW).performClick()
            compose.waitUntil(30_000) { app.controller.state.value.waiting.none { it.id == step.id } }

            compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
            compose.waitUntil(30_000) {
                compose.onAllNodesWithTag(Tags.session(step.sessionId)).fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithTag(Tags.session(step.sessionId)).performClick()
            compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.HISTORY).fetchSemanticsNodes().isNotEmpty() }
            compose.onAllNodesWithText("scenario: escalations", substring = true).onFirst().assertIsDisplayed()

            compose.onNodeWithTag(Tags.BACK).performClick()
            compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
            compose.onNodeWithTag(Tags.DISCONNECT).performClick()
            compose.waitUntil(30_000) { compose.onAllNodesWithTag(Tags.CONNECT).fetchSemanticsNodes().isNotEmpty() }
        }
    }
}
