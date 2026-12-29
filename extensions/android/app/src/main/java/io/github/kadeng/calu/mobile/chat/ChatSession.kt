package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.json.arr
import io.github.kadeng.calu.json.asObj
import io.github.kadeng.calu.json.bool
import io.github.kadeng.calu.json.objOrEmpty
import io.github.kadeng.calu.json.str
import io.github.kadeng.calu.logic.sessionPhase
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.herd.SessionInfo
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.LinkStatus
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
import kotlinx.coroutines.yield
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonObjectBuilder
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.io.IOException

/** How many recorded steps of an earlier part of the conversation the chat asks for. */
const val HISTORY_STEPS = 300

/** The diffs of at most this many tool calls are kept; the oldest are dropped. */
const val MAX_DIFF_CALLS = 300

/**
 * A session the user asked the server to start.
 *
 * @property directory Where it works: an absolute path on the server, or one that begins with `~/`.
 * @property prompt The first message to the agent; blank starts a session that waits for one.
 * @property agent The coding agent and model it runs on; null for the server's default.
 */
data class NewSession(val directory: String, val prompt: String, val agent: AgentChoice? = null)

/** What a chat says when the connection ended before the server answered the start of its session. */
const val START_INTERRUPTED =
    "The connection ended while the session was being started. It may run already: " +
        "look at the session list, or try again here."

/**
 * The entry a chat shows for a session that is being started and has no id yet.
 *
 * @param host The name of the server in the session lists; "" if it is not known.
 */
fun placeholderFor(start: NewSession, host: String = "") = SessionInfo(
    id = "",
    name = "",
    where = if (host.isEmpty()) start.directory else "$host:${start.directory}",
    state = "starting",
    openEscalations = 0,
    startedAt = "",
    endedAt = null,
    stale = false,
)

/** How far the chat is with its session. */
sealed interface ChatPhase {
    /** The session is being attached; the transcript is not complete yet. */
    data object Attaching : ChatPhase

    /**
     * The chat is settled on its connection. The session is attached, its events arrive and
     * it takes requests; or the chat shows the session as ended ([hasEnded]) and has nothing
     * attached, until the user asks to continue it.
     */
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

/** The id of the session the chat shows: the continued or started one, once there is one. "" before a new session has started. */
val ChatState.sessionId: String get() = view.session.sessionId ?: session.id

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
 * @param session The session to chat with. For a new session: a placeholder without an id,
 *   which names the directory.
 * @param scope Runs the chat's coroutines; single-threaded.
 * @param compute Runs what can take long: the replay of an attach and the diff of an edit.
 * @param publish Takes every new [ChatState].
 * @param report Takes a one-off message for the user, e.g. a refused request.
 * @param start Set for a chat with a session that does not exist yet: [follow] asks the
 *   server to start it, until one such request succeeded; an automatic [follow] never asks.
 *   Null for a session that exists.
 * @param keepUnsent Takes a message that failed after the chat was closed: there is no input
 *   field to give it back to. The session's id and the text.
 */
class ChatSession(
    session: SessionInfo,
    private val scope: CoroutineScope,
    private val compute: CoroutineDispatcher,
    private val publish: (ChatState) -> Unit,
    private val report: (String) -> Unit,
    private val start: NewSession? = null,
    private val keepUnsent: (String, String) -> Unit = { _, _ -> },
) {
    /** The chat as the screen shows it. */
    var state = ChatState(session)
        private set

    private var link: SessionLink? = null
    private var following: Job? = null
    private var closed = false

    /** Why the last request for the chat's new session failed; null if none failed or one is on its way. */
    private var startRefused: String? = null

    /**
     * Attach the session on a connection and follow its events from then on. What was followed
     * before is given up. The outcome shows in [state]: [ChatPhase.Attached], or
     * [ChatPhase.Failed] with the bridge's reason. A connection that ends meanwhile changes
     * nothing here; the caller learns of it elsewhere and calls [offline]. A closed chat
     * follows nothing.
     *
     * The order on the connection is what keeps the transcript right:
     *
     *     wait for [after]         a chat closed on this connection has detached
     *     ide.detach, answered     no event of an earlier attachment follows this answer
     *     listen                   from here on every event is one of the new attachment
     *     ide.attach, answered     the replay and the snapshot; the bridge sends the
     *                              session's events only after this answer
     *     apply the answer, then the events that arrived meanwhile, then each new one
     *
     * The bridge replays an event or sends it live, never both, so every event that arrives
     * is applied. The steps above count on answers and events reaching the chat in the order
     * of the connection's lines; they do, because [scope] runs them on one thread in the
     * order they were handed over.
     *
     * @param link The connection.
     * @param fresh True rebuilds the transcript even if the chat could continue it.
     * @param automatic True if the app attaches by itself, after a connection was restored,
     *   and not because the user asked; see [SessionLink.attach].
     * @param after What has to end before the chat uses the connection: the detach of a chat
     *   that was closed on it, as [close] returns it. Null for nothing.
     */
    fun follow(link: SessionLink, fresh: Boolean = false, automatic: Boolean = false, after: Job? = null) {
        if (closed) return
        following?.cancel()
        this.link = link
        update { it.copy(phase = ChatPhase.Attaching) }
        following = scope.launch {
            try {
                after?.join()
                link.detach()
                coroutineScope {
                    val early = mutableListOf<ViewEvent>()
                    var live = false
                    // Undispatched: the collector listens before the attach is sent.
                    launch(start = CoroutineStart.UNDISPATCHED) {
                        link.events.collect { event -> if (live) take(link, event) else early.add(event) }
                    }
                    val rebuilt = attach(link, fresh, automatic, early)
                    // `take` can wait for a diff; what arrives meanwhile joins the end of `early`.
                    // It returns false when it began to attach anew, which cancelled this job.
                    var next = 0
                    while (next < early.size) if (!take(link, early[next++])) return@coroutineScope
                    early.clear()
                    live = true
                    update { it.copy(phase = ChatPhase.Attached) }
                    if (rebuilt) earlier(link)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: RpcClosed) {
                // The connection ended; the caller calls `offline`.
            } catch (_: IOException) {
                // The same: a request could not be written any more.
            } catch (failed: Exception) {
                val why = failed.message ?: failed.toString()
                // Not the chat's own word for a start it did not repeat: that is no refusal.
                if (start != null && state.view.session.sessionId == null && why != START_INTERRUPTED) startRefused = why
                update { it.copy(phase = ChatPhase.Failed(why)) }
            }
        }
    }

    /**
     * Take a restored connection after the app lost the old one. The chat attaches its
     * session again only if that session still runs and had not ended in the chat. Otherwise
     * it shows the session as ended and attaches nothing: an attach of a session that no
     * longer runs makes the server continue it, and only the user may ask for that
     * ("Continue"). A link that was lost before stays lost, with its cause.
     *
     * A chat whose new session was never started starts nothing by itself: the request may
     * have started the session although its answer was lost. It shows why the server refused
     * the start, if it did, and otherwise that the connection ended meanwhile.
     *
     * @param link The new connection.
     * @param runs Says whether the session with that id is among the server's running ones.
     */
    fun reconnected(link: SessionLink, runs: (String) -> Boolean) {
        if (closed) return
        val known = state.view.session.sessionId
        if (known != null || start == null) {
            if (!hasEnded(state.view) && runs(known ?: state.session.id)) return follow(link, automatic = true)
        }
        following?.cancel()
        this.link = link
        if (known == null && start != null) {
            update { it.copy(phase = ChatPhase.Failed(startRefused ?: START_INTERRUPTED)) }
            return
        }
        if (state.view.link.status != LinkStatus.LOST) {
            reduce(ViewEvent("ui.link", buildJsonObject { put("state", LinkStatus.LOST) }))
        }
        update { it.copy(phase = ChatPhase.Attached) }
    }

    /** The connection ended: stop following it. The transcript stays for reading. */
    fun offline() {
        following?.cancel()
        link = null
        update { it.copy(phase = ChatPhase.Offline, sending = false) }
    }

    /**
     * End the chat for good: stop following and detach the session, if a connection is
     * there. From now on the chat reports and publishes nothing.
     *
     * A chat that is closed while it attaches may wait for the calu server to start or
     * continue its session, for minutes. That request is taken back first: the bridge
     * answers no detach before it, and the server would start a session nobody opens.
     *
     * @return The detach that is on its way, for the next chat on the same connection to
     *   wait for ([follow]'s `after`); null without a connection.
     */
    fun close(): Job? {
        closed = true
        following?.cancel()
        val open = link ?: return null
        link = null
        val attaching = state.phase == ChatPhase.Attaching
        return scope.launch {
            try {
                if (attaching) open.cancelStart()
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
     * does not take comes back in [ChatState.unsent], or goes to `keepUnsent` if the chat was
     * closed meanwhile.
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
                if (closed) keepUnsent(state.sessionId, text)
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
        // A card whose answer is on its way takes no second one: two quick taps decide once.
        val escalation = state.view.escalations[key]
            ?.takeIf { it.status == EscalationStatus.OPEN && it.pending != true }
            ?: return
        val named = buildJsonObject {
            put("escalation_key", key)
            answer?.let { put("answer", it) }
        }
        // Marked before the request is on its way, so that a second tap finds the mark.
        reduce(ViewEvent("ui.decisionPending", named))
        val sent = act(failure) { open ->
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
        if (!sent) reduce(ViewEvent("ui.decisionFailed", named))
    }

    /**
     * Attach the session and put the answer into the view model.
     *
     * If the chat shows this session already, only the events after the last one it has are
     * asked for, and the transcript continues. It is rebuilt when [fresh] says so, when events
     * in between are missing, or when the server continued the session as a new one.
     *
     * A chat that was opened for a new session asks the server to start it instead, until
     * one such request succeeded. From then on the chat shows that session and attaches it
     * like any other. The start is not repeated by an [automatic] attach: the first request
     * may have started the session although its answer was lost.
     *
     * @param early The events that arrived since the chat began to listen. When the session
     *   is attached a second time, because events after the chat's last one are missing, the
     *   first attachment is detached and what it sent is taken out of this list.
     * @throws IllegalStateException for an [automatic] attach of a session that was not
     *   started yet; its message tells the user what to do.
     * @return True if the transcript was rebuilt, false if it was continued.
     */
    private suspend fun attach(
        link: SessionLink,
        fresh: Boolean,
        automatic: Boolean,
        early: MutableList<ViewEvent>,
    ): Boolean {
        val known = state.view.session.sessionId
        var continued = false
        val result = if (known == null && start != null) {
            // A start that the app repeated by itself could start the session a second time.
            check(!automatic) { START_INTERRUPTED }
            // The session does not exist yet: the server starts it, and the answer attaches it.
            startRefused = null
            link.start(start.directory, start.prompt.ifBlank { null }, start.agent)
        } else {
            val target = known ?: state.session.id
            val after = if (known != null && !fresh) state.view.lastSeq else 0
            val first = link.attach(target, after, automatic)
            continued = after > 0 && first.str("session_id") == known
            if (continued && !first.bool("complete")) {
                continued = false
                // After the answer to the detach nothing of the first attachment follows. What
                // it sent before may still wait for its turn on this thread, behind this
                // coroutine if the answer was there before the request's write returned; the
                // yield lets the listener take it, so that the next line drops it too.
                link.detach()
                yield()
                early.clear()
                link.attach(target, 0, automatic)
            } else {
                first
            }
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
     * Take one event of the connection into the view model.
     *
     * The bridge reconnects to its session by itself (`ide.link` "reconnecting", then
     * "attached"). If it says after such a reconnect that the session no longer holds every
     * missed event (`complete` false), the chat attaches anew and rebuilds the transcript.
     * The first "attached" after an attach of the chat's own says `complete` false for every
     * session that is older than its event buffer; that one means nothing here, because the
     * attach's answer was applied already.
     *
     * @return False if the chat began to attach anew: this job is cancelled then, and the
     *   caller applies nothing more.
     */
    private suspend fun take(link: SessionLink, event: ViewEvent): Boolean {
        if (event.method == "ui.link") {
            // The link of another session than the one shown says nothing about this one.
            val about = event.params.str("session_id")
            if (about != null && about != state.view.session.sessionId) return true
            val gap = event.params.str("state") == LinkStatus.ATTACHED &&
                event.params["complete"] == JsonPrimitive(false) &&
                state.view.link.status == LinkStatus.RECONNECTING
            if (gap) {
                follow(link, fresh = true, automatic = true)
                return false
            }
        }
        if (event.method == "edit.diff") {
            // Comparing two large contents takes too long for the thread that draws. The events
            // are taken one after another, so nothing else changes the diffs meanwhile.
            val before = state.diffs
            val with = withContext(compute) { withDiff(before, event.params) }
            update { it.copy(diffs = with) }
        }
        reduce(event)
        return true
    }

    private fun reduce(event: ViewEvent) = update { it.copy(view = applyEvent(it.view, event)) }

    /** Change the state and hand it on, unless nothing changed or the chat is closed. */
    private fun update(change: (ChatState) -> ChatState) {
        val next = change(state)
        if (next == state) return
        state = next
        if (!closed) publish(next)
    }

    /** Hand a one-off message on, unless the chat is closed: its screen is gone then. */
    private fun say(message: String) {
        if (!closed) report(message)
    }

    /**
     * Run a request of the user on the attached session and report its failure as a message.
     * A connection that ends during the request reports nothing here.
     *
     * @param failure The beginning of the message, e.g. "The message was not sent".
     * @return False if no session is attached; then nothing ran and the user is told so.
     */
    private fun act(failure: String, block: suspend (SessionLink) -> Unit): Boolean {
        val open = link?.takeIf { takesInput(state) }
        if (open == null) {
            say("$failure: the session is not attached.")
            return false
        }
        scope.launch {
            try {
                block(open)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: RpcClosed) {
                // The connection ended; the controller reports that.
            } catch (_: IOException) {
                // The same: the request could not be written any more.
            } catch (failed: Exception) {
                say("$failure: ${failed.message ?: failed}")
            }
        }
        return true
    }
}
