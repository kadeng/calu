package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.logic.LostCause
import io.github.kadeng.calu.logic.sessionPhase
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.LinkStatus
import io.github.kadeng.calu.state.ToolView
import io.github.kadeng.calu.state.ViewState
import io.github.kadeng.calu.state.startsAgent
import io.github.kadeng.calu.state.openEscalationCount

/** What the line above the chat's input says. */
sealed interface ChatStatus {
    /** Nothing to say: Claude is idle and the session takes messages. */
    data object Idle : ChatStatus

    /** The session is being attached. */
    data object Opening : ChatStatus

    /** The connection to the server is gone; the app shows that above the transcript. */
    data object Offline : ChatStatus

    /** The session could not be attached; [message] says why. The user can try again. */
    data class Failed(val message: String) : ChatStatus

    /**
     * The session has ended: it reported "stopped" or "failed", or nothing answers at its
     * address any more. The user can ask the server to continue the conversation as a new
     * session.
     */
    data object Ended : ChatStatus

    /**
     * The server lost its connection to the session for another reason than the session's
     * end: its token was revoked, or the session refused or closed the connection. The user
     * can attach again.
     */
    data object Lost : ChatStatus

    /** The server's bridge lost its connection to the session and is connecting again. */
    data object Reconnecting : ChatStatus

    /** Claude works. The user can stop the turn or write into it. */
    data object Working : ChatStatus

    /** A step of the session waits for the user's decision. */
    data object WaitsForYou : ChatStatus
}

/**
 * Whether the chat has no session to talk to any more: the bridge lost its connection to the
 * session and gave up, or the attached session reported "stopped" or "failed". A chat that
 * never attached a session has not ended.
 */
fun hasEnded(view: ViewState): Boolean = view.link.status == LinkStatus.LOST ||
    (view.session.sessionId != null && (view.session.state == "stopped" || view.session.state == "failed"))

/** Whether the bridge lost its link to the session for a reason that says nothing about the session's end. */
private fun lostOnly(view: ViewState): Boolean =
    view.link.status == LinkStatus.LOST && view.link.cause.let { it != null && it != LostCause.UNREACHABLE }

/** Whether the session itself has ended, so that no step of it waits any more. See [ChatStatus.Ended]. */
fun sessionOver(view: ViewState): Boolean = hasEnded(view) && !lostOnly(view)

/**
 * Say what the line above the chat's input shows.
 *
 *     phase Attaching / Offline / Failed            -> Opening / Offline / Failed
 *     the link was lost, and not as "unreachable"   -> Lost
 *     the session ended in another way              -> Ended
 *     the bridge is connecting to the session again -> Reconnecting
 *     a step waits for the user                     -> WaitsForYou
 *     Claude works                                  -> Working
 *     otherwise                                     -> Idle
 *
 * A link that was lost without a named cause counts as an ended session: that is what the
 * chat itself records when the session no longer runs after a reconnect.
 */
fun chatStatus(chat: ChatState): ChatStatus = when (val phase = chat.phase) {
    ChatPhase.Attaching -> ChatStatus.Opening
    ChatPhase.Offline -> ChatStatus.Offline
    is ChatPhase.Failed -> ChatStatus.Failed(phase.message)
    ChatPhase.Attached -> {
        val view = chat.view
        val state = sessionPhase(view.session.state)
        when {
            lostOnly(view) -> ChatStatus.Lost
            hasEnded(view) -> ChatStatus.Ended
            view.link.status == LinkStatus.RECONNECTING -> ChatStatus.Reconnecting
            openEscalationCount(view) > 0 || state == "waiting" -> ChatStatus.WaitsForYou
            state == "busy" -> ChatStatus.Working
            else -> ChatStatus.Idle
        }
    }
}

/**
 * How many steps wait for the user in one transcript of the session; 0 once the session has ended.
 *
 * @param tab "main" or a subagent's id.
 */
fun stepsWaitingIn(view: ViewState, tab: String): Int = if (sessionOver(view)) 0 else
    view.escalations.values.count { it.status == EscalationStatus.OPEN && it.agentKey == tab }

/**
 * How many steps wait for the user in the transcript of the subagent a tool call started.
 *
 * @param tool The tool call of a transcript entry; null for an entry that is none.
 * @return Null if [tool] started no subagent whose transcript the view holds: it is no such
 *   call; a checker denied it, or the user did when it was put to them; or it is a call of
 *   the recorded history, of which the view has no transcript. For a denied call the view
 *   holds the task the subagent was to get and nothing else, so no line leads there.
 */
fun waitingInSubagent(view: ViewState, tool: ToolView?): Int? {
    if (tool == null || !tool.startsAgent() || view.items[tool.toolUseId].isNullOrEmpty()) return null
    val denied = tool.check?.decision == "DENY" ||
        view.escalations.values.any { it.toolUseId == tool.toolUseId && it.status == EscalationStatus.DENY }
    return if (denied) null else stepsWaitingIn(view, tool.toolUseId)
}

/** Whether the session takes a message or a decision now: it is attached and has not ended. */
fun takesInput(chat: ChatState): Boolean = chat.phase == ChatPhase.Attached && !hasEnded(chat.view)

/**
 * Whether the chat offers to stop Claude's turn now: exactly while its status is
 * [ChatStatus.Working]. While a step waits for the user, the turn is ended by denying the
 * step, and the chat offers no stop: its button would sit below the card's Allow.
 */
fun canStop(chat: ChatState): Boolean = chatStatus(chat) == ChatStatus.Working
