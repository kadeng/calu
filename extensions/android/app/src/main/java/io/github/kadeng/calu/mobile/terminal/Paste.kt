package io.github.kadeng.calu.mobile.terminal

private const val ESC = '\u001b'

/** The number of the terminal mode "bracketed paste". */
private const val BRACKETED_PASTE = "2004"

/** More parameters than a program sends in one sequence; the rest is not kept. */
private const val LONGEST_SEQUENCE = 100

/**
 * Reads from a terminal's output whether the program in it asked for bracketed paste (`ESC [ ? 2004 h`).
 * Such a program is told where a pasted text begins and ends, and a shell then does not run the
 * lines of the text by itself.
 */
class PasteMode {
    /** True while the program wants pasted text marked. */
    @Volatile
    var bracketed = false
        private set

    /** The sequence that is being read, without its ESC; null outside of one. It can go on in the next output. */
    private var sequence: StringBuilder? = null

    /** Read the next piece of the output. */
    fun read(output: ByteArray) {
        for (byte in output) next(byte.toInt().toChar())
    }

    /** Read one byte. Bytes of other characters than ASCII are in no sequence that matters here. */
    private fun next(char: Char) {
        val open = sequence
        when {
            char == ESC -> sequence = StringBuilder()
            open == null -> Unit
            open.isEmpty() && char == '[' -> open.append(char)
            open.isEmpty() -> {
                // ESC c resets the terminal, with all its modes.
                if (char == 'c') bracketed = false
                sequence = null
            }
            char in ' '..'?' -> if (open.length < LONGEST_SEQUENCE) open.append(char)
            else -> {
                if (open.startsWith("[?") && BRACKETED_PASTE in open.substring(2).split(';')) {
                    if (char == 'h') bracketed = true
                    if (char == 'l') bracketed = false
                }
                // ESC [ ! p is the soft reset.
                if (open.contentEquals("[!") && char == 'p') bracketed = false
                sequence = null
            }
        }
    }
}

/** Whether pasting [text] presses Enter: it has more than one line, or its line is ended. */
fun hasLineBreak(text: String): Boolean = text.any { it == '\n' || it == '\r' }

/**
 * The characters a terminal types for a pasted text. Line breaks become the Enter key's character. Every
 * other control character except the tab is left out: with an escape sequence of its own, a copied text
 * could end the marks around it and type commands.
 */
fun typedFor(text: String): String = text.replace("\r\n", "\r").replace('\n', '\r')
    .filter { it == '\r' || it == '\t' || !it.isISOControl() }
