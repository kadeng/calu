// The SSH library marks its classes Connection and Session as deprecated and ships nothing in
// their place; see SshBridge.kt.
@file:Suppress("DEPRECATION")

package io.github.kadeng.calu.mobile.ssh

import com.trilead.ssh2.ChannelCondition
import com.trilead.ssh2.Connection
import com.trilead.ssh2.Session
import io.github.kadeng.calu.mobile.terminal.Shell
import io.github.kadeng.calu.mobile.terminal.TerminalRefused
import io.github.kadeng.calu.mobile.terminal.TerminalSize
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread

private const val TERMINAL_TYPE = "xterm-256color"
private const val READ_AT_ONCE = 16 * 1024
private const val EXIT_STATUS_TIMEOUT_MS = 2_000L

/**
 * The modes the terminal starts with (RFC 4254, section 8). Mode 42, IUTF8, is on: where the server itself
 * edits the line, Backspace takes a whole character and not its last byte. A 0 ends the list.
 */
private val TERMINAL_MODES = byteArrayOf(42, 0, 0, 0, 1, 0)

/**
 * Open the user's login shell on a terminal of its own, on one more channel of an SSH connection. It
 * blocks until the server has answered; call it off the main thread.
 *
 * @param connection The connection, logged in.
 * @param size The size of the terminal.
 * @param arrived Counts the bytes that are read from the shell, see [CountedStream].
 * @throws TerminalRefused if the server gives the key no terminal. The connection goes on.
 * @throws IOException if the server opens no channel or no shell, or the connection ended.
 */
internal fun openShell(connection: Connection, size: TerminalSize, arrived: AtomicLong): Shell {
    val session = connection.openSession()
    try {
        try {
            session.requestPTY(TERMINAL_TYPE, size.columns, size.rows, size.width, size.height, TERMINAL_MODES)
        } catch (failed: IOException) {
            // Refused if the channel is still open, and otherwise lost.
            val closed = session.waitForCondition(ChannelCondition.CLOSED, 1) and ChannelCondition.CLOSED != 0
            throw if (closed) failed else TerminalRefused()
        }
        session.startShell()
        return SshShell(session, CountedStream(session.stdout, arrived))
    } catch (failed: IOException) {
        session.close()
        throw failed
    }
}

/**
 * A [Shell] on an SSH session channel, on which the shell was started.
 *
 * @param session The channel.
 * @param output What the shell writes: the channel's standard output.
 */
private class SshShell(private val session: Session, private val output: InputStream) : Shell {
    private val buffer = ByteArray(READ_AT_ONCE)
    private val closing = AtomicBoolean(false)

    override suspend fun read(): ByteArray? = withContext(Dispatchers.IO) {
        try {
            val count = output.read(buffer)
            if (count < 0) null else buffer.copyOf(count)
        } catch (_: IOException) {
            null
        }
    }

    override suspend fun write(bytes: ByteArray) = withContext(Dispatchers.IO) {
        session.stdin.write(bytes)
        session.stdin.flush()
    }

    override suspend fun resize(size: TerminalSize) = withContext(Dispatchers.IO) {
        session.resizePTY(size.columns, size.rows, size.width, size.height)
    }

    override suspend fun exited(): Boolean = withContext(Dispatchers.IO) {
        val ended = ChannelCondition.EXIT_STATUS or ChannelCondition.EXIT_SIGNAL
        session.waitForCondition(ended or ChannelCondition.CLOSED, EXIT_STATUS_TIMEOUT_MS) and ended != 0
    }

    // On a thread of its own: closing sends a message, and Android forbids that on the main thread.
    override fun close() {
        if (closing.compareAndSet(false, true)) thread(name = "calu-shell-close", isDaemon = true) { session.close() }
    }
}
