package io.github.kadeng.calu.mobile.notify

import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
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

private const val LOST = "Connection lost. Trying again."

/**
 * The text of the service's notification for a state of the app.
 *
 * @return One line: connected, with the number of steps that wait if there are any, or what the connection does.
 */
fun connectionText(state: AppState): String = when (val link = state.link) {
    is Link.Online -> when (val count = state.waiting.size) {
        0 -> "Connected."
        1 -> "Connected. 1 step waits for you."
        else -> "Connected. $count steps wait for you."
    }
    is Link.Failed -> if (link.retrying) LOST else "Not connected."
    is Link.Password -> "The server needs the calu password."
    is Link.HostKey -> "The server's host key has to be confirmed."
    // One text for all attempts to restore a connection, or the notification would change twice a minute.
    Link.Connecting -> if (state.loaded) LOST else "Connecting."
    Link.Offline -> "Not connected."
}

/**
 * The service keeps the app's process alive while the app is not on screen, and with it the
 * connection of its controller. A new step that waits then gets its notification.
 *
 * It is a foreground service, for which Android demands a notification. That one is silent, says what the
 * connection does, and stays away once the user has swiped it away. The service
 * holds no connection itself: the connection belongs to the app's [io.github.kadeng.calu.mobile.app.Controller].
 * The service ends itself when the user disconnects, and after a failure that needs the user.
 *
 * If Android ends the app's process, it starts the service again in a new one, and the service has the
 * controller restore the connection ([io.github.kadeng.calu.mobile.app.Controller.resume]).
 */
class WatchService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val controller by lazy { (application as CaluApp).controller }
    private var following = false

    /** Whether the user has swiped the notification away. */
    private var dismissed = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        try {
            startForeground(
                CONNECTION_NOTIFICATION,
                notification(connectionText(controller.state.value)),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
            )
        } catch (_: ForegroundServiceStartNotAllowedException) {
            // Android can refuse it when it starts the service again itself, such as with a restricted battery use.
            stopSelf()
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Android starts a service again without the intent.
        if (intent == null) controller.resume()
        if (intent?.action == DISMISSED) dismissed = true
        if (!following) follow()
        return START_STICKY
    }

    /** Keep the notification's text equal to the controller's state, and end the service with the wish for a connection. */
    private fun follow() {
        following = true
        scope.launch {
            controller.state
                .map { connectionText(it) to controller.wantsConnection }
                .distinctUntilChanged()
                .collect { (text, wanted) ->
                    if (!wanted) {
                        stopSelf()
                    } else if (!dismissed) {
                        getSystemService(NotificationManager::class.java)
                            .notify(CONNECTION_NOTIFICATION, notification(text))
                    }
                }
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    /**
     * The service's notification with [text]. It is not "ongoing", so Android 13 and later let the user remove
     * it, and Android may show it up to 10 s after the start.
     */
    private fun notification(text: String): Notification = Notification.Builder(this, CHANNEL_CONNECTION)
        .setSmallIcon(R.drawable.ic_stat_calu)
        .setContentTitle(getString(R.string.app_name))
        .setContentText(text)
        .setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_DEFERRED)
        .setContentIntent(openApp(this))
        .setDeleteIntent(
            PendingIntent.getService(
                this,
                0,
                Intent(this, WatchService::class.java).setAction(DISMISSED),
                PendingIntent.FLAG_IMMUTABLE,
            ),
        )
        .build()

    companion object {
        /** The action of the intent Android sends when the user swipes the notification away. */
        private const val DISMISSED = "dismissed"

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
