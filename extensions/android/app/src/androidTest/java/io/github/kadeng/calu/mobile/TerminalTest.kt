package io.github.kadeng.calu.mobile

import android.content.ClipData
import android.content.ClipboardManager
import android.os.Bundle
import android.os.Parcel
import android.view.KeyEvent
import android.view.View
import android.view.WindowInsets
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsNotSelected
import androidx.compose.ui.test.assertIsSelected
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTouchInput
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.data.TERMINAL_TEXT_SIZE
import io.github.kadeng.calu.mobile.terminal.ShellPhase
import io.github.kadeng.calu.mobile.terminal.TerminalRefused
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeShell
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.ui.Tags
import io.github.kadeng.calu.mobile.ui.TerminalTags
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import kotlin.random.Random

private const val HOST_KEY = "SHA256:Zm9yIHRoZSB0ZXN0cyBvZiB0aGUgc2NyZWVucw"
private const val ESC = "\u001b"

/**
 * The Terminal tab in the app's activity, with the real terminal library and a scripted shell. What a key
 * sends is computed by libvterm, which runs on a device only.
 *
 * The tests replace the content of the device's clipboard.
 */
@RunWith(AndroidJUnit4::class)
class TerminalTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val app = instrumentation.targetContext.applicationContext as CaluApp
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val settings = MemorySettings(ConnectionSettings("buildbox", 22, "kai"))
    private val herd = FakeHerd()
    private lateinit var controller: Controller
    private lateinit var activity: ActivityScenario<MainActivity>

    /** The shell that was opened last. */
    private val shell: FakeShell get() = herd.shells.opened.last()

    /** Start the app connected to the scripted server. */
    @Before
    fun startTheAppOnline() {
        settings.trustHostKey("buildbox", 22, HOST_KEY)
        controller = Controller(settings, FakeVault(), FakeConnector(HOST_KEY, herd, FakeHerd()), RecordingNotifier(), scope)
        app.replaced = controller
        activity = ActivityScenario.launch(MainActivity::class.java)
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()
        await(Tags.TAB_TERMINAL)
    }

    @After
    fun endTheApp() {
        instrumentation.runOnMainSync { controller.disconnect() }
        activity.close()
        scope.cancel()
        app.replaced = null
    }

    /** Open the Terminal tab and wait for the shell, which shows a prompt. */
    private fun openTerminal() {
        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        compose.waitUntil(5_000) { controller.terminal.state.value.phase == ShellPhase.Running }
        shell.say("$ ")
        waitForText("$")
    }

    private fun await(tag: String) =
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty() }

    /** Tap the key labelled [label] above the soft keyboard. */
    private fun tap(label: String) {
        compose.onNodeWithTag(TerminalTags.key(label)).performScrollTo().performClick()
    }

    /** Wait until the shell got exactly [typed] since its start. */
    private fun waitForTyped(typed: String) = try {
        compose.waitUntil(5_000) { shell.typed == typed }
    } catch (late: Throwable) {
        throw AssertionError("typed: ${shell.typed.replace(ESC, "ESC")}, expected: ${typed.replace(ESC, "ESC")}", late)
    }

    private fun waitForText(part: String) = compose.waitUntil(5_000) { part in terminalText(controller) }

    private val clipboard = app.getSystemService(ClipboardManager::class.java)

    /** Put a text on the device's clipboard. */
    private fun copy(text: String) =
        instrumentation.runOnMainSync { clipboard.setPrimaryClip(ClipData.newPlainText("test", text)) }

    /** Run [use] on the main thread with a new connection of a soft keyboard to the terminal. */
    private fun softKeyboard(use: InputConnection.() -> Unit) {
        compose.onNodeWithTag(TerminalTags.DISPLAY).performClick()
        activity.onActivity {
            val view: View = it.currentFocus!!
            val attributes = EditorInfo()
            view.onCreateInputConnection(attributes)!!.use()
        }
    }

    @Test
    fun theKeysAboveTheKeyboardSendWhatATerminalSends() {
        openTerminal()
        for (key in listOf("Esc", "Tab", "←", "↑", "↓", "→", "|", "/", "-", "~", "Home", "End", "PgUp", "PgDn")) tap(key)
        val plain = "$ESC\t$ESC[D$ESC[A$ESC[B$ESC[C|/-~$ESC[H$ESC[F$ESC[5~$ESC[6~"
        waitForTyped(plain)

        // A full-screen program asks for the other form of the arrows.
        shell.say("$ESC[?1h")
        shell.say("ready")
        waitForText("ready")
        tap("↑")
        waitForTyped(plain + "${ESC}OA")
    }

    @Test
    fun ctrlAndAltHoldForTheNextKeyOfAnyKeyboard() {
        openTerminal()
        tap("Ctrl")
        compose.onNodeWithTag(TerminalTags.key("Ctrl")).assertIsSelected()
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_C)
        waitForTyped("\u0003")
        compose.onNodeWithTag(TerminalTags.key("Ctrl")).assertIsNotSelected()

        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_C)
        tap("Alt")
        tap("/")
        tap("Ctrl")
        softKeyboard { commitText("d", 1) }
        tap("Ctrl")
        tap("←")
        waitForTyped("\u0003c$ESC/\u0004$ESC[1;5D")
    }

    @Test
    fun aHardwareKeyboardTypesWithoutATap() {
        openTerminal()
        instrumentation.sendStringSync("Ls /")
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_ENTER)
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_DEL)
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_F5)
        waitForTyped("Ls /\r\u007f$ESC[15~")
    }

    /** A keyboard that composes a word although the terminal asks for none sends it once. */
    @Test
    fun aWordOfASoftKeyboardArrivesOnce() {
        openTerminal()
        softKeyboard {
            commitText("grüße ", 1)
            deleteSurroundingText(1, 0)
            setComposingText("he", 1)
            setComposingText("hel", 1)
            commitText("hello ", 1)
            finishComposingText()
            sendKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_ENTER))
            sendKeyEvent(KeyEvent(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_ENTER))
        }
        waitForTyped("grüße \u007fhello \r")
    }

    @Test
    fun anArrowRepeatsWhileItIsHeld() {
        openTerminal()
        val arrow = compose.onNodeWithTag(TerminalTags.key("←"))
        arrow.performTouchInput { down(center) }
        compose.mainClock.advanceTimeBy(1_000)
        arrow.performTouchInput { up() }
        compose.waitForIdle()
        val left = "$ESC[D"
        val pressed = shell.typed.length / left.length
        assertEquals(left.repeat(pressed), shell.typed)
        assertTrue("pressed $pressed times", pressed in 5..15)

        // A tap after that counts once again.
        tap("←")
        waitForTyped(left.repeat(pressed + 1))
    }

    @Test
    fun backShowsTheFirstTabAndTheShellGoesOn() {
        openTerminal()
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_BACK)
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(TerminalTags.DISPLAY).fetchSemanticsNodes().isEmpty() }
        assertEquals("", shell.typed)
        shell.say("output while another tab is shown\r\n")

        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        await(TerminalTags.DISPLAY)
        waitForText("output while another tab is shown")
        assertEquals(1, herd.shells.opened.size)
    }

    @Test
    fun theShellSurvivesANewActivityAndNothingOfItIsSaved() {
        openTerminal()
        shell.say("the-secret-on-the-screen\r\n")
        waitForText("the-secret-on-the-screen")
        copy("the-secret\nthat is pasted")
        tap("Paste")
        await(Tags.CONFIRM)

        val saved = Bundle()
        activity.onActivity { instrumentation.callActivityOnSaveInstanceState(it, saved) }
        val parcel = Parcel.obtain()
        parcel.writeBundle(saved)
        val bytes = parcel.marshall()
        parcel.recycle()
        assertTrue(bytes.isNotEmpty())
        for (charset in listOf(Charsets.UTF_8, Charsets.UTF_16LE)) {
            assertFalse("the saved state holds the terminal's text", "the-secret" in String(bytes, charset))
            assertFalse("the saved state holds the terminal's text", "the-secret" in String(bytes, 1, bytes.size - 1, charset))
        }

        activity.recreate()
        await(Tags.CONFIRM)
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        waitForTyped("the-secret\rthat is pasted")
        waitForText("the-secret-on-the-screen")
        assertEquals(1, herd.shells.opened.size)
    }

    /** Whether the soft keyboard is on screen. */
    private fun keyboardIsOpen(): Boolean {
        var open = false
        activity.onActivity { open = it.window.decorView.rootWindowInsets.isVisible(WindowInsets.Type.ime()) }
        return open
    }

    @Test
    fun afterAReturnToTheAppNothingIsTypedUntilATap() {
        openTerminal()
        compose.onNodeWithTag(TerminalTags.DISPLAY).performClick()
        compose.waitUntil(10_000) { keyboardIsOpen() }

        activity.moveToState(Lifecycle.State.CREATED)
        shell.say("output while the app is not on screen\r\n")
        activity.moveToState(Lifecycle.State.RESUMED)
        waitForText("output while the app is not on screen")
        // Long enough for a keyboard that would open by itself.
        Thread.sleep(2_000)
        assertFalse(keyboardIsOpen())
        instrumentation.sendStringSync("ls")
        compose.waitForIdle()
        assertEquals("", shell.typed)

        // The clock of the taps stood still. A second tap at once would mark a word.
        compose.mainClock.advanceTimeBy(1_000)
        compose.onNodeWithTag(TerminalTags.DISPLAY).performClick()
        compose.waitUntil(10_000) { keyboardIsOpen() }
        instrumentation.sendStringSync("pwd")
        waitForTyped("pwd")
    }

    @Test
    fun aPasteOfSeveralLinesIsAskedFor() {
        openTerminal()
        copy("one\ntwo\n")
        tap("Paste")
        await(Tags.CANCEL)
        compose.onNodeWithText("Paste 2 lines?").assertIsDisplayed()
        compose.onNodeWithTag(Tags.CANCEL).performClick()
        compose.waitForIdle()
        assertEquals("", shell.typed)

        // A program that marks pasted text gets it at once.
        shell.say("$ESC[?2004hready")
        waitForText("ready")
        copy("one\ntwo\n")
        tap("Paste")
        waitForTyped("$ESC[200~one\rtwo\r$ESC[201~")
    }

    @Test
    fun aProgramReachesNeitherTheClipboardNorAnswersWithATitle() {
        openTerminal()
        copy("what the user copied")
        // A write to the clipboard (OSC 52), the question for it, a title, and the question for that.
        shell.say("$ESC]52;c;c3RvbGVu\u0007$ESC]52;c;?\u0007$ESC]0;rm -rf\u0007$ESC[21t")
        // The answer to a question every terminal answers shows that the ones before were read.
        shell.say("$ESC[6n")
        waitForTyped("$ESC[1;3R")
        var copied = ""
        instrumentation.runOnMainSync { copied = clipboard.primaryClip!!.getItemAt(0).text.toString() }
        assertEquals("what the user copied", copied)
    }

    /**
     * Output that is no text leaves the app alive and the terminal usable after a reset: random bytes, characters
     * that are cut off or not allowed, sequences without an end, long lines, wide characters at the edge, and
     * numbers no terminal has. The size of the terminal changes in between.
     */
    @Test
    fun brokenOutputDoesNotEndTheApp() {
        openTerminal()
        val random = Random(20261227)
        val brokenCharacters = byteArrayOf(-1, -2, -64, -128, -19, -96, -128, -12, -112, -128, -128, -30, -126, -16, -97)
        val sequences = listOf(
            "$ESC[", "$ESC[?", "$ESC[38;2;", "$ESC]0;no end", "$ESC]8;;http://", "$ESC]52;c;", "${ESC}P", "${ESC}_Ga=T;", "$ESC",
            "$ESC[999999999;999999999H", "$ESC[99999999999999999999A", "$ESC[1;999999r", "$ESC[5;2r", "$ESC[65535X", "$ESC[99999b",
            "$ESC[99999@", "$ESC[99999P", "$ESC[99999L", "$ESC[99999M", "$ESC[99999S", "$ESC[99999T", "$ESC[?1049h", "$ESC[?6h",
            "$ESC[" + "1;".repeat(5_000) + "m", "你".repeat(300), "e" + "́".repeat(1_000), "‍🙂️".repeat(200),
        )
        repeat(20) { round ->
            shell.say(random.nextBytes(15_000))
            shell.say(brokenCharacters)
            for (sequence in sequences.shuffled(random)) {
                shell.say(sequence)
                shell.say(brokenCharacters.copyOf(random.nextInt(brokenCharacters.size)))
            }
            shell.say("x".repeat(20_000))
            if (round % 5 == 0) tap(if (round % 10 == 0) "A+" else "A−")
        }
        shell.say("\u0018${ESC}\\${ESC}c$ESC[3Jafter all that\r\n")
        compose.waitUntil(60_000) { "after all that" in terminalText(controller) }
        assertEquals(ShellPhase.Running, controller.terminal.state.value.phase)
        val before = shell.typed
        tap("~")
        waitForTyped("$before~")
    }

    @Test
    fun theSizeOfTheTextChangesTheColumnsAndIsKept() {
        openTerminal()
        val before = shell.sizes.last()
        tap("A+")
        tap("A+")
        compose.waitUntil(5_000) { shell.sizes.last().columns < before.columns }
        assertTrue(shell.sizes.last().rows < before.rows)
        assertEquals(TERMINAL_TEXT_SIZE + 2, settings.terminalTextSize)
        repeat(4) { tap("A−") }
        compose.waitUntil(5_000) { shell.sizes.last().columns > before.columns }
        assertEquals(TERMINAL_TEXT_SIZE - 2, settings.terminalTextSize)
    }

    @Test
    fun aShellThatEndedKeepsItsScreenAndANewOneStartsOnRequest() {
        openTerminal()
        shell.say("logout\r\n")
        shell.exit()
        await(TerminalTags.NEW_SHELL)
        compose.onNodeWithTag(TerminalTags.STATUS).assertTextEquals("The shell has ended.")
        waitForText("logout")

        compose.onNodeWithTag(TerminalTags.NEW_SHELL).performClick()
        compose.waitUntil(5_000) { herd.shells.opened.size == 2 }
        shell.say("second$ ")
        waitForText("second$")
        assertFalse("logout" in terminalText(controller))
        instrumentation.sendStringSync("ls")
        waitForTyped("ls")
    }

    @Test
    fun aLostConnectionEndsTheShellAndTheNextOneStartsNone() {
        openTerminal()
        instrumentation.runOnMainSync { herd.fail("the network changed") }
        await(TerminalTags.NEW_SHELL)
        compose.onNodeWithTag(TerminalTags.STATUS).assertTextContains("The connection to the server ended", substring = true)
        compose.onNodeWithTag(TerminalTags.NEW_SHELL).assertIsNotEnabled()
        waitForText("$")

        instrumentation.runOnMainSync { controller.connect() }
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.LINK_STATUS).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithTag(TerminalTags.NEW_SHELL).assertIsEnabled()
        assertTrue(controller.terminal.state.value.phase is ShellPhase.Ended)
    }

    @Test
    fun afterADisconnectTheTabSaysSoAndHasNoScreenOfTheOldServer() {
        openTerminal()
        val old = shell
        compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
        compose.onNodeWithTag(Tags.DISCONNECT).performClick()
        await(Tags.CONNECT)
        assertTrue(old.closed)

        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()
        await(Tags.TAB_TERMINAL)
        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        compose.onNodeWithTag(TerminalTags.STATUS).assertTextContains("The app disconnected", substring = true)
        assertEquals("", terminalText(controller))
        assertEquals(1, herd.shells.opened.size)
    }

    @Test
    fun aRestrictedKeySaysWhatToChange() {
        herd.shells.failure = TerminalRefused()
        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        await(TerminalTags.STATUS)
        compose.onNodeWithText("No terminal for this key").assertIsDisplayed()
        compose.onNodeWithTag(TerminalTags.STATUS).assertTextContains("~/.ssh/authorized_keys", substring = true)
        // The rest of the app goes on.
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        await(Tags.NEW_SESSION)
    }
}
