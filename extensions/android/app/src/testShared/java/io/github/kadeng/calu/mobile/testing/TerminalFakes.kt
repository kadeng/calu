package io.github.kadeng.calu.mobile.testing

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import io.github.kadeng.calu.mobile.terminal.Modifiers
import io.github.kadeng.calu.mobile.terminal.Shell
import io.github.kadeng.calu.mobile.terminal.StickyKeys
import io.github.kadeng.calu.mobile.terminal.TerminalDisplay
import io.github.kadeng.calu.mobile.terminal.TerminalKey
import io.github.kadeng.calu.mobile.terminal.TerminalSize
import kotlinx.coroutines.channels.Channel
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList

/** The server's side of the Terminal tab: it hands out a [FakeShell] for each one that is asked for. */
class FakeShells {
    /** Every shell that was opened, oldest first. */
    val opened = CopyOnWriteArrayList<FakeShell>()

    /** If set, every [open] fails with it. */
    var failure: IOException? = null

    /** Open a shell with a terminal of that size. */
    suspend fun open(size: TerminalSize): Shell {
        failure?.let { throw it }
        return FakeShell(size).also(opened::add)
    }
}

/**
 * A scripted [Shell]. A test lets it write with [say] and end with [exit] or [lose], and reads what the
 * app sent from [typed] and [sizes].
 */
class FakeShell(size: TerminalSize) : Shell {
    /** The sizes of the terminal, first the one it was opened with. */
    val sizes = CopyOnWriteArrayList(listOf(size))

    /** True once the app ended the shell. */
    @Volatile
    var closed = false
        private set

    private val sent = CopyOnWriteArrayList<ByteArray>()
    private val output = Channel<ByteArray>(Channel.UNLIMITED)

    @Volatile
    private var ended = false

    /** Everything the app typed so far. */
    val typed: String get() = sent.joinToString("") { it.toString(Charsets.UTF_8) }

    /** Write to the terminal. */
    fun say(text: String) = say(text.toByteArray(Charsets.UTF_8))

    /** Write bytes to the terminal that need not be text. */
    fun say(bytes: ByteArray) {
        output.trySend(bytes)
    }

    /** End as after `exit`. */
    fun exit() {
        ended = true
        output.close()
    }

    /** End because the connection was lost. */
    fun lose() {
        output.close()
    }

    override suspend fun read(): ByteArray? = output.receiveCatching().getOrNull()

    override suspend fun write(bytes: ByteArray) {
        if (closed) throw IOException("the shell is closed")
        sent.add(bytes)
    }

    override suspend fun resize(size: TerminalSize) {
        sizes.add(size)
    }

    override suspend fun exited(): Boolean = ended

    override fun close() {
        closed = true
        output.close()
    }
}

/**
 * A [TerminalDisplay] without a screen. It keeps what it is told, and sends for a key its name, in
 * angle brackets and with the held keys before it: `<ctrl+UP>`, and for a pasted text `<paste:text>`.
 */
class FakeDisplay(private val send: (ByteArray) -> Unit, private val resized: (TerminalSize) -> Unit) : TerminalDisplay {
    /** The shell's output so far. */
    val shown = StringBuilder()

    /** True once the display was given up. */
    var closed = false
        private set

    /** Draw the display with that many columns and rows. */
    fun draw(columns: Int, rows: Int) = resized(TerminalSize(columns, rows, columns * 10, rows * 20))

    override fun show(output: ByteArray) {
        check(!closed) { "the display is closed" }
        shown.append(output.toString(Charsets.UTF_8))
    }

    override fun press(key: TerminalKey, held: Modifiers) = send(key.name, held)

    override fun type(char: Char, held: Modifiers) =
        if (held == Modifiers()) send(char.toString().toByteArray()) else send(char.toString(), held)

    private fun send(name: String, held: Modifiers) {
        val before = (if (held.ctrl) "ctrl+" else "") + (if (held.alt) "alt+" else "")
        send("<$before$name>".toByteArray())
    }

    override fun paste(text: String) = send("<paste:$text>".toByteArray())

    override fun close() {
        closed = true
    }

    @Composable
    override fun Content(textSize: Int, keys: StickyKeys, typing: Boolean, onPaste: () -> Unit, modifier: Modifier) = Unit
}
