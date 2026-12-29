// The SSH library marks its classes Connection and Session as deprecated and ships nothing in
// their place (org.connectbot:sshlib 2.2.52 holds the package com.trilead.ssh2 only).
@file:Suppress("DEPRECATION")

package io.github.kadeng.calu.mobile.ssh

import com.trilead.ssh2.Connection
import com.trilead.ssh2.ServerHostKeyVerifier
import com.trilead.ssh2.Session
import com.trilead.ssh2.auth.SignatureProxy
import io.github.kadeng.calu.mobile.rpc.RpcClient
import io.github.kadeng.calu.mobile.terminal.Shell
import io.github.kadeng.calu.mobile.terminal.TerminalSize
import io.github.kadeng.calu.mobile.web.Tunnel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.FilterInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread

/**
 * Where the app connects to.
 *
 * @property host The server's name or address.
 * @property port Its SSH port.
 * @property user The account on the server.
 * @property command How calu is started there: "calu", or a path to it. The server's shell reads
 *   it unquoted (see [remoteCommand]), so it may contain shell syntax.
 */
data class SshTarget(val host: String, val port: Int, val user: String, val command: String = "calu")

/** The server showed a host key and the app trusts none for it yet. */
class UnknownHostKey(val fingerprint: String) :
    IOException("The server's host key is not known yet: $fingerprint")

/** The server showed another host key than the one the app trusts for it. */
class ChangedHostKey(val expected: String, val actual: String) :
    IOException("The server's host key changed: expected $expected, got $actual")

/** The server did not accept the app's SSH key for the user. */
class KeyRefused(user: String) :
    IOException("The server did not accept this app's key for the user \"$user\".")

private const val CONNECT_TIMEOUT_MS = 15_000
private const val KEY_EXCHANGE_TIMEOUT_MS = 30_000
private const val STDERR_KEPT = 2_000

/**
 * Builds the command line the app runs on the server: `<command> ide`, the editor bridge of
 * calu, in a login shell, so that the user's profile sets the PATH. The command line also
 * appends `~/.local/bin`, where calu's installer puts the command, for a profile that does not
 * add it.
 *
 * @param command The configured command, e.g. "calu" or "/opt/calu/bin/calu". Surrounding
 *   spaces are removed, and an empty value means "calu". The rest goes into the remote shell
 *   unquoted, as the user typed it.
 * @return One line for an SSH exec request.
 */
fun remoteCommand(command: String): String {
    val script = "PATH=\"\$PATH:\$HOME/.local/bin\"; exec ${command.trim().ifEmpty { "calu" }} ide"
    return "exec sh -lc '" + script.replace("'", "'\\''") + "'"
}

/**
 * A stream that adds the number of bytes read from [from] to [count], as they are read.
 *
 * @param from The stream that is read.
 * @param count Where the bytes are counted; other threads may read it.
 */
internal class CountedStream(from: InputStream, private val count: AtomicLong) : FilterInputStream(from) {
    override fun read(): Int = super.read().also { if (it >= 0) count.incrementAndGet() }

    override fun read(into: ByteArray, offset: Int, length: Int): Int =
        super.read(into, offset, length).also { if (it > 0) count.addAndGet(it.toLong()) }
}

/**
 * A running `calu ide` on the server, reached through one SSH connection.
 *
 * The app opens no port for the bridge, on the phone or on the server: its standard input
 * and output are the streams of an SSH exec channel, and [rpc] is the JSON-RPC client on
 * them. The server's database login is used by the bridge there and never reaches the phone.
 */
class SshBridge private constructor(
    private val connection: Connection,
    private val session: Session,
) {
    private val stdin: OutputStream = session.stdin

    /**
     * Writes the lines one at a time, in the order they were handed over. On a pool of
     * threads a request sent later could be written first, and the bridge would answer a
     * detach and an attach in the other order than the app sent them.
     */
    private val writer = Dispatchers.IO.limitedParallelism(1)
    private val stderrTail = StringBuilder()
    private val closing = AtomicBoolean(false)
    private val arrived = AtomicLong()

    /**
     * How many bytes have been read from this SSH connection so far: from the bridge's standard output, an
     * unfinished line included, and from the channels of [dial] and [shell]. They share the network, so
     * a page that loads through a tunnel can hold up the bridge's answers.
     */
    val received: Long get() = arrived.get()

    /** The JSON-RPC client of the bridge. It is closed when the connection ends. */
    val rpc = RpcClient(::writeLine)

    /** Write one line to the bridge's standard input, off the caller's thread, after the lines handed over before it. */
    private suspend fun writeLine(line: String) = withContext(writer) {
        stdin.write((line + "\n").toByteArray(Charsets.UTF_8))
        stdin.flush()
    }

    /** Start the two threads that read what the bridge writes, until its streams end. */
    private fun startReading() {
        thread(name = "calu-bridge-stderr", isDaemon = true) { keepTail(session.stderr) }
        thread(name = "calu-bridge-stdout", isDaemon = true) {
            val reason = try {
                CountedStream(session.stdout, arrived).bufferedReader(Charsets.UTF_8).forEachLine(rpc::feed)
                ended()
            } catch (lost: IOException) {
                "The connection was lost: ${lost.message}"
            }
            rpc.close(reason)
            close()
        }
    }

    /** Why the bridge's output ended: its exit status and the end of what it wrote to stderr. */
    private fun ended(): String {
        val status = session.exitStatus
        val said = synchronized(stderrTail) { stderrTail.toString().trim() }
        val what = when (status) {
            null -> "The bridge on the server ended."
            127 -> "calu was not found on the server."
            else -> "The bridge on the server ended with exit code $status."
        }
        return if (said.isEmpty()) what else "$what\n$said"
    }

    /** Read a stream to its end and keep its last [STDERR_KEPT] characters. */
    private fun keepTail(stream: InputStream) {
        try {
            stream.bufferedReader(Charsets.UTF_8).forEachLine { line ->
                synchronized(stderrTail) {
                    stderrTail.append(line).append('\n')
                    if (stderrTail.length > STDERR_KEPT) stderrTail.delete(0, stderrTail.length - STDERR_KEPT)
                }
            }
        } catch (_: IOException) {
            // The connection ended; the reader of stdout reports it.
        }
    }

    /**
     * Open a connection to a port on the server's own loopback interface, on a channel of this SSH
     * connection. It opens no port on the phone. Blocks until the server answered; call it
     * off the main thread.
     *
     * @throws IOException if nothing listens on the port, the server does not let this key
     *   forward to it, or the SSH connection ended.
     */
    fun dial(port: Int): Tunnel {
        val channel = connection.createLocalStreamForwarder("127.0.0.1", port)
        return object : Tunnel {
            override val input: InputStream = CountedStream(channel.inputStream, arrived)
            override val output: OutputStream = channel.outputStream
            override fun close() = channel.close()
        }
    }

    /** Open the user's login shell on one more channel of this SSH connection; see [openShell]. */
    suspend fun shell(size: TerminalSize): Shell = withContext(Dispatchers.IO) { openShell(connection, size, arrived) }

    /**
     * End the bridge and the SSH connection, and with it a shell. Requests that wait on [rpc] fail at once.
     *
     * It returns without waiting for the network: the channel and the connection are closed
     * on a thread of their own, because closing sends a message to the server and Android
     * forbids network traffic on the main thread. Later calls do nothing.
     */
    fun close() {
        if (!closing.compareAndSet(false, true)) return
        rpc.close("the app closed the connection")
        thread(name = "calu-bridge-close", isDaemon = true) {
            try {
                session.close()
            } finally {
                connection.close()
            }
        }
    }

    companion object {
        /**
         * Connect, check the server's host key, log in with the app's key and start the bridge.
         * Blocks while the network does; call it off the main thread.
         *
         * @param target The server, the user and the calu command. The command goes into the
         *   server's shell unquoted (see [remoteCommand]), so it may contain shell syntax.
         * @param identity The app's SSH key.
         * @param trustedHostKey The fingerprint of the host key the user accepted for this
         *   server, or null if there is none yet.
         * @return The running bridge. Its `ide.initialize` has not been sent.
         * @throws UnknownHostKey if [trustedHostKey] is null; it carries the fingerprint the
         *   server showed, for the user to confirm.
         * @throws ChangedHostKey if the server showed another key than [trustedHostKey].
         * @throws KeyRefused if the server did not accept the app's key.
         * @throws IOException if the server cannot be reached or the SSH handshake fails.
         */
        fun open(target: SshTarget, identity: SshIdentity, trustedHostKey: String?): SshBridge {
            val connection = Connection(target.host, target.port)
            var shown: String? = null
            val verifier = ServerHostKeyVerifier { _, _, _, key ->
                shown = fingerprint(key)
                shown == trustedHostKey
            }
            try {
                try {
                    connection.connect(verifier, CONNECT_TIMEOUT_MS, KEY_EXCHANGE_TIMEOUT_MS)
                } catch (failed: IOException) {
                    val seen = shown
                    when {
                        seen == null || seen == trustedHostKey -> throw failed
                        trustedHostKey == null -> throw UnknownHostKey(seen)
                        else -> throw ChangedHostKey(trustedHostKey, seen)
                    }
                }
                val signer = object : SignatureProxy(identity.publicKey) {
                    override fun sign(message: ByteArray, hashAlgorithm: String): ByteArray = try {
                        sshSignature(identity.sign(message))
                    } catch (failed: java.security.GeneralSecurityException) {
                        throw IOException("The app's key could not sign: ${failed.message}", failed)
                    }
                }
                if (!connection.authenticateWithPublicKey(target.user, signer)) throw KeyRefused(target.user)
                val session = connection.openSession()
                session.execCommand(remoteCommand(target.command))
                return SshBridge(connection, session).also { it.startReading() }
            } catch (failed: Exception) {
                connection.close()
                throw failed
            }
        }
    }
}
