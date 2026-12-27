package io.github.kadeng.calu.mobile.terminal

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.IOException

/** How long a display that was replaced stays usable: the screen lets go of it with its next frame. */
private const val CLOSE_DISPLAY_AFTER_MS = 1_000L

/** What the tab says after a lost connection, whoever noticed it first. */
private const val CONNECTION_ENDED = "The connection to the server ended, and the shell with it."

/** How much of the first output is searched for the answer of calu's bridge. */
private const val FIRST_OUTPUT = 2_000

/**
 * What a terminal shows if `calu ide` runs in it and a line was typed: the echo of the line, messages of calu,
 * and an answer in the bridge's protocol, JSON-RPC.
 */
private val BRIDGE_ANSWER = Regex("""\A[^\n]*\n(calu: [^\n]*\n)*\{"jsonrpc"""")

/**
 * The picture of a terminal: it takes the shell's output, keeps the screen with its scrollback and
 * draws them, and turns keys into what a terminal sends for them.
 *
 * The app's is [TermlibDisplay]; tests have a scripted one.
 */
interface TerminalDisplay {
    /** Take the next output of the shell. It is called off the main thread. */
    fun show(output: ByteArray)

    /** Press a key of the row above the soft keyboard, together with the [held] keys. */
    fun press(key: TerminalKey, held: Modifiers)

    /** Type a character of that row, together with the [held] keys. */
    fun type(char: Char, held: Modifiers)

    /**
     * Type a pasted text after everything typed before it, with the marks around it if the program asked
     * for them ([PasteMode]).
     *
     * @param text Characters only, no escape sequences; see [typedFor].
     */
    fun paste(text: String)

    /** Give up the screen and its scrollback. The display is not used after that. */
    fun close()

    /**
     * Draw the terminal and take what is typed on a soft or hardware keyboard.
     *
     * @param textSize The size of the text in sp. It decides how many columns and rows fit.
     * @param keys The Ctrl and Alt keys of the row above the soft keyboard; a typed key releases them.
     * @param typing False if nothing can be typed any more: the shell has ended.
     * @param onPaste The user asked for the clipboard's text, with a key or in the menu of a selection.
     */
    @Composable
    fun Content(textSize: Int, keys: StickyKeys, typing: Boolean, onPaste: () -> Unit, modifier: Modifier)
}

/** What the shell of the Terminal tab does. */
sealed interface ShellPhase {
    /** The tab was not opened yet on this connection, so there is no shell. */
    data object NotStarted : ShellPhase

    /** A shell is being opened. */
    data object Starting : ShellPhase

    /** The shell runs. */
    data object Running : ShellPhase

    /** The shell has ended; [reason] says why, for the user. */
    data class Ended(val reason: String) : ShellPhase

    /** The server restricts the app's key to calu, so there is no shell. */
    data object Restricted : ShellPhase
}

/**
 * What the Terminal tab shows. Nothing of it is ever stored or logged: it holds what the user typed.
 *
 * @property display The terminal's picture; after the shell has ended still its last one. Null if there
 *   is none.
 * @property pasteAsked A text that is pasted only after the user agreed, because the program in the
 *   terminal takes each of its lines as typed; null for none.
 */
data class TerminalState(
    val phase: ShellPhase = ShellPhase.NotStarted,
    val display: TerminalDisplay? = null,
    val pasteAsked: String? = null,
)

/**
 * The shell of the Terminal tab. It belongs to the app's controller and goes on while another screen is
 * shown. There is one at a time, and none starts without the user.
 *
 * Its functions are called on the thread of [scope] and return at once.
 *
 * @param scope Runs the session's coroutines; single-threaded.
 * @param io Runs the reading of the shell's output, which the display takes on that thread.
 * @param newDisplay Makes a display. It gets the function that takes what the terminal sends, and the
 *   one that takes the terminal's size, first when it is drawn and then after each change.
 * @param openShell Opens a shell on the server's connection. It is null while the app is not connected,
 *   and throws [TerminalRefused] for a restricted key and an [IOException] for other failures.
 */
class TerminalSession(
    private val scope: CoroutineScope,
    private val io: CoroutineDispatcher = Dispatchers.IO,
    private val newDisplay: (send: (ByteArray) -> Unit, resized: (TerminalSize) -> Unit) -> TerminalDisplay,
    private val openShell: () -> (suspend (TerminalSize) -> Shell)?,
) {
    private val current = MutableStateFlow(TerminalState())

    /** What the tab shows. */
    val state: StateFlow<TerminalState> = current

    /** The Ctrl and Alt keys above the soft keyboard. */
    val keys = StickyKeys()

    /** The shell that is being opened or runs; null for none. The thread that reads the output looks at it, too. */
    @Volatile
    private var run: Run? = null

    /** Open the tab: the first time on a connection a shell starts. Otherwise nothing happens. */
    fun open() {
        if (current.value.phase == ShellPhase.NotStarted) start()
    }

    /**
     * Start a shell in place of one that has ended; its screen is given up. The shell is opened as soon as
     * the display is drawn, because only then its size is known. Nothing happens while a shell
     * runs or the app is not connected.
     */
    fun start() {
        val open = openShell() ?: return
        if (run != null) return
        val starting = Run(open)
        run = starting
        replace(TerminalState(ShellPhase.Starting, starting.display))
    }

    /** The connection to the server ended, and a running shell with it. Its last screen stays. */
    fun connectionEnded() {
        run?.endWith(CONNECTION_ENDED)
        // The next connection may be made with a key that is no longer restricted.
        current.update { if (it.phase == ShellPhase.Restricted) TerminalState() else it }
    }

    /** The app left the server: end the shell and give up its screen. The next connection may be to another one. */
    fun leave() {
        run?.endWith("The app disconnected from the server, and the shell ended.")
        replace(current.value.copy(display = null))
    }

    /** Press a key of the row above the soft keyboard, together with the keys that are held there. */
    fun press(key: TerminalKey) {
        run?.display?.press(key, keys.take())
    }

    /** Type a character of that row, together with the keys that are held there. */
    fun type(char: Char) {
        run?.display?.type(char, keys.take())
    }

    /**
     * Paste a text into the terminal. If the text presses Enter and the program did not ask for marks
     * around pasted text, the user is asked first ([TerminalState.pasteAsked]).
     */
    fun paste(text: String) {
        val into = run ?: return
        if (hasLineBreak(text) && !into.mode.bracketed) {
            current.update { it.copy(pasteAsked = text) }
        } else {
            into.display.paste(typedFor(text))
        }
    }

    /** Answer the question whether the text is pasted. */
    fun answerPaste(agreed: Boolean) {
        val text = current.value.pasteAsked ?: return
        current.update { it.copy(pasteAsked = null) }
        if (agreed) run?.display?.paste(typedFor(text))
    }

    /** End the shell and show why. Its last screen stays. */
    private fun end(phase: ShellPhase) {
        run?.shell?.close()
        run = null
        keys.release()
        current.update { it.copy(phase = phase, pasteAsked = null) }
    }

    /** Show [next], and close the display that was shown before once the screen has let go of it. */
    private fun replace(next: TerminalState) {
        val old = current.value.display
        current.value = next
        if (old == null || old === next.display) return
        scope.launch {
            delay(CLOSE_DISPLAY_AFTER_MS)
            old.close()
        }
    }

    /** One shell from its start to its end, with its display. */
    private inner class Run(private val open: suspend (TerminalSize) -> Shell) {
        val mode = PasteMode()

        /** The shell once the server has opened it. */
        var shell: Shell? = null
            private set

        /** What is sent to the shell, in the order it was typed. */
        private val requests = Channel<suspend (Shell) -> Unit>(Channel.UNLIMITED)
        private var opening = false

        /** True once the shell has written something. */
        @Volatile
        private var heard = false

        /** True if something was typed before that. A login shell writes its prompt first. */
        @Volatile
        private var typedFirst = false

        /** The beginning of the output while it is searched for the bridge's answer. */
        private val beginning = StringBuilder()

        // The last one: from here on the display calls the functions below.
        val display = newDisplay(::send, ::resized)

        /** Send what was typed. */
        fun send(bytes: ByteArray) {
            if (!heard) typedFirst = true
            requests.trySend { it.write(bytes) }
        }

        /** Take the size of the display: the first one opens the shell, a later one is told to the server. */
        private fun resized(size: TerminalSize) {
            if (opening) {
                requests.trySend { it.resize(size) }
            } else {
                opening = true
                scope.launch { live(size) }
            }
        }

        /** Open the shell and follow it to its end. */
        private suspend fun live(size: TerminalSize) {
            val opened = try {
                open(size)
            } catch (_: TerminalRefused) {
                return restricted()
            } catch (failed: IOException) {
                return endWith("The server opened no shell: ${failed.message}")
            }
            // Meanwhile the connection may have ended.
            if (run !== this) return opened.close()
            shell = opened
            current.update { it.copy(phase = ShellPhase.Running) }
            val bridge = coroutineScope {
                val sending = launch { sendTo(opened) }
                withContext(io) { show(opened) }.also { sending.cancel() }
            }
            when {
                bridge -> restricted()
                opened.exited() -> endWith("The shell has ended.")
                else -> endWith(CONNECTION_ENDED)
            }
        }

        /** Send what is typed until the shell takes no more; whoever reads its output reports the end. */
        private suspend fun sendTo(shell: Shell) {
            try {
                for (request in requests) request(shell)
            } catch (_: IOException) {
                return
            }
        }

        /**
         * Give the shell's output to the display until there is no more.
         *
         * @return True if it is not a shell: the server started calu's bridge for this key.
         */
        private suspend fun show(shell: Shell): Boolean {
            while (true) {
                val output = shell.read() ?: return false
                if (run !== this) return false
                if (isBridge(output)) return true
                mode.read(output)
                display.show(output)
            }
        }

        /**
         * Whether the output is calu's bridge and no shell. The bridge says nothing until it got a line,
         * and it answers a line that is no request with an error in its protocol.
         */
        private fun isBridge(output: ByteArray): Boolean {
            heard = true
            if (!typedFirst || beginning.length > FIRST_OUTPUT) return false
            beginning.append(output.toString(Charsets.UTF_8))
            return BRIDGE_ANSWER.containsMatchIn(beginning)
        }

        /** This run has ended, unless another one took its place or the reason is known already. */
        fun endWith(reason: String) {
            if (run === this) end(ShellPhase.Ended(reason))
        }

        /** The key gets no shell. The display, which never showed one, is given up. */
        private fun restricted() {
            if (run !== this) return
            end(ShellPhase.Restricted)
            replace(current.value.copy(display = null))
        }
    }
}
