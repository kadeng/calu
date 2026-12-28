package io.github.kadeng.calu.mobile.app

import io.github.kadeng.calu.state.AnswerChoice

/**
 * What the user typed and has not sent: it is there again when the chat or the step is opened
 * again. It is kept in the app's memory only.
 *
 * The screens read a draft when they open and write it with every change. The same step has one
 * draft, in the list and on its card in the chat.
 */
class Drafts {
    /** The message in the input of each chat, by the session's id. */
    val messages = HashMap<String, String>()

    /** The note of each step, by the escalation's id. */
    val notes = HashMap<String, String>()

    /** What was chosen and written for Claude's questions, one entry per question, by the escalation's id. */
    val answers = HashMap<String, List<AnswerChoice>>()

    /** The state of the chat pane, with the unsent message of each session. */
    var pane = PaneState()
        private set

    /** Forget the notes and answers of every step whose id is not in [open]. */
    fun keepSteps(open: Set<String>) {
        notes.keys.retainAll(open)
        answers.keys.retainAll(open)
    }

    /** Forget everything. A pane that is still open keeps writing to the [PaneState] it had, which nobody reads again. */
    fun clear() {
        messages.clear()
        keepSteps(emptySet())
        pane = PaneState()
    }
}

/**
 * What the chat pane saved last. The app deletes the storage of the web view with each closing of the
 * pane, and gives the next pane this instead.
 *
 * @property json The state as the pane wrote it; "" for none. The web view's own thread reads and writes it.
 */
class PaneState {
    @Volatile
    var json: String = ""
}
