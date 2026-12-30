package io.github.kadeng.calu.mobile.app

import io.github.kadeng.calu.mobile.chat.BridgeSessionLink
import io.github.kadeng.calu.mobile.chat.SessionLink
import io.github.kadeng.calu.mobile.herd.BridgeHerd
import io.github.kadeng.calu.mobile.herd.START_DIRECTORY
import io.github.kadeng.calu.mobile.herd.Escalation
import io.github.kadeng.calu.mobile.herd.Herd
import io.github.kadeng.calu.mobile.review.BridgeReview
import io.github.kadeng.calu.mobile.review.GIT
import io.github.kadeng.calu.mobile.review.Review
import io.github.kadeng.calu.mobile.ssh.KeyVault
import io.github.kadeng.calu.mobile.ssh.SshBridge
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.terminal.Shell
import io.github.kadeng.calu.mobile.terminal.TerminalSize
import io.github.kadeng.calu.mobile.web.Tunnel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlin.concurrent.thread
import kotlin.coroutines.resumeWithException

/**
 * A connection that was opened and greeted.
 *
 * @property herd The lists and decisions of every session.
 * @property version The calu version of the server.
 * @property chat The same connection for the chat with one session; it ends with [herd].
 * @property canStart True if the server's bridge starts a session in a directory the app
 *   names. An older bridge would start it in the home directory of the SSH user instead.
 * @property host The name under which the server stands in the session lists; "" if its
 *   bridge does not say it.
 * @property review The commits and diffs of the attached session's project; null if the
 *   server's bridge does not have them.
 * @property web Opens a connection to a port of the server's loopback interface, where `calu web`
 *   listens. It blocks, and throws a [java.io.IOException] if the port cannot be reached.
 * @property shell Opens a login shell of the SSH user for the Terminal tab. It throws a
 *   [io.github.kadeng.calu.mobile.terminal.TerminalRefused] for a key that gets none, and a
 *   [java.io.IOException] for other failures.
 */
data class Connected(
    val herd: Herd,
    val version: String,
    val chat: SessionLink,
    val web: (port: Int) -> Tunnel,
    val shell: suspend (TerminalSize) -> Shell,
    val canStart: Boolean = false,
    val host: String = "",
    val review: Review? = null,
)

/** Opens the connection to a calu server. The app's is [SshConnector]; tests script one. */
fun interface Connector {
    /**
     * Connect to a server and greet its bridge.
     *
     * @param target The server, the user and the calu command.
     * @param trustedHostKey The fingerprint of the host key the user accepted, or null.
     * @return The open connection.
     * @throws io.github.kadeng.calu.mobile.ssh.UnknownHostKey if no host key is trusted yet.
     * @throws io.github.kadeng.calu.mobile.ssh.ChangedHostKey if the server shows another key.
     * @throws io.github.kadeng.calu.mobile.ssh.KeyRefused if the server refuses the app's key.
     * @throws io.github.kadeng.calu.mobile.herd.TooOld if the server's calu lacks the requests.
     * @throws java.io.IOException if the server cannot be reached.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcClosed if the bridge ended before it answered.
     */
    suspend fun open(target: SshTarget, trustedHostKey: String?): Connected
}

/** Tells the user about escalations outside the app's own screens. */
interface Notifier {
    /** Show a notification for a step that waits. */
    fun escalation(escalation: Escalation)

    /** Remove the notifications of every step whose id is not in [ids]. */
    fun keepOnly(ids: Set<Int>)

    /**
     * Show the one notification that the connection waits for the user, or remove it.
     *
     * @param state The app's state, whose [AppState.link] says what the connection needs; null
     *   removes the notification.
     * @param silent True shows it without a sound: the user has muted the notifications.
     */
    fun connectionNeedsUser(state: AppState?, silent: Boolean = false)
}

/**
 * Run [work], which blocks, on a thread of its own. If the caller is cancelled, this returns at once. The
 * thread is left to its end then, and what it still makes goes to [discard].
 */
internal suspend fun <T> onOwnThread(discard: (T) -> Unit, work: () -> T): T = suspendCancellableCoroutine { waiting ->
    thread(name = "calu-connect", isDaemon = true) {
        try {
            val made = work()
            waiting.resume(made) { _, late, _ -> discard(late) }
        } catch (failed: Exception) {
            waiting.resumeWithException(failed)
        }
    }
}

/**
 * The app's [Connector]: `calu ide` on the server through SSH, logged in with the key of
 * [vault], on one SSH connection; see [SshBridge].
 */
class SshConnector(private val vault: KeyVault) : Connector {
    // On a thread that can be left behind: the SSH library waits without a limit for the answer to
    // the login, and neither an interrupt nor its own close() ends that wait.
    override suspend fun open(target: SshTarget, trustedHostKey: String?): Connected {
        val bridge = onOwnThread(SshBridge::close) { SshBridge.open(target, vault.identity(), trustedHostKey) }
        // Around withContext: a caller that is cancelled gets no result from it, also when the block has made one.
        try {
            return withContext(Dispatchers.IO) {
                val herd = BridgeHerd(bridge.rpc, bridge::received, bridge::close)
                val version = herd.initialize()
                Connected(
                    herd,
                    version,
                    BridgeSessionLink(bridge.rpc),
                    web = bridge::dial,
                    shell = bridge::shell,
                    canStart = START_DIRECTORY in herd.capabilities,
                    host = herd.hostname,
                    review = if (GIT in herd.capabilities) BridgeReview(bridge.rpc) else null,
                )
            }
        } catch (failed: Exception) {
            bridge.close()
            throw failed
        }
    }
}
