package io.github.kadeng.calu.mobile.review

import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/** How many commits the list asks for at a time. */
const val COMMITS_PER_PAGE = 30

/**
 * A comment the user sent on a line of the shown change.
 *
 * @property path The line's file.
 * @property line The line, as the diff has it.
 */
data class SentComment(val path: String, val line: DiffLine, val text: String)

/**
 * The comment the user is writing.
 *
 * @property sending True while it is on its way.
 * @property failure Why the last attempt failed, for the user; null for none.
 */
data class CommentDraft(
    val file: ReviewFile,
    val line: DiffLine,
    val sending: Boolean = false,
    val failure: String? = null,
)

/**
 * The change on screen.
 *
 * @property commit The commit; null for the uncommitted changes.
 * @property change Its files; null while they load or if they could not be read.
 * @property failure Why they could not be read, or that a comment the user had discarded was
 *   not sent; null for none.
 * @property comments What the user sent about it since it was opened, oldest first.
 * @property draft The comment that is being written, or null.
 */
data class ShownChange(
    val commit: CommitInfo?,
    val change: Change? = null,
    val failure: String? = null,
    val comments: List<SentComment> = emptyList(),
    val draft: CommentDraft? = null,
)

/**
 * What the review shows: the list of commits, and above it the change the user opened.
 *
 * @property log The commits read so far; null before the first answer.
 * @property loading True while commits are read.
 * @property failure Why they could not be read; null for none.
 * @property shown The opened change; null while the list is on screen.
 */
data class ReviewState(
    val log: CommitLog? = null,
    val loading: Boolean = false,
    val failure: String? = null,
    val shown: ShownChange? = null,
)

/**
 * The review of the changes in one session's project: the commits, one change at a time with the
 * diffs of its files, and comments on their lines. Its methods are called on the thread of
 * [scope] and return at once; their effect goes to [publish].
 *
 * A change stays as it was read until the user reloads it, also while the agent goes on: a line
 * the user is reading must not move, and a comment quotes the line the user saw.
 *
 * @param scope Where the requests run.
 * @param source The review of the open connection; null while the app is not connected.
 * @param publish Takes each new state.
 * @param report Takes a one-off message for the user: that a discarded comment was not sent.
 */
class ReviewSession(
    private val scope: CoroutineScope,
    private val source: () -> Review?,
    private val publish: (ReviewState) -> Unit,
    private val report: (String) -> Unit,
) {
    /** What the review shows now. */
    var state = ReviewState()
        private set

    private var reading: Job? = null
    private var closed = false

    /** Read the newest commits again. */
    fun reload() {
        update { it.copy(loading = true, failure = null) }
        reading?.cancel()
        reading = ask({ message -> copy(loading = false, failure = message) }) { review ->
            val log = review.log(COMMITS_PER_PAGE, 0)
            update { it.copy(log = log, loading = false) }
        }
    }

    /** Read the commits before the oldest one of the list. While commits are read it does nothing. */
    fun more() {
        val known = state.log?.takeIf { it.more && !state.loading } ?: return
        update { it.copy(loading = true, failure = null) }
        reading = ask({ message -> copy(loading = false, failure = message) }) { review ->
            val older = review.log(COMMITS_PER_PAGE, known.commits.size)
            // A commit made meanwhile moves the others down, so the pages can overlap.
            val ids = known.commits.map { it.id }.toSet()
            update { it.copy(log = known.copy(commits = known.commits + older.commits.filter { c -> c.id !in ids }, more = older.more), loading = false) }
        }
    }

    /** Open a change; [commit] is null for the uncommitted ones. */
    fun show(commit: CommitInfo?) {
        update { it.copy(shown = ShownChange(commit)) }
        read(commit)
    }

    /** Read the shown change again. The marks of the comments sent about it go away. */
    fun reloadChange() {
        state.shown?.let { show(it.commit) }
    }

    /** Return from a change to the list, and read the list again: the agent may have committed. */
    fun closeChange() {
        update { it.copy(shown = null) }
        reload()
    }

    /**
     * Read more lines of a file whose diff was cut, as many as the bridge gives for one file; a
     * very long diff is still cut. A failure leaves the file as it is and shows in the change's
     * `failure`.
     */
    fun whole(file: ReviewFile) {
        val commit = state.shown?.commit
        ask({ message -> inChange(commit) { shown -> shown.copy(failure = message) } }) { review ->
            val full = review.whole(file)
            update {
                it.inChange(commit) { shown ->
                    shown.copy(
                        failure = null,
                        change = shown.change?.copy(files = shown.change.files.map { one -> if (one == file) full else one }),
                    )
                }
            }
        }
    }

    /** Begin a comment on a line of the shown change. */
    fun write(file: ReviewFile, line: DiffLine) = draft { CommentDraft(file, line) }

    /**
     * Give up the comment that is being written. One that is on its way is sent all the same.
     * If that fails, a one-off message says so, also when the change was left meanwhile. While
     * the change is open, its `failure` says so too, until something of the change is read.
     * After [close] nothing is said.
     */
    fun discard() = draft { null }

    /**
     * Send the comment that is being written into the session's chat. When it has arrived, the
     * draft becomes one of the change's comments; if it fails, the draft stays and says why.
     * A comment the user begins after discarding this one is left alone in both cases.
     *
     * @param text What the user wrote; blank sends nothing.
     */
    fun send(text: String) {
        val shown = state.shown ?: return
        val draft = shown.draft?.takeIf { !it.sending } ?: return
        if (text.isBlank()) return
        val sent = draft.copy(sending = true, failure = null)
        draft { sent }
        ask({ message ->
            // Compared as an object: another comment on the same line is not this one.
            if (this.shown?.draft === sent) {
                inChange(shown.commit) { it.copy(draft = draft.copy(failure = message)) }
            } else {
                val lost = "The comment on ${draft.file.path} was not sent: $message"
                // Both: the dialog of a new comment can hide the message, and `failure` ends with the change.
                report(lost)
                inChange(shown.commit) { it.copy(failure = lost) }
            }
        }) { review ->
            review.comment(shown.commit?.id, draft.file, draft.line, text.trim())
            update {
                it.inChange(shown.commit) { now ->
                    now.copy(
                        comments = now.comments + SentComment(draft.file.path, draft.line, text.trim()),
                        // Another comment may have been begun after this one was discarded.
                        draft = now.draft.takeIf { it !== sent },
                    )
                }
            }
        }
    }

    /** End the review. What is on its way reports nothing any more. */
    fun close() {
        closed = true
        reading?.cancel()
    }

    private fun read(commit: CommitInfo?) {
        ask({ message -> inChange(commit) { shown -> shown.copy(failure = message) } }) { review ->
            val change = review.change(commit?.id)
            update { it.inChange(commit) { shown -> shown.copy(change = change, failure = null) } }
        }
    }

    private fun draft(make: () -> CommentDraft?) =
        update { it.copy(shown = it.shown?.copy(draft = make())) }

    /** Change the shown change, if it is still the one of [commit]. */
    private fun ReviewState.inChange(commit: CommitInfo?, change: (ShownChange) -> ShownChange): ReviewState =
        if (shown != null && shown.commit?.id == commit?.id) copy(shown = change(shown)) else this

    private fun update(change: (ReviewState) -> ReviewState) {
        if (closed) return
        state = change(state)
        publish(state)
    }

    /**
     * Run a request on the open connection.
     *
     * @param failed Puts the reason of a failure into the state, and may [report] it. Not called after [close].
     * @param block The request.
     */
    private fun ask(failed: ReviewState.(String) -> ReviewState, block: suspend (Review) -> Unit): Job = scope.launch {
        val review = source() ?: return@launch update { it.failed("Not connected.") }
        try {
            block(review)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: RpcClosed) {
            update { it.failed("The connection was lost. Try again when the app is connected.") }
        } catch (refused: Exception) {
            update { it.failed(refused.message ?: refused.toString()) }
        }
    }
}
