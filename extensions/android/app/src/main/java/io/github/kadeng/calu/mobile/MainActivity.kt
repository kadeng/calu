package io.github.kadeng.calu.mobile

import android.Manifest
import android.app.NotificationManager
import android.app.admin.DevicePolicyManager
import android.content.Intent
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import android.os.CancellationSignal
import android.provider.Settings
import android.view.View
import android.view.WindowInsets
import android.view.WindowManager.LayoutParams.FLAG_SECURE
import android.view.inspector.WindowInspector
import android.widget.FrameLayout
import androidx.activity.ComponentActivity
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.ComposeView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.setViewTreeLifecycleOwner
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.Tab
import io.github.kadeng.calu.mobile.lock.AppLock
import io.github.kadeng.calu.mobile.lock.LockWhen
import io.github.kadeng.calu.mobile.notify.WatchService
import io.github.kadeng.calu.mobile.notify.stepOf
import io.github.kadeng.calu.mobile.ui.CaluScreen
import io.github.kadeng.calu.mobile.ui.LockCard
import io.github.kadeng.calu.mobile.ui.LockScreen
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * The app's one screen. It shows the controller of [CaluApp] and tells it while the screen is
 * visible and not locked. When the user connects while the screen is visible, and each time the
 * screen becomes visible while the user wants a connection, it starts the [WatchService], which
 * keeps the app's process alive off screen. It does not wait until the connection is online. From
 * Android 13 on the activity also asks for the permission to post notifications if the app does not
 * have it, once the connection is online and the app is not locked. Android itself
 * stops showing that question after the user refused it twice. Android 12 has no such
 * permission: an app may post notifications until the user turns them off in the settings.
 *
 * When the screen becomes visible while the connection is online, the activity also has the
 * controller read the lists from the server again. A tap on the notification about a step opens
 * that step.
 *
 * Android does not make the activity anew when the phone is turned or changes to dark mode
 * (`configChanges` in the manifest): the web view would lose its page and what was typed there.
 *
 * While the [AppLock] is locked the activity shows [LockScreen] and asks for Android's check once each
 * time it comes to the screen. The app's screens stay as they are below it, so that a page, a draft or
 * a terminal is there again afterwards, but as if the app were in the background: they are not
 * drawn, get no input and no focus, are unknown to a screen reader, follow no state and
 * take no "back" ([follow]).
 */
class MainActivity : ComponentActivity() {
    private var notificationsAllowed by mutableStateOf(true)

    /** What Android said about the last check; "" for nothing. */
    private var failure by mutableStateOf("")

    /** Takes Android's check off the screen; null while none is there. */
    private var asking: CancellationSignal? = null

    /** Whether the app was open since this activity was made. Its screens are built only then, see [onCreate]. */
    private var opened by mutableStateOf(false)

    /** Whether the check is to be asked for when the locked app is next on the screen; it is not asked for in a loop. */
    private var due = true

    private lateinit var screens: View
    private lateinit var curtain: View

    /** The lifecycle of the app's screens: the activity's own, but at most "created" while the app is locked. */
    private val screensOwner = object : LifecycleOwner {
        override val lifecycle = LifecycleRegistry(this)
    }

    private val controller: Controller get() = (application as CaluApp).controller
    private val lock: AppLock get() = (application as CaluApp).lock

    private val askNotifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            notificationsAllowed = granted
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        // An activity that is made anew has the intent of its first start, which was followed then.
        if (savedInstanceState == null) stepOf(intent)?.let(controller::openStep)
        screens = ComposeView(this).apply {
            setViewTreeLifecycleOwner(screensOwner)
            setContent {
                // Built while the app is locked, a dialog of the screens would open a window above the lock screen.
                if (opened) CaluScreen(controller, notificationsAllowed, ::allowNotifications) {
                    val state by lock.state.collectAsState()
                    LockCard(state, ::chooseLock) { startActivity(Intent(DevicePolicyManager.ACTION_SET_NEW_PASSWORD)) }
                }
            }
        }
        curtain = ComposeView(this).apply {
            setContent {
                val state by lock.state.collectAsState()
                // Android would end the activity on "back", and with it a page that is open below.
                if (state.locked) LockScreen(failure, ::unlock, onBack = { moveTaskToBack(true) })
            }
        }
        setContentView(
            FrameLayout(this).apply {
                addView(screens)
                addView(curtain)
            },
        )
        lifecycle.addObserver(LifecycleEventObserver { _, _ -> follow() })
        // Android may take the picture for the recent apps before it pauses the activity.
        lifecycleScope.launch { controller.state.map { it.tab }.distinctUntilChanged().collect { follow() } }
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                // On screen here, which is when Android lets an app start a foreground service. So it starts with the
                // attempt: the user may leave the app before the connection is there.
                launch {
                    controller.state.map { controller.wantsConnection }.distinctUntilChanged().collect { wanted ->
                        if (wanted) WatchService.start(this@MainActivity)
                    }
                }
                val online = controller.state.map { it.link is Link.Online }
                combine(online, lock.state) { isOnline, lock -> isOnline && !lock.locked }.distinctUntilChanged().collect { mayAsk ->
                    // Android's question would take the place of the lock's check.
                    if (mayAsk && !mayNotify()) askForPermission()
                }
            }
        }
    }

    /**
     * Make the window agree with the lock: the app's screens or the lock screen, the lifecycle of the
     * screens, the picture for the recent apps, and what the controller takes for visible. The dialogs of
     * the app are windows of their own and are hidden and shown with its screens.
     */
    private fun follow() {
        val state = lock.state.value
        if (!state.locked) opened = true
        val left = if (state.locked) View.INVISIBLE else View.VISIBLE
        if (screens.visibility != left) {
            screens.visibility = left
            for (window in WindowInspector.getGlobalWindowViews()) if (window !== getWindow().decorView) window.visibility = left
            if (state.locked) window.insetsController?.hide(WindowInsets.Type.ime())
        }
        curtain.visibility = if (state.locked) View.VISIBLE else View.GONE
        screensOwner.lifecycle.currentState =
            if (state.locked) minOf(lifecycle.currentState, Lifecycle.State.CREATED) else lifecycle.currentState
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            // Android stores the picture, so there is none of the terminal, whatever the lock is.
            val terminal = controller.state.value.tab == Tab.TERMINAL
            setRecentsScreenshotEnabled(!terminal && (state.choice == LockWhen.NEVER || !state.canAsk))
        }
        controller.setVisible(!state.locked && lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED))
    }

    /**
     * Ask for Android's check, and run [then] if the user passes. It takes the place of a check that was asked for
     * before: Android may have dropped that one without an answer, and "Unlock" has to work all the same.
     */
    private fun check(title: String, then: () -> Unit) {
        val before = asking
        val cancel = CancellationSignal()
        asking = cancel
        before?.cancel()
        failure = ""
        (application as CaluApp).prompt.ask(this, title, cancel) { passed, why ->
            // An answer to the check before counts for nothing.
            if (asking !== cancel) return@ask
            asking = null
            failure = why
            if (passed) then()
            follow()
        }
    }

    private fun unlock() = check("Unlock calu", lock::passed)

    /** Take the user's choice of when to unlock the app; a weaker one only after the check. */
    private fun chooseLock(choice: LockWhen) {
        val keep = {
            lock.choose(choice)
            follow()
        }
        if (lock.needsCheck(choice)) check("Change the lock of calu", keep) else keep()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        stepOf(intent)?.let(controller::openStep)
    }

    /** The screens follow the new configuration by themselves; the colours of the system bars' icons do not. */
    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        enableEdgeToEdge()
    }

    /** Android's questions and pickers with an answer for the app are opened here, a link in the browser is not. */
    @Deprecated("Deprecated in ComponentActivity, which still opens everything here")
    override fun startActivityForResult(intent: Intent, requestCode: Int, options: Bundle?) {
        @Suppress("DEPRECATION")
        super.startActivityForResult(intent, requestCode, options)
        // Not before: if the phone has nothing that opens the intent, the line above throws.
        if (requestCode >= 0) lock.picking()
    }

    override fun onStart() {
        // First: from here on the screens are drawn, and beside another app without onResume.
        lock.shown()
        super.onStart()
        notificationsAllowed = mayNotify()
        if (controller.state.value.link is Link.Online) controller.refresh()
    }

    override fun onResume() {
        super.onResume()
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) window.clearFlags(FLAG_SECURE)
        lock.shown()
        follow()
        // Not over a check that goes on: on some phones the PIN is entered on a screen that hides the app.
        if (due && lock.state.value.locked && asking == null) unlock()
        due = false
    }

    override fun onPause() {
        // Android 12 takes the picture for the recent apps with this flag's protection; it would also
        // forbid screenshots, so it is set only while the app is not in use.
        val state = lock.state.value
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU && state.canAsk && state.choice != LockWhen.NEVER) {
            window.addFlags(FLAG_SECURE)
        }
        super.onPause()
    }

    override fun onStop() {
        if (!isChangingConfigurations) lock.hidden()
        due = true
        super.onStop()
        follow()
    }

    /** Whether Android lets the app post notifications. */
    private fun mayNotify(): Boolean =
        getSystemService(NotificationManager::class.java).areNotificationsEnabled()

    /** Ask Android for the permission to post notifications, or open the app's notification settings on Android 12. */
    private fun allowNotifications() {
        if (askForPermission()) return
        startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
    }

    /**
     * Ask Android for the permission to post notifications. Android 12 does not know it; there
     * nothing is asked.
     *
     * @return Whether Android was asked.
     */
    private fun askForPermission(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return false
        askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        return true
    }
}
