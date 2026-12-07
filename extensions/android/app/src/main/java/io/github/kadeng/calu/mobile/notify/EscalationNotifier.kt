package io.github.kadeng.calu.mobile.notify

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import io.github.kadeng.calu.mobile.MainActivity
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.Notifier
import io.github.kadeng.calu.mobile.herd.Escalation

/** The notification channel of steps that wait; the user can silence it in Android's settings too. */
const val CHANNEL_ESCALATIONS = "escalations"

/** The notification channel of the ongoing "connected" notification. */
const val CHANNEL_CONNECTION = "connection"

/** The notification id of the ongoing "connected" notification. Escalations use their own id plus [ESCALATION_BASE]. */
const val CONNECTION_NOTIFICATION = 1

private const val ESCALATION_BASE = 1_000

/**
 * Create the app's two notification channels; a channel that exists is left as the user set it.
 *
 * @param context Any context of the app.
 */
fun createChannels(context: Context) {
    val manager = context.getSystemService(NotificationManager::class.java)
    manager.createNotificationChannel(
        NotificationChannel(
            CHANNEL_ESCALATIONS,
            context.getString(R.string.channel_escalations),
            NotificationManager.IMPORTANCE_HIGH,
        ).apply { description = context.getString(R.string.channel_escalations_description) },
    )
    manager.createNotificationChannel(
        NotificationChannel(
            CHANNEL_CONNECTION,
            context.getString(R.string.channel_connection),
            NotificationManager.IMPORTANCE_LOW,
        ).apply { description = context.getString(R.string.channel_connection_description) },
    )
}

/**
 * A pending intent that starts the app's main activity, or brings it to the front if it runs.
 *
 * @param context Any context of the app.
 */
fun openApp(context: Context): PendingIntent = PendingIntent.getActivity(
    context,
    0,
    Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
)

private const val ABOUT_LINES = 3
private const val ABOUT_CHARS = 240

/**
 * The title and the text of the notification about a step that waits.
 *
 * A step of more than [ABOUT_LINES] lines or [ABOUT_CHARS] characters is cut to that and
 * gets " …" at its end. The reason below it stays in view that way.
 *
 * @return The title (where the session runs) and the text (what the step is, then why calu asks).
 */
fun notificationTexts(escalation: Escalation): Pair<String, String> {
    val lines = escalation.about.trim().lines()
    val head = lines.take(ABOUT_LINES).joinToString("\n")
    val cut = lines.size > ABOUT_LINES || head.length > ABOUT_CHARS
    val about = if (cut) head.take(ABOUT_CHARS).trimEnd() + " …" else head
    val text = listOf(about, escalation.reason).filter { it.isNotBlank() }.joinToString("\n")
    return escalation.where.ifBlank { "calu" } to text
}

/**
 * [Notifier] with Android notifications: one per step that waits, in the channel
 * [CHANNEL_ESCALATIONS]. A tap opens the app. Without the permission to post notifications
 * nothing is shown.
 *
 * @param context Any context of the app.
 */
class EscalationNotifier(context: Context) : Notifier {
    private val context = context.applicationContext
    private val manager = this.context.getSystemService(NotificationManager::class.java)
    private val shown = mutableSetOf<Int>()

    @Synchronized
    override fun escalation(escalation: Escalation) {
        val permission = context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
        if (permission != PackageManager.PERMISSION_GRANTED) return
        val (title, text) = notificationTexts(escalation)
        val notification = Notification.Builder(context, CHANNEL_ESCALATIONS)
            .setSmallIcon(R.drawable.ic_stat_calu)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setContentIntent(openApp(context))
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .build()
        manager.notify(ESCALATION_BASE + escalation.id, notification)
        shown.add(escalation.id)
    }

    @Synchronized
    override fun keepOnly(ids: Set<Int>) {
        val gone = shown.filter { it !in ids }
        gone.forEach { manager.cancel(ESCALATION_BASE + it) }
        shown.removeAll(gone.toSet())
    }
}
