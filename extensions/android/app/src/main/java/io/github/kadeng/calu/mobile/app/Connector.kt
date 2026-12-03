package io.github.kadeng.calu.mobile.app

import io.github.kadeng.calu.mobile.herd.BridgeHerd
import io.github.kadeng.calu.mobile.herd.Escalation
import io.github.kadeng.calu.mobile.herd.Herd
import io.github.kadeng.calu.mobile.ssh.KeyVault
import io.github.kadeng.calu.mobile.ssh.SshBridge
import io.github.kadeng.calu.mobile.ssh.SshTarget
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** A connection that was opened and greeted: the [herd] and the calu [version] of the server. */
data class Connected(val herd: Herd, val version: String)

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
}

/**
 * The app's [Connector]: `calu ide` on the server through SSH, logged in with the key of
 * [vault]. It opens no port; see [SshBridge].
 */
class SshConnector(private val vault: KeyVault) : Connector {
    override suspend fun open(target: SshTarget, trustedHostKey: String?): Connected =
        withContext(Dispatchers.IO) {
            val bridge = SshBridge.open(target, vault.identity(), trustedHostKey)
            val herd = BridgeHerd(bridge.rpc, bridge::close)
            try {
                Connected(herd, herd.initialize())
            } catch (failed: Exception) {
                herd.close()
                throw failed
            }
        }
}
