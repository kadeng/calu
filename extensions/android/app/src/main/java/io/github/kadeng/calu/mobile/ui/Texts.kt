package io.github.kadeng.calu.mobile.ui

import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER
import io.github.kadeng.calu.mobile.herd.SessionInfo
import java.net.URLEncoder
import java.time.Duration
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.DateTimeParseException

/** The test tags of the screens' parts, for UI tests. */
object Tags {
    const val HOST = "host"
    const val PORT = "port"
    const val USER = "user"
    const val COMMAND = "command"
    const val CONNECT = "connect"
    const val PUBLIC_KEY = "public-key"
    const val COPY_KEY = "copy-key"
    const val REGENERATE_KEY = "regenerate-key"
    const val CONFIRM = "confirm"
    const val CANCEL = "cancel"
    const val FINGERPRINT = "fingerprint"
    const val PASSWORD = "password"
    const val REMEMBER = "remember"
    const val LINK_STATUS = "link-status"
    const val TAB_WAITING = "tab-waiting"
    const val TAB_SESSIONS = "tab-sessions"
    const val TAB_TERMINAL = "tab-terminal"
    const val TAB_SETTINGS = "tab-settings"
    const val OPEN_WEB = "open-web"
    const val OPEN_INSTRUCTIONS = "open-instructions"
    const val LOCK_SCREEN = "lock-screen"
    const val UNLOCK = "unlock"
    const val NO_SCREEN_LOCK = "no-screen-lock"
    const val WEB = "web"
    const val WEB_VIEW = "web-view"
    const val OPEN_PANE = "open-pane"
    const val WEB_PORT = "web-port"
    const val WAITING_LIST = "waiting-list"
    const val STEP = "step"
    const val STEP_VIEW = "step-view"
    const val STEP_GONE = "step-gone"
    const val WAITING_LINE = "waiting-line"
    const val SHOW_WAITING = "show-waiting"
    const val NOTE = "note"
    const val ALLOW = "allow"
    const val DENY = "deny"
    const val DISMISS = "dismiss"
    const val BACK = "back"
    const val SESSION_LIST = "session-list"
    const val SHOW_ENDED = "show-ended"
    const val HISTORY = "history"
    const val MORE_HISTORY = "more-history"
    const val MUTE_STATE = "mute-state"
    const val MUTE_HOUR = "mute-hour"
    const val MUTE_FOREVER = "mute-forever"
    const val UNMUTE = "unmute"
    const val DISCONNECT = "disconnect"
    const val CONTINUE_CHAT = "continue-chat"
    const val NEW_SESSION = "new-session"
    const val NEW_DIRECTORY = "new-directory"
    const val NEW_MESSAGE = "new-message"
    const val DIRECTORY_TAKEN = "directory-taken"
    const val CHAT = "chat"
    const val TRANSCRIPT = "transcript"
    const val CHAT_STATUS = "chat-status"
    const val CHAT_RETRY = "chat-retry"
    const val CHAT_INPUT = "chat-input"
    const val CHAT_SEND = "chat-send"
    const val CHAT_STOP = "chat-stop"
    const val TO_END = "to-end"
    const val USER_MESSAGE = "user-message"
    const val QUEUED_MESSAGE = "queued-message"
    const val ASSISTANT = "assistant"
    const val TOOL = "tool"
    const val OPENING = "opening"
    const val DETAIL = "detail"
    const val SUBAGENT = "subagent"
    const val SUBAGENT_TASK = "subagent-task"
    const val CHECKER_NOTE = "checker-note"
    const val DIFF = "diff"
    const val DIFF_MORE = "diff-more"
    const val ESCALATION_CARD = "escalation-card"
    const val ESCALATION_CLOSED = "escalation-closed"
    const val ANSWER = "answer"
    const val ANSWER_TEXT = "answer-text"
    const val OPEN_REVIEW = "open-review"
    const val REVIEW = "review"
    const val REVIEW_RELOAD = "review-reload"
    const val REVIEW_FAILURE = "review-failure"
    const val COMMITS = "commits"
    const val UNCOMMITTED = "uncommitted"
    const val MORE_COMMITS = "more-commits"
    const val REVIEW_DIFFS = "review-diffs"
    const val REVIEW_FILE = "review-file"
    const val REVIEW_LINE = "review-line"
    const val SENT_COMMENT = "sent-comment"
    const val WHOLE_FILE = "whole-file"
    const val COMMENT_TEXT = "comment-text"

    /** The tag of the row of the commit [id] in the list of the review. */
    fun commit(id: String) = "commit-$id"

    /** The tag of the row with the choice [name] of when the app has to be unlocked. */
    fun lockWhen(name: String) = "lock-when-$name"

    /** The tag of the card of the escalation [id] in the list. */
    fun escalation(id: Int) = "escalation-$id"

    /** The tag of the row of the session [id] in the list. */
    fun session(id: String) = "session-$id"

    /** The tag of the chip of the option [label] of a question Claude asked. */
    fun option(label: String) = "option-$label"

    /** The tag of the content of the card of the waiting step with that key in the chat's view model. */
    fun step(key: String) = "step-$key"

    /** The tag of the chip that offers [directory] for a new session. */
    fun directory(directory: String) = "directory-$directory"
}

/**
 * How long ago a moment was, in short words.
 *
 * @param iso The moment as ISO 8601 with an offset, as the bridge sends it.
 * @param now Milliseconds since the epoch.
 * @return "just now", "5 min ago", "3 h ago" or "2 d ago"; "" if [iso] cannot be read.
 */
fun age(iso: String, now: Long): String {
    val then = try {
        OffsetDateTime.parse(iso).toInstant()
    } catch (_: DateTimeParseException) {
        return ""
    }
    val minutes = Duration.between(then, Instant.ofEpochMilli(now)).toMinutes()
    return when {
        minutes < 1 -> "just now"
        minutes < 60 -> "$minutes min ago"
        minutes < 48 * 60 -> "${minutes / 60} h ago"
        else -> "${minutes / (24 * 60)} d ago"
    }
}

/**
 * What the settings screen says about the mute.
 *
 * @param muteUntil A value of `SettingsStore.muteUntil`.
 * @param now Milliseconds since the epoch.
 * @param zone The time zone the end is shown in.
 */
fun muteText(muteUntil: Long, now: Long, zone: ZoneId = ZoneId.systemDefault()): String = when {
    muteUntil <= now -> "Notifications are on."
    muteUntil == MUTED_FOREVER -> "Notifications are muted."
    else -> {
        val end = Instant.ofEpochMilli(muteUntil).atZone(zone)
        val sameDay = end.toLocalDate() == Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
        val pattern = if (sameDay) "HH:mm" else "d MMM, HH:mm"
        "Notifications are muted until ${end.format(DateTimeFormatter.ofPattern(pattern))}."
    }
}

/**
 * The directories the "New session" dialog offers: those of the listed sessions on the
 * server the app is connected to.
 *
 * @param sessions The listed sessions; `where` is "host:directory".
 * @param host The name of the app's server in that list; "" if it is not known, and then
 *   the directories of every host are offered.
 * @return Each directory once, in the order of the list, at most six.
 */
fun knownDirectories(sessions: List<SessionInfo>, host: String): List<String> = sessions
    .filter { isOnServer(it, host) }
    .map { it.where.substringAfter(':') }
    .filter { it.isNotBlank() }
    .distinct()
    .take(6)

/**
 * Whether a listed session runs in [directory] on the app's server, so that a new session
 * there would end it. A session whose process is gone does not count. The two paths are
 * compared as written, without a `/` at their end; a directory written with `~` is not
 * recognised, because the list names the whole path.
 *
 * @param sessions The listed sessions.
 * @param host The name of the app's server in that list; "" if it is not known.
 * @param directory The directory as the user wrote it.
 */
fun sessionRunsIn(sessions: List<SessionInfo>, host: String, directory: String): Boolean {
    val wanted = directory.trim().trimEnd('/')
    return wanted.isNotEmpty() && sessions.any {
        it.endedAt == null && !it.stale && isOnServer(it, host) && it.where.substringAfter(':').trimEnd('/') == wanted
    }
}

/** What the chip of an offered directory says: its last part, or all of it if it has none. */
fun directoryLabel(directory: String): String =
    neutraliseBidi(directory.trimEnd('/').substringAfterLast('/').ifEmpty { directory })

/**
 * Whether [session] is one of the server the app is connected to. Only such a session can be
 * attached or continued: the list also names the sessions of other hosts that use the same
 * database.
 *
 * @param host The name of the app's server in the list; "" if it is not known, and then every
 *   session counts as the server's.
 */
fun isOnServer(session: SessionInfo, host: String): Boolean =
    host.isEmpty() || session.where.substringBefore(':') == host

/**
 * Whether a tap on [session] opens the chat: it runs on the app's server and its process is
 * not gone. Every other session opens its recorded history.
 */
fun opensChat(session: SessionInfo, host: String): Boolean =
    session.endedAt == null && !session.stale && isOnServer(session, host)

/**
 * The path of the chat pane of `calu web` for a session of the app's server, as the link "chat" in the
 * web interface's session list has it.
 *
 * @param session The session as the list names it; its directory is where the pane works.
 * @param id The id of the session to attach. It differs from that of [session] after the server
 *   continued the conversation in a new one.
 */
fun chatPanePath(session: SessionInfo, id: String): String {
    val directory = URLEncoder.encode(session.where.substringAfter(':'), "UTF-8")
    return "/pane#dir=$directory&session=$id"
}

/**
 * The title of a session in the lists: its name, or else the last part of its directory, or its
 * id if the directory has no last part, as for "/".
 */
fun sessionTitle(session: SessionInfo): String {
    val directory = session.where.substringAfter(':').trimEnd('/').substringAfterLast('/')
    return session.name.ifBlank { directory.ifBlank { session.id } }
}
