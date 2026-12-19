package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.logic.sessionPhase
import io.github.kadeng.calu.state.LinkStatus
import io.github.kadeng.calu.state.ViewState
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
     * The session has ended, or the server can no longer reach it. The user can ask the
     * server to continue the conversation as a new session.
     */
    data object Ended : ChatStatus

    /** Claude works. The user can stop the turn or write into it. */
    data object Working : ChatStatus

    /** A step of the session waits for the user's decision. */
    data object WaitsForYou : ChatStatus
}

/**
 * Whether the session the chat shows has ended or can no longer be reached by the server: it
 * reported "stopped" or "failed", or the bridge lost its connection to it.
 */
fun hasEnded(view: ViewState): Boolean =
    view.link.status == LinkStatus.LOST || view.session.state == "stopped" || view.session.state == "failed"

/**
 * Say what the line above the chat's input shows.
 *
 *     phase Attaching / Offline / Failed   -> Opening / Offline / Failed
 *     attached, the session ended          -> Ended
 *     attached, a step waits for the user  -> WaitsForYou
 *     attached, Claude works               -> Working
 *     otherwise                            -> Idle
 */
fun chatStatus(chat: ChatState): ChatStatus = when (val phase = chat.phase) {
    ChatPhase.Attaching -> ChatStatus.Opening
    ChatPhase.Offline -> ChatStatus.Offline
    is ChatPhase.Failed -> ChatStatus.Failed(phase.message)
    ChatPhase.Attached -> when {
        hasEnded(chat.view) -> ChatStatus.Ended
        openEscalationCount(chat.view) > 0 || sessionPhase(chat.view.session.state) == "waiting" -> ChatStatus.WaitsForYou
        sessionPhase(chat.view.session.state) == "busy" -> ChatStatus.Working
        else -> ChatStatus.Idle
    }
}

/** Whether the session takes a message or a decision now: it is attached and has not ended. */
fun takesInput(chat: ChatState): Boolean = chat.phase == ChatPhase.Attached && !hasEnded(chat.view)
