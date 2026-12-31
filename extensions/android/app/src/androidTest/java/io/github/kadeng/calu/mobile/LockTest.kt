package io.github.kadeng.calu.mobile

import android.Manifest
import android.content.Context
import android.os.CancellationSignal
import android.os.SystemClock
import android.view.KeyEvent
import android.view.accessibility.AccessibilityNodeInfo
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.Tab
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.lock.AppLock
import io.github.kadeng.calu.mobile.lock.LockWhen
import io.github.kadeng.calu.mobile.lock.UnlockPrompt
import io.github.kadeng.calu.mobile.terminal.ShellPhase
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.FakeWeb
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.ui.Tags
import io.github.kadeng.calu.mobile.ui.TerminalTags
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

private const val HOST_KEY = "SHA256:Zm9yIHRoZSB0ZXN0cyBvZiB0aGUgc2NyZWVucw"

/**
 * The real activity with its lock, against a scripted server and a scripted check in the place of Android's.
 * The tests that read the terminal's text replace the content of the device's clipboard.
 */
@RunWith(AndroidJUnit4::class)
class LockTest {
    /** Android's check, answered by the test. */
    private class ScriptedPrompt : UnlockPrompt {
        /** Whether the phone has a screen lock. */
        var secure = true

        /** What the checks were for, in order. */
        val asked = mutableListOf<String>()

        /** Answers the check that is open; null while none is. */
        var answer: ((Boolean, String) -> Unit)? = null

        override fun canAsk() = secure

        /** How many checks were taken off the screen. */
        var cancelled = 0

        override fun ask(context: Context, title: String, cancel: CancellationSignal, onResult: (Boolean, String) -> Unit) {
            asked += title
            cancel.setOnCancelListener { cancelled++ }
            answer = { passed, why ->
                answer = null
                onResult(passed, why)
            }
        }
    }

    @get:Rule
    val compose = createEmptyComposeRule()

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val app = instrumentation.targetContext.applicationContext as CaluApp
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val settings = MemorySettings(ConnectionSettings("buildbox", 22, "kai"))
    private val herd = FakeHerd()
    private val notifier = RecordingNotifier()
    private val prompt = ScriptedPrompt()
    private var clock = 0L
    private lateinit var controller: Controller
    private lateinit var activity: ActivityScenario<MainActivity>
    private val earlier = app.prompt

    /**
     * Prepare each test: a controller that is connected to a scripted server takes the place of the app's own,
     * and [prompt] the place of Android's check.
     *
     * The app gets the permission to post notifications, which stays granted on the device, so that Android's
     * question does not cover the screens. The settings trust the server's host key. The server has one
     * running session, "release", and one step that waits, "git push origin main". [endTheApp] disconnects
     * and gives the app its own controller and check back.
     */
    @Before
    fun prepareAppWithScriptedServerAndCheck() {
        instrumentation.uiAutomation.grantRuntimePermission(app.packageName, Manifest.permission.POST_NOTIFICATIONS)
        settings.trustHostKey("buildbox", 22, HOST_KEY)
        herd.allSessions += session("a", name = "release")
        herd.open += escalation(1, about = "git push origin main")
        instrumentation.runOnMainSync {
            controller = Controller(settings, FakeVault(), FakeConnector(HOST_KEY, herd), notifier, scope)
            controller.connect()
        }
        app.replaced = controller
        app.prompt = prompt
    }

    /** Start the app's activity as a new process does. */
    private fun start() {
        app.replacedLock = AppLock(settings, prompt::canAsk) { clock }
        activity = ActivityScenario.launch(MainActivity::class.java)
        compose.waitForIdle()
    }

    @After
    fun endTheApp() {
        instrumentation.runOnMainSync { controller.disconnect() }
        activity.close()
        scope.cancel()
        app.replaced = null
        app.replacedLock = null
        app.prompt = earlier
    }

    /** Answer the open check. */
    private fun answer(passed: Boolean, why: String = "") {
        instrumentation.runOnMainSync { prompt.answer!!(passed, why) }
        compose.waitForIdle()
    }

    /** Leave the app for another one and come back. */
    private fun leaveAndReturn() {
        activity.moveToState(Lifecycle.State.CREATED)
        activity.moveToState(Lifecycle.State.RESUMED)
        compose.waitForIdle()
    }

    /** Whether a screen reader finds [text] in the active window. Other windows are not searched. */
    private fun readable(text: String): Boolean {
        instrumentation.waitForIdleSync()
        Thread.sleep(300)
        val automation = instrumentation.uiAutomation
        automation.clearCache()
        fun AccessibilityNodeInfo?.has(): Boolean = this != null &&
            (this.text?.contains(text) == true || contentDescription?.contains(text) == true || (0 until childCount).any { getChild(it).has() })
        return automation.rootInActiveWindow.has()
    }

    private fun shows(tag: String) = compose.onAllNodesWithTag(tag).fetchSemanticsNodes().isNotEmpty()

    @Test
    fun theAppOpensOnlyAfterTheCheckAndIsNotAskedForInALoop() {
        start()
        assertEquals(listOf("Unlock calu"), prompt.asked)
        assertTrue(readable("calu is locked"))
        assertFalse(readable("git push"))
        // What arrives now is announced: nobody sees the list.
        instrumentation.runOnMainSync { herd.add(escalation(2)) }
        compose.waitUntil(5_000) { 2 in notifier.posted }

        answer(passed = false, why = "Too many attempts. Try again later.")
        compose.onNodeWithText("Too many attempts. Try again later.").assertIsDisplayed()
        compose.waitForIdle()
        assertEquals(1, prompt.asked.size)
        compose.onNodeWithTag(Tags.UNLOCK).performClick()
        assertEquals(2, prompt.asked.size)
        answer(passed = false)
        assertFalse(readable("git push"))
        compose.onNodeWithTag(Tags.UNLOCK).performClick()
        answer(passed = true)
        compose.waitUntil(5_000) { readable("git push") }
        assertFalse(readable("calu is locked"))
    }

    @Test
    fun comingBackLocksAndWhatWasOpenIsThereAgain() {
        start()
        answer(passed = true)
        compose.onNodeWithTag(Tags.TAB_SESSIONS).performClick()
        compose.waitUntil(5_000) { shows(Tags.NEW_SESSION) }
        // A dialog is a window of its own.
        compose.onNodeWithTag(Tags.NEW_SESSION).performClick()
        compose.type(compose.onNodeWithTag(Tags.NEW_DIRECTORY), "~/work/api")

        leaveAndReturn()
        assertEquals(2, prompt.asked.size)
        assertFalse(readable("New session"))
        assertFalse(readable("~/work/api"))
        assertTrue(readable("calu is locked"))
        answer(passed = true)
        assertTrue(readable("~/work/api"))
        compose.onNodeWithTag(Tags.NEW_DIRECTORY).assertTextContains("~/work/api")
        compose.onNodeWithTag(Tags.CANCEL).performClick()

        // Neither back nor a question of the connection reaches the app's screens while it is locked.
        compose.waitUntil(5_000) { shows(Tags.session("a")) }
        compose.onNodeWithTag(Tags.session("a")).performClick()
        compose.waitUntil(5_000) { controller.state.value.chat != null && shows(Tags.CHAT_INPUT) }
        leaveAndReturn()
        instrumentation.uiAutomation.executeShellCommand("input keyevent KEYCODE_BACK").close()
        Thread.sleep(1_000)
        assertNotNull(controller.state.value.chat)
        assertTrue("the activity is left, not ended", activity.state != Lifecycle.State.DESTROYED)
    }

    @Test
    fun aQuestionOfTheConnectionWaitsForTheUnlock() {
        start()
        instrumentation.runOnMainSync { herd.fail("the network changed") }
        // The next connection goes to a server whose host key is not trusted yet, so the app asks about it.
        settings.connection = ConnectionSettings("otherbox", 22, "kai")
        instrumentation.runOnMainSync { controller.networkAvailable() }
        compose.waitUntil(5_000) { controller.state.value.link is Link.HostKey }
        assertFalse(readable("Trust"))
        assertTrue(readable("calu is locked"))
        answer(passed = true)
        compose.waitUntil(5_000) { readable("Trust this server?") }
    }

    @Test
    fun aWebPageKeepsWhatWasTypedOverTheLock() {
        FakeWeb("<!doctype html><title>page</title><textarea id=text></textarea>").use { web ->
            herd.web = { web.dial() }
            start()
            answer(passed = true)
            instrumentation.runOnMainSync { controller.openWeb() }
            compose.waitForPage("!!document.getElementById('text')")
            inPage("document.getElementById('text').value = 'half a rule'")
            leaveAndReturn()
            assertTrue(readable("calu is locked"))
            answer(passed = true)
            assertEquals("\"half a rule\"", inPage("document.getElementById('text').value"))
            assertEquals(1, web.requests.count { it.line.startsWith("GET / ") })
        }
    }

    /**
     * The shell of the terminal goes on behind the lock, and its output is there after the unlock. No key, no
     * paste and no text of a soft keyboard reaches it before, and the keyboard does not stay open.
     */
    @Test
    fun aShellGoesOnBehindTheLockAndTakesNothing() {
        start()
        answer(passed = true)
        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        compose.waitUntil(5_000) { controller.terminal.state.value.phase == ShellPhase.Running }
        val shell = herd.shells.opened.single()
        shell.say("before the lock\r\n")
        compose.waitUntil(5_000) { "before the lock" in terminalText(controller) }
        compose.onNodeWithTag(TerminalTags.DISPLAY).performClick()
        compose.waitUntil(10_000) { keyboardIsOpen() }

        activity.moveToState(Lifecycle.State.CREATED)
        shell.say("in the background\r\n")
        activity.moveToState(Lifecycle.State.RESUMED)
        compose.waitForIdle()
        assertTrue(readable("calu is locked"))
        shell.say((1..200).joinToString("") { "line $it behind the lock\r\n" })
        // Long enough for a keyboard that would open by itself.
        Thread.sleep(2_000)
        assertFalse(keyboardIsOpen())
        assertFalse(readable("behind the lock"))
        instrumentation.sendStringSync("ls")
        instrumentation.sendKeyDownUpSync(KeyEvent.KEYCODE_DPAD_UP)
        val down = SystemClock.uptimeMillis()
        val paste = KeyEvent.META_CTRL_ON or KeyEvent.META_CTRL_LEFT_ON or KeyEvent.META_SHIFT_ON or KeyEvent.META_SHIFT_LEFT_ON
        for (action in listOf(KeyEvent.ACTION_DOWN, KeyEvent.ACTION_UP)) {
            instrumentation.sendKeySync(KeyEvent(down, SystemClock.uptimeMillis(), action, KeyEvent.KEYCODE_V, 0, paste))
        }
        compose.waitForIdle()
        assertEquals("", shell.typed)
        assertFalse(shell.closed)
        assertTrue(controller.state.value.link is Link.Online)

        answer(passed = true)
        val text = terminalText(controller)
        for (line in listOf("before the lock", "in the background", "line 1 behind", "line 200 behind")) assertTrue(line, line in text)
        Thread.sleep(1_000)
        assertFalse(keyboardIsOpen())
        assertEquals("", shell.typed)
        // The clock of the taps stood still. A second tap at once would mark a word.
        compose.mainClock.advanceTimeBy(1_000)
        compose.onNodeWithTag(TerminalTags.DISPLAY).performClick()
        compose.waitUntil(10_000) { keyboardIsOpen() }
        instrumentation.sendStringSync("pwd")
        compose.waitUntil(5_000) { shell.typed == "pwd" }
    }

    /** Android makes the activity anew after it ended it for lack of memory; the shell and the question outlive it. */
    @Test
    fun aDialogThatIsBuiltAnewDoesNotOpenAboveTheLock() {
        start()
        answer(passed = true)
        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        compose.waitUntil(5_000) { controller.terminal.state.value.phase == ShellPhase.Running }
        val shell = herd.shells.opened.single()
        instrumentation.runOnMainSync { controller.terminal.paste("rm -r a\nrm -r b\n") }
        compose.waitUntil(5_000) { readable("Paste 2 lines?") }

        activity.moveToState(Lifecycle.State.CREATED)
        activity.recreate()
        activity.moveToState(Lifecycle.State.RESUMED)
        compose.waitForIdle()
        assertTrue(readable("calu is locked"))
        assertFalse(shows(Tags.CONFIRM))
        assertEquals("", shell.typed)

        answer(passed = true)
        compose.waitUntil(5_000) { readable("Paste 2 lines?") }
        compose.onNodeWithTag(Tags.CONFIRM).performClick()
        compose.waitUntil(5_000) { "rm -r b" in shell.typed }
    }

    /** In the background the screen goes on holding the picture of the terminal, which is given up meanwhile. */
    @Test
    fun aTerminalThatEndsBehindTheLockLeavesTheAppUsable() {
        start()
        answer(passed = true)
        compose.onNodeWithTag(Tags.TAB_TERMINAL).performClick()
        compose.waitUntil(5_000) { controller.terminal.state.value.phase == ShellPhase.Running }
        herd.shells.opened.single().say("a screen of the old server\r\n")
        compose.waitUntil(5_000) { "old server" in terminalText(controller) }

        activity.moveToState(Lifecycle.State.CREATED)
        instrumentation.runOnMainSync { controller.disconnect() }
        Thread.sleep(2_000)
        activity.moveToState(Lifecycle.State.RESUMED)
        answer(passed = true)
        compose.waitUntil(5_000) { shows(Tags.CONNECT) }
        assertFalse(readable("old server"))
    }

    @Test
    fun aCheckThatAndroidNeverAnswersCanBeAskedForAgain() {
        start()
        val lost = prompt.answer!!
        // Coming back does not ask over it: on some phones the check itself hides the app.
        leaveAndReturn()
        assertEquals(1, prompt.asked.size)
        compose.onNodeWithTag(Tags.UNLOCK).performClick()
        compose.waitForIdle()
        assertEquals(2 to 1, prompt.asked.size to prompt.cancelled)
        val present = prompt.answer!!
        instrumentation.runOnMainSync { lost(true, "") }
        assertTrue("the answer to the check before", readable("calu is locked"))
        instrumentation.runOnMainSync { present(true, "") }
        compose.waitUntil(5_000) { readable("git push") }
    }

    @Test
    fun aScreenLockThatIsSetUpMeanwhileCounts() {
        prompt.secure = false
        start()
        compose.waitUntil(5_000) { readable("git push") }
        activity.moveToState(Lifecycle.State.CREATED)
        prompt.secure = true
        activity.moveToState(Lifecycle.State.STARTED)
        compose.waitForIdle()
        assertFalse(readable("git push"))
        activity.moveToState(Lifecycle.State.RESUMED)
        assertTrue(readable("calu is locked"))
    }

    @Test
    fun aStepThatIsAskedForFromOutsideIsShownAfterTheUnlock() {
        start()
        compose.waitUntil(5_000) { controller.state.value.waiting.isNotEmpty() }
        instrumentation.runOnMainSync { controller.openStep(1) }
        assertFalse(readable("git push"))
        answer(passed = true)
        compose.waitUntil(5_000) { readable("Why calu asks") }
    }

    @Test
    fun aWeakerChoiceNeedsTheCheckAndAStricterOneDoesNot() {
        start()
        answer(passed = true)
        instrumentation.runOnMainSync { controller.showTab(Tab.SETTINGS) }
        compose.waitUntil(5_000) { shows(Tags.lockWhen("NEVER")) }
        fun choose(choice: LockWhen) = compose.onNodeWithTag(Tags.lockWhen(choice.name)).performScrollTo().performClick()

        choose(LockWhen.NEVER)
        assertEquals("Change the lock of calu", prompt.asked.last())
        answer(passed = false)
        assertEquals(LockWhen.EVERY_TIME, settings.lockWhen)
        choose(LockWhen.NEVER)
        answer(passed = true)
        assertEquals(LockWhen.NEVER, settings.lockWhen)
        val asked = prompt.asked.size
        leaveAndReturn()
        assertTrue(shows(Tags.lockWhen("NEVER")))
        choose(LockWhen.ONCE)
        assertEquals(LockWhen.ONCE, settings.lockWhen)
        leaveAndReturn()
        assertEquals("the user is in the app since it started", asked, prompt.asked.size)
        assertNull(prompt.answer)
    }

    @Test
    fun withoutAScreenLockTheAppOpensAndTheSettingSaysWhy() {
        prompt.secure = false
        start()
        assertEquals(emptyList<String>(), prompt.asked)
        instrumentation.runOnMainSync { controller.showTab(Tab.SETTINGS) }
        compose.waitUntil(5_000) { shows(Tags.NO_SCREEN_LOCK) }
        compose.onNodeWithTag(Tags.NO_SCREEN_LOCK).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Set up a screen lock").performScrollTo().assertIsDisplayed()
    }
}
