package io.github.kadeng.calu.mobile

import android.Manifest
import android.accessibilityservice.AccessibilityServiceInfo
import android.app.Notification
import android.app.NotificationManager
import android.app.UiAutomation
import android.content.Context
import android.os.ParcelFileDescriptor
import android.service.notification.StatusBarNotification
import android.view.accessibility.AccessibilityNodeInfo
import androidx.compose.ui.test.junit4.v2.createEmptyComposeRule
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.notify.CHANNEL_CONNECTION
import io.github.kadeng.calu.mobile.notify.CHANNEL_ESCALATIONS
import io.github.kadeng.calu.mobile.notify.CONNECTION_NOTIFICATION
import io.github.kadeng.calu.mobile.notify.EscalationNotifier
import io.github.kadeng.calu.mobile.notify.NEEDS_USER_NOTIFICATION
import io.github.kadeng.calu.mobile.notify.STEPS_NOTIFICATION
import io.github.kadeng.calu.mobile.ssh.ChangedHostKey
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.FakeWeb
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.ui.Tags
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

private const val HOST_KEY = "SHA256:Zm9yIHRoZSB0ZXN0cyBvZiB0aGUgc2NyZWVucw"

/**
 * The test runs the app's activity, its watch service and its Android notifications against a
 * scripted server. The real [MainActivity] shows a controller that the test put into
 * [CaluApp], and the notifications are read back from Android.
 */
@RunWith(AndroidJUnit4::class)
class NotificationsTest {
    @get:Rule
    val compose = createEmptyComposeRule()

    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val app = instrumentation.targetContext.applicationContext as CaluApp
    private val manager = app.getSystemService(NotificationManager::class.java)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val settings = MemorySettings(ConnectionSettings("buildbox", 22, "kai"))
    private val herd = FakeHerd()
    private var phoneLocked = false
    private val connector = FakeConnector(HOST_KEY, herd)
    private lateinit var controller: Controller
    private lateinit var activity: ActivityScenario<MainActivity>

    /**
     * Grants the notification permission, cancels the app's notifications, trusts the test
     * host and starts the app connected to the scripted server.
     */
    @Before
    fun startTheAppOnline() {
        instrumentation.uiAutomation.grantRuntimePermission(app.packageName, Manifest.permission.POST_NOTIFICATIONS)
        manager.cancelAll()
        settings.trustHostKey("buildbox", 22, HOST_KEY)
        controller = Controller(settings, FakeVault(), connector, EscalationNotifier(app, { phoneLocked }) { true }, scope)
        app.replaced = controller
        activity = ActivityScenario.launch(MainActivity::class.java)
        compose.onNodeWithTag(Tags.CONNECT).performScrollTo().performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.TAB_WAITING).fetchSemanticsNodes().isNotEmpty() }
    }

    /** Disconnects, closes the activity, stops the test's scope and cancels the app's notifications. */
    @After
    fun endTheApp() {
        instrumentation.runOnMainSync { controller.disconnect() }
        activity.close()
        scope.cancel()
        app.replaced = null
        manager.cancelAll()
    }

    /** [node] and everything below it. */
    private fun nodes(node: AccessibilityNodeInfo): Sequence<AccessibilityNodeInfo> =
        sequenceOf(node) + (0 until node.childCount).asSequence().mapNotNull(node::getChild).flatMap(::nodes)

    /** Remove the notification with [text] as the user does: open the notifications, and dismiss it there. */
    private fun dismiss(text: String) {
        val device = instrumentation.uiAutomation
        // Only with this flag the windows of the system are there, too.
        device.serviceInfo = device.serviceInfo.apply { flags = flags or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS }
        shell("cmd statusbar expand-notifications")
        try {
            eventually("the notification \"$text\" was dismissed") {
                // Android's own search by text does not find the texts of a notification.
                val found = device.windows.asSequence().mapNotNull { it.root }.flatMap(::nodes)
                    .firstOrNull { it.text?.toString() == text }
                generateSequence(found) { it.parent }
                    .firstOrNull { AccessibilityNodeInfo.AccessibilityAction.ACTION_DISMISS in it.actionList }
                    ?.performAction(AccessibilityNodeInfo.ACTION_DISMISS) == true
            }
        } finally {
            shell("cmd statusbar collapse")
        }
    }

    /** The app's notification with [id], once Android shows it; null if it does not within some [seconds]. */
    private fun shown(id: Int, seconds: Int = 5): StatusBarNotification? {
        repeat(10 * seconds) {
            manager.activeNotifications.firstOrNull { it.id == id }?.let { return it }
            Thread.sleep(100)
        }
        return null
    }

    /** Wait until [condition] holds, at most 5 s; fail the test with [what] if it does not. */
    private fun eventually(what: String, condition: () -> Boolean) {
        repeat(50) {
            if (condition()) return
            Thread.sleep(100)
        }
        throw AssertionError("not within 5 s: $what")
    }

    private fun StatusBarNotification.text(): String =
        notification.extras.getCharSequence(Notification.EXTRA_TEXT).toString()

    private fun StatusBarNotification.title(): String =
        notification.extras.getCharSequence(Notification.EXTRA_TITLE).toString()

    /** The service's notification, which Android shows up to 10 s after the service started. */
    private fun shownConnection(): StatusBarNotification = shown(CONNECTION_NOTIFICATION, seconds = 15)!!

    @Test
    fun watchServiceShowsTheConnection() {
        val posted = shownConnection()
        assertEquals(CHANNEL_CONNECTION, posted.notification.channelId)
        assertEquals("Connected.", posted.text())
        assertFalse("the user can swipe it away", posted.isOngoing)
        assertEquals(NotificationManager.IMPORTANCE_LOW, manager.getNotificationChannel(CHANNEL_CONNECTION).importance)

        instrumentation.runOnMainSync { herd.add(escalation(1)) }
        eventually("the notification counts the step") {
            shown(CONNECTION_NOTIFICATION)?.text() == "Connected. 1 step waits for you."
        }

        instrumentation.runOnMainSync { controller.disconnect() }
        eventually("the notification is gone after the disconnect") {
            manager.activeNotifications.none { it.id == CONNECTION_NOTIFICATION }
        }
    }

    /** The user can leave the app before the connection is there, and Android starts no such service from outside the app. */
    @Test
    fun theServiceStartsWithTheAttemptToConnect() {
        instrumentation.runOnMainSync { controller.disconnect() }
        eventually("the service has ended") { manager.activeNotifications.none { it.id == CONNECTION_NOTIFICATION } }
        connector.answers = false
        instrumentation.runOnMainSync { controller.connect() }
        assertEquals("Connecting.", shownConnection().text())
    }

    /** The service goes on without its notification: a lost connection comes back, and with it a step that came meanwhile. */
    @Test
    fun aNotificationOfTheServiceThatWasSwipedAwayStaysAwayAndStepsAreStillNotified() {
        shownConnection()
        activity.moveToState(Lifecycle.State.CREATED)
        dismiss("Connected.")
        eventually("it is gone") { manager.activeNotifications.none { it.id == CONNECTION_NOTIFICATION } }

        connector.herds.add(FakeHerd().apply { open.add(escalation(5)) })
        instrumentation.runOnMainSync {
            herd.fail("the network changed")
            controller.networkAvailable()
        }
        shown(1_005)!!
        assertEquals(1, controller.state.value.waiting.size)
        Thread.sleep(1_000)
        assertTrue(manager.activeNotifications.none { it.id == CONNECTION_NOTIFICATION })
    }

    @Test
    fun offScreenStepIsNotified() {
        // On screen: the list shows the step, Android shows nothing.
        instrumentation.runOnMainSync { herd.add(escalation(1, about = "git push origin main")) }
        eventually("the list holds the step") { controller.state.value.waiting.size == 1 }
        assertTrue(manager.activeNotifications.none { it.id == 1_001 })

        activity.moveToState(Lifecycle.State.CREATED)
        phoneLocked = true
        instrumentation.runOnMainSync {
            herd.add(
                escalation(
                    2,
                    about = "./deploy.sh production",
                    reason = "It changes production.",
                    where = "buildbox:/srv/shop",
                ),
            )
        }
        val posted = shown(1_002)!!
        assertEquals(CHANNEL_ESCALATIONS, posted.notification.channelId)
        assertEquals("buildbox:/srv/shop", posted.title())
        assertEquals("./deploy.sh production\nIt changes production.", posted.text())

        // The phone's lock screen shows how many steps wait, and no command or project.
        assertEquals(Notification.VISIBILITY_SECRET, posted.notification.visibility)
        val head = shown(STEPS_NOTIFICATION)!!
        assertEquals(Notification.VISIBILITY_PUBLIC, head.notification.visibility)
        assertEquals("calu" to "1 new step waits for you.", head.title() to head.text())

        // Decided elsewhere: its notification goes away.
        instrumentation.runOnMainSync { herd.remove(2) }
        eventually("the notification of a decided step is removed") {
            manager.activeNotifications.none { it.id == 1_002 || it.id == STEPS_NOTIFICATION }
        }
    }

    @Test
    fun aTapOnANotificationOpensItsStep() {
        activity.moveToState(Lifecycle.State.CREATED)
        instrumentation.runOnMainSync {
            herd.add(escalation(1, about = "git push origin main"))
            herd.add(escalation(2, about = "./deploy.sh production"))
        }
        // The later one is there too when the earlier one is tapped: each opens its own step.
        shown(1_002)!!
        val tap = shown(1_001)!!.notification.contentIntent
        instrumentation.uiAutomation.adoptShellPermissionIdentity()
        try {
            tap.send()
        } finally {
            instrumentation.uiAutomation.dropShellPermissionIdentity()
        }
        eventually("the step is open") { controller.state.value.step?.escalation?.id == 1 }
        compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.STEP_VIEW).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test
    fun aConnectionThatNeedsTheUserIsAnnouncedUntilTheAppIsOpened() {
        activity.moveToState(Lifecycle.State.CREATED)
        connector.failure = ChangedHostKey(HOST_KEY, "SHA256:other")
        instrumentation.runOnMainSync {
            herd.fail("the network changed")
            controller.networkAvailable()
        }
        val posted = shown(NEEDS_USER_NOTIFICATION)!!
        assertEquals("calu is not connected", posted.title())
        assertEquals(
            "The server's host key has to be confirmed.\nUntil then you hear of no step that waits.",
            posted.text(),
        )
        val channel = manager.getNotificationChannel(posted.notification.channelId)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, channel.importance)

        activity.moveToState(Lifecycle.State.RESUMED)
        eventually("the notification is gone") { manager.activeNotifications.none { it.id == NEEDS_USER_NOTIFICATION } }
    }

    @Test
    fun theWebInterfaceKeepsWhatWasTypedWhenThePhoneIsTurnedAndGetsDark() {
        val page = "<!doctype html><meta name=viewport content='width=device-width'><title>page</title><textarea id=text></textarea>"
        val dark = "matchMedia('(prefers-color-scheme: dark)').matches"
        FakeWeb(page).use { web ->
            herd.web = { web.dial() }
            try {
                instrumentation.runOnMainSync { controller.openWeb() }
                compose.waitForPage("!!document.getElementById('text') && innerWidth < innerHeight && !$dark")
                inPage("document.getElementById('text').value = 'half a rule'")

                instrumentation.uiAutomation.setRotation(UiAutomation.ROTATION_FREEZE_90)
                compose.waitForPage("innerWidth > innerHeight")
                shell("cmd uimode night yes")
                compose.waitForPage(dark)
                assertEquals("\"half a rule\"", inPage("document.getElementById('text').value"))
                assertEquals(1, web.requests.count { it.line.startsWith("GET / ") })

                // A step that waits is said above the page and shown over it; the page is there again after it.
                instrumentation.runOnMainSync { herd.add(escalation(1)) }
                compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.SHOW_WAITING).fetchSemanticsNodes().isNotEmpty() }
                compose.onNodeWithTag(Tags.SHOW_WAITING).performClick()
                compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.STEP_VIEW).fetchSemanticsNodes().isNotEmpty() }
                pressBack()
                compose.waitUntil(5_000) { compose.onAllNodesWithTag(Tags.STEP_VIEW).fetchSemanticsNodes().isEmpty() }
                assertEquals("\"half a rule\"", inPage("document.getElementById('text').value"))
            } finally {
                shell("cmd uimode night no")
                instrumentation.uiAutomation.setRotation(UiAutomation.ROTATION_UNFREEZE)
            }
        }
    }

    /** Run a command as `adb shell` does, and wait for its end. */
    private fun shell(command: String) {
        ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command)).use { it.readBytes() }
    }

    @Test
    fun mutedStepIsSilentAndLaterOnesNotify() {
        activity.moveToState(Lifecycle.State.CREATED)
        instrumentation.runOnMainSync {
            controller.mute(MUTED_FOREVER)
            herd.add(escalation(3))
        }
        eventually("the list holds the step") { controller.state.value.waiting.size == 1 }
        Thread.sleep(500)
        assertTrue(manager.activeNotifications.none { it.id == 1_003 })

        instrumentation.runOnMainSync {
            controller.mute(0)
            herd.add(escalation(4))
        }
        assertEquals("rm -rf build\nThe command deletes files.", shown(1_004)!!.text())
        assertTrue(manager.activeNotifications.none { it.id == 1_003 })
    }

    @Test
    fun aNotificationOfAnEarlierProcessIsRemovedOnceItsStepIsDecided() {
        shownConnection()
        instrumentation.waitForIdleSync()
        activity.moveToState(Lifecycle.State.CREATED)
        // Another notifier posts them, so the app's own one does not know of them.
        val earlier = EscalationNotifier(app) { true }
        earlier.escalation(escalation(7))
        earlier.escalation(escalation(8))
        shown(1_007)!!
        shown(1_008)!!

        // The next report of the server names step 8 only.
        instrumentation.runOnMainSync { herd.add(escalation(8)) }
        eventually("the notification of the decided step is removed") {
            manager.activeNotifications.none { it.id == 1_007 }
        }
        shown(1_008)!!
        shown(CONNECTION_NOTIFICATION)!!
    }
}
