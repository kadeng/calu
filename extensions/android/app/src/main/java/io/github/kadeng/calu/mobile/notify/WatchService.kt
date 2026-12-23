package io.github.kadeng.calu.mobile.notify

import android.app.Notification
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import io.github.kadeng.calu.mobile.CaluApp
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Link
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * The text of the ongoing notification for a state of the app.
 *
 * @return One line: connected with the number of steps that wait, or what the connection does.
 */
fun connectionText(state: AppState): String = when (val link = state.link) {
    is Link.Online -> when (val count = state.waiting.size) {
        0 -> "Connected. Nothing waits."
        1 -> "Connected. 1 step waits for you."
        else -> "Connected. $count steps wait for you."
    }
    is Link.Failed -> if (link.retrying) "Connection lost. Trying again." else "Not connected."
    is Link.Password -> "The server needs the calu password."
    is Link.HostKey -> "The server's host key has to be confirmed."
    Link.Connecting -> "Connecting."
    Link.Offline -> "Not connected."
}

/**
 * The service keeps the app's process alive while the app is not on screen, and with it the
 * connection of its controller. A new step that waits then gets its notification.
 *
 * A foreground service with an ongoing notification that says what the connection does. It
 * holds no connection itself: the connection belongs to the app's [io.github.kadeng.calu.mobile.app.Controller].
 * The service ends itself when the user disconnects, and after a failure that needs the user.
 */
class WatchService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val controller = (application as CaluApp).controller
        startForeground(
            CONNECTION_NOTIFICATION,
            ongoing(connectionText(controller.state.value)),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
        )
        scope.launch {
            controller.state
                .map { connectionText(it) to controller.wantsConnection }
                .distinctUntilChanged()
                .collect { (text, wanted) ->
                    if (!wanted) {
                        stopSelf()
                    } else {
                        getSystemService(NotificationManager::class.java)
                            .notify(CONNECTION_NOTIFICATION, ongoing(text))
                    }
                }
        }
    }

    // Not sticky: after Android ended the process there is no connection to keep, and a new
    // one needs the app, which may have to ask for the password.
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_NOT_STICKY

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    /** The ongoing notification with [text]; Android shows it at once, not after its usual delay of 10 s. */
    private fun ongoing(text: String): Notification = Notification.Builder(this, CHANNEL_CONNECTION)
        .setSmallIcon(R.drawable.ic_stat_calu)
        .setContentTitle(getString(R.string.app_name))
        .setContentText(text)
        .setOngoing(true)
        .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        .setContentIntent(openApp(this))
        .build()

    companion object {
        /**
         * Start the service; a running one stays as it is.
         *
         * @param context A context of the app while it is on screen (Android refuses the
         *   start of a foreground service from the background).
         */
        fun start(context: Context) {
            context.startForegroundService(Intent(context, WatchService::class.java))
        }
    }
}
