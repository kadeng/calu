package io.github.kadeng.calu.mobile.notify

import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import io.github.kadeng.calu.mobile.MainActivity
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.Notifier
import io.github.kadeng.calu.mobile.herd.Escalation

/** The notification channel of steps that wait; the user can silence it in Android's settings too. */
const val CHANNEL_ESCALATIONS = "escalations"

/** The notification channel of the service's "connected" notification. */
const val CHANNEL_CONNECTION = "connection"

/** The notification channel for a connection that waits for the user; unlike [CHANNEL_CONNECTION] it makes a sound. */
const val CHANNEL_NEEDS_USER = "needs-user"

/** The notification id of the service's "connected" notification. Escalations use their own id plus [ESCALATION_BASE]. */
const val CONNECTION_NOTIFICATION = 1

/** The id of the one notification that the connection waits for the user. */
const val NEEDS_USER_NOTIFICATION = 2

/** The id of the notification that says how many steps wait and nothing about them, for the lock screen of the phone. */
const val STEPS_NOTIFICATION = 3

private const val ESCALATION_BASE = 1_000

/** The extra of [openApp]'s intent with the id of the step to open. */
private const val EXTRA_STEP = "step"

/**
 * Create the app's notification channels; a channel that exists is left as the user set it.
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
    manager.createNotificationChannel(
        NotificationChannel(
            CHANNEL_NEEDS_USER,
            context.getString(R.string.channel_needs_user),
            NotificationManager.IMPORTANCE_DEFAULT,
        ).apply { description = context.getString(R.string.channel_needs_user_description) },
    )
}

/**
 * A pending intent that starts the app's main activity, or brings it to the front if it runs.
 *
 * @param context Any context of the app.
 * @param step The step the activity opens then ([stepOf]); null for none.
 */
fun openApp(context: Context, step: Int? = null): PendingIntent = PendingIntent.getActivity(
    context,
    // Android tells pending intents apart by this code, and not by their extras.
    step ?: 0,
    Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP).apply {
        if (step != null) putExtra(EXTRA_STEP, step)
    },
    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
)

/** The id of the step an intent of [openApp] asks for; null for any other intent. */
fun stepOf(intent: Intent): Int? = if (intent.hasExtra(EXTRA_STEP)) intent.getIntExtra(EXTRA_STEP, 0) else null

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

/** The text of the notification that the connection waits for the user: what it needs, and what is missing until then. */
fun needsUserText(state: AppState): String {
    val why = (state.link as? Link.Failed)?.message ?: connectionText(state)
    return "$why\nUntil then you hear of no step that waits."
}

/**
 * [Notifier] with Android notifications: one per step that waits, in the channel
 * [CHANNEL_ESCALATIONS], whose tap opens the step, and at most one in [CHANNEL_NEEDS_USER], or in
 * [CHANNEL_CONNECTION] during a mute, that says that the connection waits for the user.
 * While Android does not let the app post notifications, nothing is shown.
 *
 * @param context Any context of the app.
 * @param private Whether the notification of a step, which names the project and the command, stays off
 *   the lock screen of the phone. For a step that arrives there one more says only how many steps are
 *   new: a sound without a word would be a riddle.
 * @param phoneLocked Whether the phone shows its lock screen now; tests pass their own.
 */
class EscalationNotifier(
    context: Context,
    private val phoneLocked: () -> Boolean = context.getSystemService(KeyguardManager::class.java)::isKeyguardLocked,
    private val private: () -> Boolean,
) : Notifier {
    private val context = context.applicationContext
    private val manager = this.context.getSystemService(NotificationManager::class.java)

    override fun escalation(escalation: Escalation) {
        // Not a check of the permission POST_NOTIFICATIONS: Android 12 does not know it and calls it denied.
        if (!manager.areNotificationsEnabled()) return
        val (title, text) = notificationTexts(escalation)
        val notification = Notification.Builder(context, CHANNEL_ESCALATIONS)
            .setSmallIcon(R.drawable.ic_stat_calu)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setContentIntent(openApp(context, escalation.id))
            // Not VISIBILITY_PRIVATE: a phone that shows "sensitive" notifications on its lock screen shows those.
            .setVisibility(if (private()) Notification.VISIBILITY_SECRET else Notification.VISIBILITY_PUBLIC)
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .build()
        manager.notify(ESCALATION_BASE + escalation.id, notification)
        count(steps() + escalation.id)
    }

    /** The ids of the steps that have a notification now. Android is asked: an earlier process of the app may have posted some. */
    private fun steps(): Set<Int> = manager.activeNotifications.map { it.id - ESCALATION_BASE }.filter { it >= 0 }.toSet()

    /**
     * Say on the lock screen of the phone how many steps have a notification, if those stay off it. It has no
     * sound, which each step has. Without the lock screen it goes: Android would put it into one group with
     * the steps, and a tap on that group opens no step.
     */
    private fun count(steps: Set<Int>) {
        if (steps.isEmpty() || !private() || !phoneLocked()) return manager.cancel(STEPS_NOTIFICATION)
        val text = if (steps.size == 1) "1 new step waits for you." else "${steps.size} new steps wait for you."
        val notification = Notification.Builder(context, CHANNEL_ESCALATIONS)
            .setSmallIcon(R.drawable.ic_stat_calu)
            .setContentTitle(context.getString(R.string.app_name))
            .setContentText(text)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setContentIntent(openApp(context, steps.singleOrNull()))
            .setAutoCancel(true)
            // Alone in a group whose summary alone makes a sound: that is how a notification of a loud channel is silent.
            .setGroup("count")
            .setGroupAlertBehavior(Notification.GROUP_ALERT_SUMMARY)
            .build()
        manager.notify(STEPS_NOTIFICATION, notification)
    }

    override fun keepOnly(ids: Set<Int>) {
        val shown = steps()
        (shown - ids).forEach { manager.cancel(ESCALATION_BASE + it) }
        count(shown intersect ids)
    }

    override fun connectionNeedsUser(state: AppState?, silent: Boolean) {
        if (state == null) return manager.cancel(NEEDS_USER_NOTIFICATION)
        if (!manager.areNotificationsEnabled()) return
        val text = needsUserText(state)
        val notification = Notification.Builder(context, if (silent) CHANNEL_CONNECTION else CHANNEL_NEEDS_USER)
            .setSmallIcon(R.drawable.ic_stat_calu)
            .setContentTitle(context.getString(R.string.needs_user_title))
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(openApp(context))
            .setAutoCancel(true)
            .setOnlyAlertOnce(true)
            .build()
        manager.notify(NEEDS_USER_NOTIFICATION, notification)
    }
}
