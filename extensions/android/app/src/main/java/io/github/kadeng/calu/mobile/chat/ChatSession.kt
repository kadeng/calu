package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.json.arr
import io.github.kadeng.calu.json.asObj
import io.github.kadeng.calu.json.bool
import io.github.kadeng.calu.json.int
import io.github.kadeng.calu.json.objOrEmpty
import io.github.kadeng.calu.json.str
import io.github.kadeng.calu.logic.sessionPhase
import io.github.kadeng.calu.mobile.herd.SessionInfo
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.ViewEvent
import io.github.kadeng.calu.state.ViewState
import io.github.kadeng.calu.state.applyEvent
import io.github.kadeng.calu.state.initialViewState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonObjectBuilder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/** How many recorded steps of an earlier part of the conversation the chat asks for. */
const val HISTORY_STEPS = 300

/** The diffs of at most this many tool calls are kept; the oldest are dropped. */
const val MAX_DIFF_CALLS = 300

/** How far the chat is with its session. */
sealed interface ChatPhase {
    /** The session is being attached; the transcript is not complete yet. */
    data object Attaching : ChatPhase

    /** The session is attached: its events arrive and it takes requests. */
    data object Attached : ChatPhase

    /** The connection to the server is gone. The transcript stays as it was. */
    data object Offline : ChatPhase

    /** The session could not be attached; [message] says why. */
    data class Failed(val message: String) : ChatPhase
}

/**
 * The chat with one session.
 *
 * @property session The session as the list named it when the chat was opened. After the
 *   server continued an ended session, `view.session.sessionId` is the id of the new one.
 * @property view The session's view model: transcript, tool calls, escalations, queue.
 * @property diffs The diffs of the edits, by the id of the tool call that made them. A shell
 *   command can change several files, so a call has a list.
 * @property sending True while a message of the user is on its way to the session.
 * @property unsent A message the session did not take, for the input field to offer again;
 *   null for none.
 */
data class ChatState(
    val session: SessionInfo,
    val phase: ChatPhase = ChatPhase.Attaching,
    val view: ViewState = startView(),
    val diffs: Map<String, List<FileDiff>> = emptyMap(),
    val sending: Boolean = false,
    val unsent: String? = null,
)

/** The view model before a session is attached. The bridge runs, or the app would not be connected. */
private fun startView(): ViewState =
    applyEvent(initialViewState(), ViewEvent("bridge.status", buildJsonObject { put("status", "running") }))

/** Whether Claude works in the session now, so that a message would arrive inside a running turn. */
fun isWorking(view: ViewState): Boolean = sessionPhase(view.session.state).let { it == "busy" || it == "waiting" }

/**
 * Add the diff of one `edit.diff` event to the kept diffs.
 *
 * @param diffs The diffs so far.
 * @param params The event's params; without `tool_use_id`, `path`, `before` and `after` as
 *   strings nothing is added.
 * @return The diffs with this file's diff as the newest of its tool call. A second diff of the
 *   same file and call replaces the first. Beyond [MAX_DIFF_CALLS] calls the oldest is dropped.
 */
fun withDiff(diffs: Map<String, List<FileDiff>>, params: JsonObject): Map<String, List<FileDiff>> {
    val call = params.str("tool_use_id") ?: return diffs
    val path = params.str("path") ?: return diffs
    val diff = fileDiff(path, params.str("before") ?: return diffs, params.str("after") ?: return diffs)
    val next = diffs - call + (call to diffs[call].orEmpty().filter { it.path != path } + diff)
    return if (next.size > MAX_DIFF_CALLS) next - next.keys.first() else next
}

/**
 * The chat with one session, on one connection at a time: it attaches the session, keeps the
 * view model equal to the session's events, and sends what the user does.
 *
 *     follow(link) ── ide.attach ──► view := replayed events + snapshot      (phase Attached)
 *                  ── session.history ──► the earlier turns above them
 *     link.events ──► view := applyEvent(view, event);  edit.diff also ──► diffs
 *     send / interrupt / decide / answer ── session.call ──►
 *     offline()    the connection ended: the transcript stays            (phase Offline)
 *     follow(link) again continues after the last event it has, or rebuilds the transcript
 *
 * Its methods are called on the thread of [scope] and return at once.
 *
 * @param session The session to chat with.
 * @param scope Runs the chat's coroutines; single-threaded.
 * @param compute Runs the replay of an attach, which can be long.
 * @param publish Takes every new [ChatState].
 * @param report Takes a one-off message for the user, e.g. a refused request.
 */
class ChatSession(
    session: SessionInfo,
    private val scope: CoroutineScope,
    private val compute: CoroutineDispatcher,
    private val publish: (ChatState) -> Unit,
    private val report: (String) -> Unit,
) {
    /** The chat as the screen shows it. */
    var state = ChatState(session)
        private set

    private var link: SessionLink? = null
    private var following: Job? = null

    /**
     * Attach the session on a connection and follow its events from then on. What was followed
     * before is given up. The outcome shows in [state]: [ChatPhase.Attached], or
     * [ChatPhase.Failed] with the bridge's reason. A connection that ends meanwhile changes
     * nothing here; the caller learns of it elsewhere and calls [offline].
     *
     * @param link The connection.
     * @param fresh True rebuilds the transcript even if the chat could continue it.
     * @param automatic True if the app attaches by itself, after a connection was restored,
     *   and not because the user asked; see [SessionLink.attach].
     */
    fun follow(link: SessionLink, fresh: Boolean = false, automatic: Boolean = false) {
        following?.cancel()
        this.link = link
        update { it.copy(phase = ChatPhase.Attaching) }
        following = scope.launch {
            coroutineScope {
                val early = mutableListOf<ViewEvent>()
                var live = false
                // Undispatched: the collector listens before the attach can cause events.
                val events = launch(start = CoroutineStart.UNDISPATCHED) {
                    link.events.collect { event -> if (live) take(link, event) else early.add(event) }
                }
                try {
                    val rebuilt = attach(link, fresh, automatic)
                    live = true
                    early.forEach { take(link, it) }
                    early.clear()
                    update { it.copy(phase = ChatPhase.Attached) }
                    if (rebuilt) earlier(link)
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: RpcClosed) {
                    events.cancel()
                } catch (failed: Exception) {
                    events.cancel()
                    update { it.copy(phase = ChatPhase.Failed(failed.message ?: failed.toString())) }
                }
            }
        }
    }

    /** The connection ended: stop following it. The transcript stays for reading. */
    fun offline() {
        following?.cancel()
        link = null
        update { it.copy(phase = ChatPhase.Offline, sending = false) }
    }

    /** End the chat: stop following and detach the session, if a connection is there. */
    fun close() {
        following?.cancel()
        val open = link ?: return
        link = null
        scope.launch {
            try {
                open.detach()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                // The connection is gone or the bridge has nothing attached; both end the chat too.
            }
        }
    }

    /**
     * Send a message of the user to Claude. While Claude works it is read as soon as the
     * running tool calls finish; otherwise it starts the next turn. A message the session
     * does not take comes back in [ChatState.unsent].
     *
     * @param text The message; a blank one is not sent.
     */
    fun send(text: String) {
        if (text.isBlank()) return
        val delivery = if (isWorking(state.view)) "inject" else "queued"
        update { it.copy(sending = true, unsent = null) }
        val sent = act("The message was not sent") { open ->
            try {
                open.call(
                    "chat.send",
                    buildJsonObject {
                        put("text", text)
                        put("delivery", delivery)
                        put("to", "main")
                    },
                )
                update { it.copy(sending = false) }
            } catch (failed: Exception) {
                update { it.copy(sending = false, unsent = text) }
                throw failed
            }
        }
        if (!sent) update { it.copy(sending = false, unsent = text) }
    }

    /** The input field took [ChatState.unsent] back; forget it here. */
    fun takeUnsent() = update { it.copy(unsent = null) }

    /** Interrupt Claude's running turn. */
    fun interrupt() {
        act("The turn was not interrupted") { it.call("interrupt") }
    }

    /**
     * Allow or deny a step that waits in this session.
     *
     * @param key The escalation's key in `view.escalations`; a closed or unknown one does nothing.
     * @param allow True to let the step run.
     * @param note Text for Claude and for the record; blank for none.
     */
    fun decide(key: String, allow: Boolean, note: String) = resolve(key, "The decision was not sent") {
        put("decision", if (allow) "allow" else "deny")
        if (note.isNotBlank()) put("note", note)
    }

    /**
     * Answer the questions Claude asked in an escalation.
     *
     * @param key The escalation's key in `view.escalations`; a closed or unknown one does nothing.
     * @param answer The text Claude receives as the answer.
     */
    fun answer(key: String, answer: String) = resolve(key, "The answer was not sent", answer) {
        put("answer", answer)
    }

    /**
     * Send the user's answer to an open escalation. The card is marked as pending until the
     * session reports the escalation closed, or until the request fails.
     *
     * @param failure The beginning of the message that reports a failure.
     * @param answer The answer to Claude's questions, which the card keeps; null for a decision.
     * @param body Adds the decision or the answer to the request.
     */
    private fun resolve(key: String, failure: String, answer: String? = null, body: JsonObjectBuilder.() -> Unit) {
        val escalation = state.view.escalations[key]?.takeIf { it.status == EscalationStatus.OPEN } ?: return
        val named = buildJsonObject {
            put("escalation_key", key)
            answer?.let { put("answer", it) }
        }
        act(failure) { open ->
            reduce(ViewEvent("ui.decisionPending", named))
            try {
                open.call(
                    "escalation.decide",
                    buildJsonObject {
                        put("escalation_id", escalation.escalationId)
                        body()
                    },
                )
            } catch (failed: Exception) {
                reduce(ViewEvent("ui.decisionFailed", named))
                throw failed
            }
        }
    }

    /**
     * Attach the session and put the answer into the view model.
     *
     * If the chat shows this session already, only the events after the last one it has are
     * asked for, and the transcript continues. It is rebuilt when [fresh] says so, when events
     * in between are missing, or when the server continued the session as a new one.
     *
     * @return True if the transcript was rebuilt, false if it was continued.
     */
    private suspend fun attach(link: SessionLink, fresh: Boolean, automatic: Boolean): Boolean {
        val known = state.view.session.sessionId
        val target = known ?: state.session.id
        val after = if (known != null && !fresh) state.view.lastSeq else 0
        var result = link.attach(target, after, automatic)
        var continued = after > 0 && result.str("session_id") == known
        if (continued && !result.bool("complete")) {
            result = link.attach(target, 0, automatic)
            continued = false
        }
        val before = state
        val (view, diffs) = withContext(compute) {
            var diffs = if (continued) before.diffs else emptyMap()
            for (raw in result.arr("events")) {
                val event = raw.asObj() ?: continue
                if (event.str("method") == "edit.diff") diffs = withDiff(diffs, event.objOrEmpty("params"))
            }
            val attached = JsonObject(result + ("resumed" to JsonPrimitive(continued)))
            applyEvent(before.view, ViewEvent("ui.attached", attached)) to diffs
        }
        update { it.copy(view = view, diffs = diffs) }
        return !continued
    }

    /**
     * Put the recorded earlier turns of the conversation above the transcript. Without them
     * the transcript begins with what the running session still holds; a failure is not reported.
     */
    private suspend fun earlier(link: SessionLink) {
        val id = state.view.session.sessionId ?: return
        try {
            val history = link.call("session.history", buildJsonObject { put("limit", HISTORY_STEPS) })
            reduce(
                ViewEvent(
                    "ui.history",
                    buildJsonObject {
                        put("session_id", id)
                        put("history", history)
                    },
                ),
            )
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // See above.
        }
    }

    /**
     * Take one event of the connection into the view model. A session event the replay of the
     * attach covered already is skipped. When the bridge reports that it lost events of the
     * session, the session is attached again and the transcript rebuilt.
     */
    private fun take(link: SessionLink, event: ViewEvent) {
        val own = event.method.startsWith("ui.")
        val seq = event.params.int("seq")
        if (!own && seq != null && seq <= state.view.lastSeq) return
        if (event.method == "ui.link" && event.params.str("state") == "attached" && event.params["complete"] == JsonPrimitive(false)) {
            return follow(link, fresh = true, automatic = true)
        }
        if (event.method == "edit.diff") update { it.copy(diffs = withDiff(it.diffs, event.params)) }
        reduce(event)
    }

    private fun reduce(event: ViewEvent) = update { it.copy(view = applyEvent(it.view, event)) }

    private fun update(change: (ChatState) -> ChatState) {
        val next = change(state)
        if (next == state) return
        state = next
        publish(next)
    }

    /**
     * Run a request of the user on the attached session and report its failure as a message.
     * A connection that ends during the request reports nothing here.
     *
     * @param failure The beginning of the message, e.g. "The message was not sent".
     * @return False if no session is attached; then nothing ran and the user is told so.
     */
    private fun act(failure: String, block: suspend (SessionLink) -> Unit): Boolean {
        val open = link?.takeIf { state.phase == ChatPhase.Attached }
        if (open == null) {
            report("$failure: the session is not attached.")
            return false
        }
        scope.launch {
            try {
                block(open)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: RpcClosed) {
                // The connection ended; the controller reports that.
            } catch (failed: Exception) {
                report("$failure: ${failed.message ?: failed}")
            }
        }
        return true
    }
}
