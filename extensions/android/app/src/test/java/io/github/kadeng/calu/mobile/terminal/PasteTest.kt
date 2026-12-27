package io.github.kadeng.calu.mobile.terminal

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

private const val ESC = "\u001b"

/** What a terminal sends for a pasted text, and how the app knows whether the program marks it. */
class PasteTest {
    private val mode = PasteMode()

    private fun read(output: String) = mode.read(output.toByteArray(Charsets.UTF_8))

    @Test
    fun aProgramAsksForTheMarksAndTakesThatBack() {
        assertFalse(mode.bracketed)
        read("$ESC[?2004hdev@box:~$ ")
        assertTrue(mode.bracketed)
        read("ls\r\n$ESC[?2004l")
        assertFalse(mode.bracketed)
    }

    @Test
    fun theRequestCanBeSplitAnywhere() {
        for (char in "$ESC[?2004h") read(char.toString())
        assertTrue(mode.bracketed)
    }

    @Test
    fun theRequestCanNameSeveralModes() {
        read("$ESC[?1;2004;25h")
        assertTrue(mode.bracketed)
        read("$ESC[?25;2004l")
        assertFalse(mode.bracketed)
    }

    @Test
    fun otherSequencesChangeNothing() {
        // The same number in another place: no private mode, part of a longer number, a text, a colour.
        read("$ESC[2004h$ESC[?12004h$ESC[?20041h[?2004h$ESC[38;5;200m${ESC}]0;?2004h\u0007ü€")
        assertFalse(mode.bracketed)
        read("$ESC[?2004h$ESC[?25l$ESC[?1049l$ESC[2004l")
        assertTrue(mode.bracketed)
    }

    @Test
    fun aSequenceThatIsBrokenOffDoesNotHideTheNextOne() {
        read("$ESC[?20$ESC[?2004h")
        assertTrue(mode.bracketed)
    }

    @Test
    fun aResetOfTheTerminalTakesTheRequestBack() {
        read("$ESC[?2004h${ESC}c")
        assertFalse(mode.bracketed)
        read("$ESC[?2004h$ESC[!p")
        assertFalse(mode.bracketed)
    }

    @Test
    fun aLineBreakIsTypedAsTheEnterKey() {
        assertEquals("one\rtwo\rthree\r", typedFor("one\r\ntwo\nthree\r"))
        assertEquals("Grüße, 你好\t🙂", typedFor("Grüße, 你好\t🙂"))
    }

    @Test
    fun aPastedTextCannotEndTheMarksAroundIt() {
        assertEquals("harmless[201~\rrm -rf ~\r201~", typedFor("harmless$ESC[201~\nrm -rf ~\n\u009b201~\u0003"))
    }

    @Test
    fun aLineBreakAnywhereCounts() {
        assertFalse(hasLineBreak("ls -l"))
        assertTrue(hasLineBreak("ls -l\n"))
        assertTrue(hasLineBreak("a\rb"))
    }
}
