package io.github.kadeng.calu.mobile

import android.Manifest
import android.app.NotificationManager
import android.content.Intent
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.notify.WatchService
import io.github.kadeng.calu.mobile.notify.stepOf
import io.github.kadeng.calu.mobile.ui.CaluScreen
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * The app's one screen. It shows the controller of [CaluApp] and tells it while the screen is
 * visible. Each time the connection comes online while the screen is visible, and each time
 * the screen becomes visible while the connection is online, it starts the [WatchService],
 * which keeps the app's process alive off screen. From Android 13 on the activity then also
 * asks for the permission to post notifications if the app does not have it. Android itself
 * stops showing that question after the user refused it twice. Android 12 has no such
 * permission: an app may post notifications until the user turns them off in the settings.
 *
 * When the screen becomes visible while the connection is online, the activity also has the
 * controller read the lists from the server again. A tap on the notification about a step opens
 * that step.
 *
 * Android does not make the activity anew when the phone is turned or changes to dark mode
 * (`configChanges` in the manifest): the web view would lose its page and what was typed there.
 */
class MainActivity : ComponentActivity() {
    private var notificationsAllowed by mutableStateOf(true)

    private val askNotifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            notificationsAllowed = granted
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        val controller = (application as CaluApp).controller
        // An activity that is made anew has the intent of its first start, which was followed then.
        if (savedInstanceState == null) stepOf(intent)?.let(controller::openStep)
        setContent {
            CaluScreen(controller, notificationsAllowed) {
                if (!askForPermission()) {
                    startActivity(
                        Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, packageName),
                    )
                }
            }
        }
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                controller.state.map { it.link is Link.Online }.distinctUntilChanged().collect { online ->
                    if (!online) return@collect
                    // On screen here, which is when Android lets an app start a foreground service.
                    WatchService.start(this@MainActivity)
                    if (!mayNotify()) askForPermission()
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        stepOf(intent)?.let((application as CaluApp).controller::openStep)
    }

    /** The screens follow the new configuration by themselves; the colours of the system bars' icons do not. */
    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        enableEdgeToEdge()
    }

    override fun onStart() {
        super.onStart()
        val controller = (application as CaluApp).controller
        notificationsAllowed = mayNotify()
        controller.setVisible(true)
        if (controller.state.value.link is Link.Online) controller.refresh()
    }

    override fun onStop() {
        (application as CaluApp).controller.setVisible(false)
        super.onStop()
    }

    /** Whether Android lets the app post notifications. */
    private fun mayNotify(): Boolean =
        getSystemService(NotificationManager::class.java).areNotificationsEnabled()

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
