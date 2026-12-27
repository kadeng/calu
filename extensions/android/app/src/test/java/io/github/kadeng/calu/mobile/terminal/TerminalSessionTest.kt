package io.github.kadeng.calu.mobile.terminal

import io.github.kadeng.calu.mobile.testing.FakeDisplay
import io.github.kadeng.calu.mobile.testing.FakeShells
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotSame
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

private const val ESC = "\u001b"

/** An answer of `calu ide` to a line that is no request of its protocol. */
private const val BRIDGE_ERROR = """{"jsonrpc": "2.0", "id": null, "error": {"code": -32700, "message": "not JSON"}}"""

/** The shell of the Terminal tab, with a scripted server and a display without a screen. */
@OptIn(ExperimentalCoroutinesApi::class)
class TerminalSessionTest {
    private val shells = FakeShells()
    private var online = true

    private fun TestScope.session() = TerminalSession(
        backgroundScope,
        StandardTestDispatcher(testScheduler),
        ::FakeDisplay,
    ) { if (online) shells::open else null }

    private val TerminalSession.phase get() = state.value.phase
    private val TerminalSession.display get() = state.value.display as FakeDisplay

    /** A session whose shell runs on a terminal of 80 columns and 24 rows. */
    private fun TestScope.running(): TerminalSession = session().also {
        it.open()
        it.display.draw(80, 24)
        runCurrent()
        assertEquals(ShellPhase.Running, it.phase)
    }

    @Test
    fun theShellStartsWithTheTabAndInTheSizeOfTheDisplay() = runTest {
        val terminal = session()
        runCurrent()
        assertEquals(TerminalState(), terminal.state.value)

        terminal.open()
        runCurrent()
        assertEquals(ShellPhase.Starting, terminal.phase)
        assertTrue(shells.opened.isEmpty())

        terminal.display.draw(51, 38)
        runCurrent()
        assertEquals(ShellPhase.Running, terminal.phase)
        assertEquals(listOf(TerminalSize(51, 38, 510, 760)), shells.opened.single().sizes)
    }

    @Test
    fun withoutAConnectionNoShellStarts() = runTest {
        online = false
        val terminal = session()
        terminal.open()
        assertEquals(TerminalState(), terminal.state.value)
        online = true
        terminal.open()
        assertEquals(ShellPhase.Starting, terminal.phase)
    }

    @Test
    fun openingTheTabAgainKeepsTheShell() = runTest {
        val terminal = running()
        shells.opened.single().say("prompt$ ")
        runCurrent()
        terminal.open()
        terminal.start()
        terminal.display.draw(100, 20)
        runCurrent()
        assertEquals("prompt$ ", terminal.display.shown.toString())
        assertEquals(listOf(80 to 24, 100 to 20), shells.opened.single().sizes.map { it.columns to it.rows })
    }

    @Test
    fun keysReachTheShellInTheirOrder() = runTest {
        val terminal = running()
        terminal.type('~')
        terminal.press(TerminalKey.TAB)
        terminal.paste("ls -l")
        terminal.press(TerminalKey.UP)
        runCurrent()
        assertEquals("~<TAB><paste:ls -l><UP>",shells.opened.single().typed)
    }

    @Test
    fun ctrlAndAltHoldForOneKey() = runTest {
        val terminal = running()
        terminal.keys.toggleCtrl()
        assertEquals(Modifiers(ctrl = true), terminal.keys.held.value)
        terminal.press(TerminalKey.LEFT)
        assertEquals(Modifiers(), terminal.keys.held.value)
        terminal.press(TerminalKey.LEFT)

        terminal.keys.toggleCtrl()
        terminal.keys.toggleAlt()
        terminal.type('/')
        // A second tap releases the key.
        terminal.keys.toggleAlt()
        terminal.keys.toggleAlt()
        terminal.type('/')
        runCurrent()
        assertEquals("<ctrl+LEFT><LEFT><ctrl+alt+/>/", shells.opened.single().typed)
    }

    @Test
    fun severalLinesArePastedAtOnceIfTheProgramMarksThem() = runTest {
        val terminal = running()
        shells.opened.single().say("$ESC[?2004h$ ")
        runCurrent()
        terminal.paste("one\ntwo\n")
        runCurrent()
        assertNull(terminal.state.value.pasteAsked)
        assertEquals("<paste:one\rtwo\r>",shells.opened.single().typed)
    }

    @Test
    fun severalLinesAreAskedForIfTheProgramDoesNotMarkThem() = runTest {
        val terminal = running()
        val shell = shells.opened.single()
        shell.say("$ ")
        terminal.paste("one\ntwo")
        assertEquals("one\ntwo", terminal.state.value.pasteAsked)
        terminal.answerPaste(false)
        runCurrent()
        assertNull(terminal.state.value.pasteAsked)
        assertEquals("", shell.typed)

        terminal.paste("one\ntwo")
        terminal.answerPaste(true)
        runCurrent()
        assertNull(terminal.state.value.pasteAsked)
        assertEquals("<paste:one\rtwo>", shell.typed)
    }

    @Test
    fun aQuestionAboutAPasteEndsWithItsShell() = runTest {
        val terminal = running()
        terminal.paste("one\ntwo")
        shells.opened.single().exit()
        runCurrent()
        assertNull(terminal.state.value.pasteAsked)
        terminal.start()
        terminal.display.draw(80, 24)
        terminal.answerPaste(true)
        runCurrent()
        assertEquals("", shells.opened.last().typed)
    }

    @Test
    fun exitKeepsTheLastScreenUntilANewShellStarts() = runTest {
        val terminal = running()
        val first = terminal.display
        terminal.keys.toggleCtrl()
        shells.opened.single().say("logout\r\n")
        shells.opened.single().exit()
        runCurrent()
        assertEquals(ShellPhase.Ended("The shell has ended."), terminal.phase)
        assertSame(first, terminal.display)
        assertEquals("logout\r\n", first.shown.toString())
        assertTrue(shells.opened.single().closed)
        assertEquals(Modifiers(), terminal.keys.held.value)

        // Nothing is typed into a shell that has ended, and the tab starts none by itself.
        terminal.press(TerminalKey.UP)
        terminal.paste("ls")
        terminal.open()
        runCurrent()
        assertEquals("", shells.opened.single().typed)
        assertEquals(1, shells.opened.size)

        terminal.start()
        assertNotSame(first, terminal.display)
        terminal.display.draw(80, 24)
        advanceTimeBy(2_000)
        runCurrent()
        assertEquals(ShellPhase.Running, terminal.phase)
        assertTrue(first.closed)
        assertFalse(terminal.display.closed)
    }

    @Test
    fun aLostConnectionEndsTheShell() = runTest {
        val terminal = running()
        shells.opened.single().lose()
        runCurrent()
        val ended = ShellPhase.Ended("The connection to the server ended, and the shell with it.")
        assertEquals(ended, terminal.phase)

        // The controller reports the same after that, or before it.
        terminal.connectionEnded()
        assertEquals(ended, terminal.phase)
        terminal.start()
        terminal.display.draw(80, 24)
        runCurrent()
        terminal.connectionEnded()
        runCurrent()
        assertEquals(ended, terminal.phase)
        assertTrue(shells.opened.last().closed)
    }

    @Test
    fun aConnectionThatEndsWhileTheShellIsOpenedLeavesNone() = runTest {
        val terminal = session()
        terminal.open()
        terminal.display.draw(80, 24)
        terminal.connectionEnded()
        runCurrent()
        assertTrue(shells.opened.single().closed)
        assertTrue(terminal.phase is ShellPhase.Ended)
    }

    @Test
    fun leavingTheServerGivesUpTheScreen() = runTest {
        val terminal = running()
        val display = terminal.display
        terminal.leave()
        assertNull(terminal.state.value.display)
        assertEquals(ShellPhase.Ended("The app disconnected from the server, and the shell ended."), terminal.phase)
        assertTrue(shells.opened.single().closed)
        advanceTimeBy(2_000)
        runCurrent()
        assertTrue(display.closed)
    }

    @Test
    fun leavingWithoutAShellChangesNothing() = runTest {
        val terminal = session()
        terminal.leave()
        terminal.connectionEnded()
        assertEquals(TerminalState(), terminal.state.value)
    }

    @Test
    fun aKeyWithoutATerminalIsRecognised() = runTest {
        shells.failure = TerminalRefused()
        val terminal = session()
        terminal.open()
        terminal.display.draw(80, 24)
        runCurrent()
        assertEquals(TerminalState(ShellPhase.Restricted), terminal.state.value)
        terminal.open()
        assertEquals(ShellPhase.Restricted, terminal.phase)

        // Another connection can have other rights.
        shells.failure = null
        terminal.connectionEnded()
        terminal.open()
        terminal.display.draw(80, 24)
        runCurrent()
        assertEquals(ShellPhase.Running, terminal.phase)
    }

    @Test
    fun anotherFailureNamesItsReason() = runTest {
        shells.failure = IOException("The server refused to open the channel")
        val terminal = session()
        terminal.open()
        terminal.display.draw(80, 24)
        runCurrent()
        assertEquals(
            ShellPhase.Ended("The server opened no shell: The server refused to open the channel"),
            terminal.phase,
        )
    }

    @Test
    fun calusBridgeInPlaceOfAShellIsRecognised() = runTest {
        val terminal = running()
        terminal.paste("ls")
        runCurrent()
        val shell = shells.opened.single()
        // The terminal echoes the line, calu says something on its standard error, and the answer comes in two pieces.
        shell.say("ls\r\n")
        shell.say("calu: ignoring a line that is not JSON (2 characters)\r\n" + BRIDGE_ERROR.take(5))
        shell.say(BRIDGE_ERROR.drop(5) + "\r\n")
        runCurrent()
        assertEquals(TerminalState(ShellPhase.Restricted), terminal.state.value)
        assertTrue(shell.closed)
    }

    @Test
    fun aShellThatPrintsJsonStaysAShell() = runTest {
        val terminal = running()
        val shell = shells.opened.single()
        shell.say("$ ")
        runCurrent()
        terminal.paste("cat log")
        runCurrent()
        shell.say("cat log\r\n$BRIDGE_ERROR\r\n")
        runCurrent()
        assertEquals(ShellPhase.Running, terminal.phase)

        // Also if the user was faster than the first prompt.
        shell.exit()
        runCurrent()
        terminal.start()
        terminal.display.draw(80, 24)
        runCurrent()
        terminal.paste("cat log")
        runCurrent()
        shells.opened.last().say("cat log\r\n$ cat log\r\n$BRIDGE_ERROR\r\n")
        runCurrent()
        assertEquals(ShellPhase.Running, terminal.phase)
    }
}
