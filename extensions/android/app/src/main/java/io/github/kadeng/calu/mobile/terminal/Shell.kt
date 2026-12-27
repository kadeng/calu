package io.github.kadeng.calu.mobile.terminal

import java.io.IOException

/**
 * The size of a terminal.
 *
 * @property columns How many characters fit into a line.
 * @property rows How many lines the screen has.
 * @property width The width in pixels.
 * @property height The height in pixels.
 */
data class TerminalSize(val columns: Int, val rows: Int, val width: Int, val height: Int)

/** The server does not give the app's key a terminal: `authorized_keys` restricts the key. */
class TerminalRefused : IOException("The server gives this key no terminal.")

/**
 * A login shell on the server, on a terminal of its own.
 *
 * Every function but [close] waits for the network without blocking the caller's thread.
 */
interface Shell {
    /** Wait for output of the terminal and return it; null once there will be no more. */
    suspend fun read(): ByteArray?

    /**
     * Send what was typed.
     *
     * @throws IOException if the shell or the connection ended.
     */
    suspend fun write(bytes: ByteArray)

    /**
     * Tell the server the new size of the terminal; the program that runs there gets a signal.
     *
     * @throws IOException if the shell or the connection ended.
     */
    suspend fun resize(size: TerminalSize)

    /**
     * After the last output: true if the shell itself ended, false if the connection ended under it.
     * It waits a moment for the server to say so.
     */
    suspend fun exited(): Boolean

    /** End the shell. It returns at once, and later calls do nothing. */
    fun close()
}
