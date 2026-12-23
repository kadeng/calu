package io.github.kadeng.calu.mobile

import android.Manifest
import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import android.service.notification.StatusBarNotification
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
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.escalation
import io.github.kadeng.calu.mobile.ui.Tags
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.assertEquals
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
        controller = Controller(settings, FakeVault(), FakeConnector(HOST_KEY, herd), EscalationNotifier(app), scope)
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

    /** The app's notification with [id], once Android shows it; null if it does not within 5 s. */
    private fun shown(id: Int): StatusBarNotification? {
        repeat(50) {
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

    @Test
    fun watchServiceShowsTheConnection() {
        val ongoing = shown(CONNECTION_NOTIFICATION)!!
        assertEquals(CHANNEL_CONNECTION, ongoing.notification.channelId)
        assertEquals("Connected. Nothing waits.", ongoing.text())
        assertTrue(ongoing.isOngoing)

        instrumentation.runOnMainSync { herd.add(escalation(1)) }
        eventually("the ongoing notification counts the step") {
            shown(CONNECTION_NOTIFICATION)?.text() == "Connected. 1 step waits for you."
        }

        instrumentation.runOnMainSync { controller.disconnect() }
        eventually("the ongoing notification is gone after the disconnect") {
            manager.activeNotifications.none { it.id == CONNECTION_NOTIFICATION }
        }
    }

    @Test
    fun offScreenStepIsNotified() {
        // On screen: the list shows the step, Android shows nothing.
        instrumentation.runOnMainSync { herd.add(escalation(1, about = "git push origin main")) }
        eventually("the list holds the step") { controller.state.value.waiting.size == 1 }
        assertTrue(manager.activeNotifications.none { it.id == 1_001 })

        activity.moveToState(Lifecycle.State.CREATED)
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

        // Decided elsewhere: its notification goes away.
        instrumentation.runOnMainSync { herd.remove(2) }
        eventually("the notification of a decided step is removed") {
            manager.activeNotifications.none { it.id == 1_002 }
        }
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
        shown(CONNECTION_NOTIFICATION)!!
        instrumentation.waitForIdleSync()
        activity.moveToState(Lifecycle.State.CREATED)
        // Another notifier posts them, so the app's own one does not know of them.
        val earlier = EscalationNotifier(app)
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
