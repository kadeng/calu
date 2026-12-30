package io.github.kadeng.calu.mobile.testing

import io.github.kadeng.calu.mobile.app.Connected
import io.github.kadeng.calu.mobile.app.Connector
import io.github.kadeng.calu.mobile.app.Notifier
import io.github.kadeng.calu.mobile.app.Sleep
import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.chat.SessionLink
import io.github.kadeng.calu.mobile.chat.fileDiff
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.herd.Changed
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.Escalation
import io.github.kadeng.calu.mobile.herd.Herd
import io.github.kadeng.calu.mobile.herd.History
import io.github.kadeng.calu.mobile.herd.NeedsPassword
import io.github.kadeng.calu.mobile.herd.SessionInfo
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.review.Change
import io.github.kadeng.calu.mobile.review.CommitInfo
import io.github.kadeng.calu.mobile.review.CommitLog
import io.github.kadeng.calu.mobile.review.Review
import io.github.kadeng.calu.mobile.review.ReviewFile
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.mobile.ssh.KeyVault
import io.github.kadeng.calu.mobile.ssh.SshIdentity
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.ssh.UnknownHostKey
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.state.QuestionOption
import io.github.kadeng.calu.state.QuestionView
import io.github.kadeng.calu.state.ViewEvent
import io.github.kadeng.calu.mobile.web.Tunnel
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.yield
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.put
import java.io.IOException
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec

/** An escalation for tests, of the session `session-<id>`; every parameter but [id] has a plain default. */
fun escalation(
    id: Int,
    about: String = "rm -rf build",
    reason: String = "The command deletes files.",
    where: String = "buildbox:/home/kai/project",
    rendered: String = "```\n$about\n```",
    unanswerable: Boolean = false,
    createdAt: String = "2026-12-03T10:00:00+00:00",
    questions: List<QuestionView> = emptyList(),
) = Escalation(id, "session-$id", where, about, reason, rendered, createdAt, unanswerable, questions)

/** A question of Claude for tests, with one option per label in [options]. */
fun question(text: String, vararg options: String, multiSelect: Boolean = false) =
    QuestionView(text, header = "", options.map { QuestionOption(it, "") }, multiSelect)

/** A session for tests: running, or ended if [endedAt] is given. */
fun session(
    id: String,
    name: String = "",
    where: String = "buildbox:/home/kai/project",
    endedAt: String? = null,
    openEscalations: Int = 0,
) = SessionInfo(
    id = id,
    name = name,
    where = where,
    state = if (endedAt == null) "running" else "ended",
    openEscalations = openEscalations,
    startedAt = "2026-12-03T09:00:00+00:00",
    endedAt = endedAt,
    stale = false,
)

/**
 * The scripted calu server is a [Herd] that keeps its lists in memory.
 *
 * A test changes the server with [add] and [remove], which report to the watch as the real
 * bridge does, ends the connection with [fail], and reads what the app did from [resolved]
 * and [pings].
 *
 * @param password The calu user password the server needs before it answers; null for a
 *   server that needs none.
 */
class FakeHerd(private val password: String? = null) : Herd {
    /** The steps that wait, oldest first. */
    val open = mutableListOf<Escalation>()

    /** Every session, running or ended. */
    val allSessions = mutableListOf<SessionInfo>()

    /** The recorded turns of each session id. */
    val turns = mutableMapOf<String, List<Turn>>()

    /** The decisions the app sent: id, decision, note. */
    val resolved = mutableListOf<Triple<Int, Decision, String>>()

    /** If set, the next [resolve] throws it once and decides nothing. */
    var resolveFailure: Exception? = null

    /** How many times the app asked for a sign of life. */
    var pings = 0

    /** If set, every [history] waits for it before it answers. */
    var holdHistory: CompletableDeferred<Unit>? = null

    /** If set, every [resolve] waits for it after it kept the decision in [resolved] and before it answers. */
    var holdResolve: CompletableDeferred<Unit>? = null

    /** False makes [ping] never answer. */
    var answersPings = true

    /** What [ping] waits for before it answers, such as the end of a long answer before it; null for nothing. */
    var holdPing: CompletableDeferred<Unit>? = null

    /** The bytes that arrived; a test raises it to play an answer that is still on its way. */
    override var received = 0L

    /** True once [close] was called. */
    var closed = false

    /** The chat side of this connection. */
    val chat = FakeSessionLink()

    /** The way to `calu web`; a server without one refuses every port. */
    var web: (Int) -> Tunnel = { port -> throw IOException("nothing listens on port $port") }

    /** Opens the shells of this connection. */
    val shells = FakeShells()

    /** The commits and diffs of this connection; null plays a server whose calu does not have them. */
    var review: FakeReview? = FakeReview()

    /** False plays a server whose calu cannot start a session in a directory the app names. */
    var canStart = true

    private var unlocked = password == null
    private var watching = false
    private val reports = MutableSharedFlow<Changed>(extraBufferCapacity = 16)
    private val end = CompletableDeferred<String>()

    /** Let a new step wait; the watch reports it as new. */
    fun add(escalation: Escalation) {
        open.add(escalation)
        report(listOf(escalation.id))
    }

    /** Take a step off the list, as a decision made elsewhere does; the watch reports the change. */
    fun remove(id: Int) {
        open.removeAll { it.id == id }
        report(emptyList())
    }

    /** End the connection from the server's side. */
    fun fail(reason: String) {
        end.complete(reason)
    }

    /**
     * Report the open steps, without their rendered text, to the watch, with the ids in [new]
     * as the new ones. Before [watch] was called it does nothing.
     */
    private fun report(new: List<Int>) {
        if (watching) reports.tryEmit(Changed(open.map { it.copy(rendered = "") }, new))
    }

    /** If set, a [resolve] runs it after it took the decision and before it answers. */
    var whileResolving: (suspend () -> Unit)? = null

    /** Throw [RpcClosed] if the connection has ended, or [NeedsPassword] while the server is locked. */
    @OptIn(ExperimentalCoroutinesApi::class)
    private fun check() {
        if (end.isCompleted) throw RpcClosed(end.getCompleted())
        if (!unlocked) throw NeedsPassword("the calu user password is needed")
    }

    override suspend fun unlock(password: String): Boolean {
        if (password == this.password) unlocked = true
        return unlocked
    }

    /** If set, every [waiting] waits for it before it answers. */
    var holdWaiting: CompletableDeferred<Unit>? = null

    override suspend fun waiting(): List<Escalation> {
        holdWaiting?.await()
        check()
        return open.toList()
    }

    override suspend fun resolve(id: Int, decision: Decision, note: String): Boolean {
        check()
        resolveFailure?.let {
            resolveFailure = null
            throw it
        }
        resolved.add(Triple(id, decision, note))
        holdResolve?.await()
        val found = open.removeAll { it.id == id }
        if (found) report(emptyList())
        whileResolving?.invoke()
        return found
    }

    override suspend fun sessions(all: Boolean): List<SessionInfo> {
        check()
        return allSessions.filter { all || it.endedAt == null }
    }

    /** What a new session can run on, by directory; a directory that is not here has nothing to choose from. */
    val agents = mutableMapOf<String, List<AgentChoice>>()

    /** If set, every [agents] throws it. */
    var agentsFailure: Exception? = null

    /** False makes [agents] never answer. */
    var answersAgents = true

    override suspend fun agents(directory: String): List<AgentChoice> {
        check()
        agentsFailure?.let { throw it }
        if (!answersAgents) awaitCancellation()
        return agents[directory].orEmpty()
    }

    override suspend fun history(sessionId: String, limit: Int): History {
        check()
        holdHistory?.await()
        val recorded = turns[sessionId].orEmpty()
        return History(recorded.takeLast(limit), recorded.size)
    }

    /** If set, [watch] waits for it before it reports what is open. */
    var holdWatch: CompletableDeferred<Unit>? = null

    override suspend fun watch() {
        holdWatch?.await()
        check()
        watching = true
        report(open.map { it.id })
    }

    override val changes: Flow<Changed> = reports

    override suspend fun ping() {
        pings += 1
        if (!answersPings) awaitCancellation()
        holdPing?.await()
        check()
    }

    override suspend fun awaitEnd(): String = end.await()

    override fun close() {
        closed = true
        end.complete("the app closed the connection")
    }
}

/**
 * One event of a session as the bridge relays it.
 *
 * @param method The event's method, e.g. "assistant.text".
 * @param seq Its sequence number in the session.
 * @param fields The other params; a value is a string, a number, a boolean or JSON.
 */
fun sessionEvent(method: String, seq: Int, vararg fields: Pair<String, Any?>): ViewEvent =
    ViewEvent(method, jsonOf("seq" to seq, *fields))

/** A JSON object from pairs; a value is a string, a number, a boolean, null or JSON. */
fun jsonOf(vararg fields: Pair<String, Any?>): JsonObject = buildJsonObject {
    for ((key, value) in fields) {
        when (value) {
            null -> put(key, JsonNull)
            is String -> put(key, value)
            is Number -> put(key, value)
            is Boolean -> put(key, value)
            is JsonElement -> put(key, value)
            else -> error("no JSON for $value")
        }
    }
}

/**
 * The scripted session side of a connection is a [SessionLink] that answers `ide.attach` from
 * a script and keeps what the app sent.
 *
 * A test sets what the session holds with [recorded], [sessionState] and [escalations], sends
 * a live event with [emit], and reads the app's requests from [attached], [calls] and [detached].
 */
class FakeSessionLink : SessionLink {
    /** The events the session holds, oldest first; an attach replays those after its `afterSeq`. */
    val recorded = mutableListOf<ViewEvent>()

    /** The session's state in the snapshot of an attach. */
    var sessionState = "idle"

    /** The open escalations in the snapshot of an attach, as `escalation.request` params. */
    val escalations = mutableListOf<JsonObject>()

    /** If set, an attach answers with this session id instead of the one asked for: a continued session. */
    var continuedAs: String? = null

    /** False makes an attach with an `afterSeq` say that events are missing. */
    var complete = true

    /**
     * True plays a session that is older than its event buffer: every attach, also one that
     * asks for everything, says that events are missing.
     */
    var wrapped = false

    /**
     * If set, every attach answers with this, whatever the session holds otherwise: the
     * answer a real bridge gave, from a recording.
     */
    var recordedAttach: JsonObject? = null

    /** If set, the next [attach], [start] or [call] throws it once. */
    var failure: Exception? = null

    /**
     * If set, the next attach or start runs it once after its answer is made and before the app has it:
     * what the session does while the answer travels. An event it emits is not in that
     * answer, as with the real bridge, which replays an event or sends it live, never both.
     */
    var whileAttaching: (() -> Unit)? = null

    /** If set, a detach runs it once before it answers: what the session still sends before the detach takes effect. */
    var whileDetaching: (() -> Unit)? = null

    /** If set, every detach waits for it before it answers: a bridge that is slow, or busy with a start. */
    var holdDetach: CompletableDeferred<Unit>? = null

    /** If set, a start waits for it before it answers: the calu server has not started the session yet. */
    var holdStart: CompletableDeferred<Unit>? = null

    /** If set, a [call] waits for it before it answers or fails: a request that is on its way. */
    var holdCall: CompletableDeferred<Unit>? = null

    /** What the app did on the connection, in order: "detach", "attach <id>", "start <directory>", "cancel start". */
    val log = mutableListOf<String>()

    /** The result of `session.history`. */
    var history: JsonObject = jsonOf("turns" to JsonArray(emptyList()))

    /** Every attach the app asked for: session id and `afterSeq`. */
    val attached = mutableListOf<Pair<String, Int>>()

    /** For each attach in [attached], whether the app said it attaches by itself. */
    val automatic = mutableListOf<Boolean>()

    /** Every request the app sent to the session: method and params. */
    val calls = mutableListOf<Pair<String, JsonObject>>()

    /** How many times the app detached. */
    var detached = 0

    /** Every session the app asked the server to start: directory and first message. */
    val started = mutableListOf<Pair<String, String?>>()

    /** The agent the app asked for with each entry of [started]; null for the server's default. */
    val startedOn = mutableListOf<AgentChoice?>()

    private val live = MutableSharedFlow<ViewEvent>(extraBufferCapacity = 256)

    /**
     * Let the session report an event now, and hold it for later attaches. An event of the
     * bridge itself (`ui.*`) is only reported, not held.
     */
    fun emit(event: ViewEvent) {
        if (!event.method.startsWith("ui.")) recorded.add(event)
        live.tryEmit(event)
    }

    /** Throw [failure] and clear it, if it is set. */
    private fun fail() {
        failure?.let {
            failure = null
            throw it
        }
    }

    override suspend fun attach(sessionId: String, afterSeq: Int, automatic: Boolean): JsonObject {
        attached.add(sessionId to afterSeq)
        this.automatic.add(automatic)
        log.add("attach $sessionId")
        fail()
        // The events of a continued session start at 0, whatever the app asked for.
        val result = recordedAttach ?: answer(continuedAs ?: sessionId, if (continuedAs == null) afterSeq else 0)
        return announced(result)
    }

    /**
     * Do what the bridge does after it wrote the answer of an attach or a start: it reports its link to
     * the session as attached, with the answer's `complete`, and passes on what the session
     * did meanwhile ([whileAttaching]).
     *
     * A connection hands its lines to the app in the order they arrive. So whoever listens
     * has these events before the app's next request is answered; the `yield` gives the
     * listeners that turn.
     */
    private suspend fun announced(result: JsonObject): JsonObject {
        live.tryEmit(
            ViewEvent(
                "ui.link",
                jsonOf(
                    "state" to "attached",
                    "session_id" to result["session_id"],
                    "complete" to result["complete"],
                    "message" to "attached to the session",
                ),
            ),
        )
        whileAttaching?.let {
            whileAttaching = null
            it()
        }
        yield()
        return result
    }

    /** What the bridge answers when it attached [sessionId] and replays the events after [after]. */
    private fun answer(sessionId: String, after: Int): JsonObject {
        val replayed = recorded.filter { (it.params["seq"] as JsonPrimitive).int > after }
        return jsonOf(
            "attached" to true,
            "session_id" to sessionId,
            "complete" to (!wrapped && (after == 0 || complete)),
            "events" to JsonArray(replayed.map { jsonOf("method" to it.method, "params" to it.params) }),
            "snapshot" to jsonOf(
                "state" to sessionState,
                "workspace" to "/home/kai/project",
                "escalations" to JsonArray(escalations.toList()),
                "last_seq" to (recorded.lastOrNull()?.params?.get("seq") ?: JsonPrimitive(0)),
            ),
        )
    }

    /**
     * Start a session: the scripted server names it "started-1", "started-2", ... and answers
     * as an attach to it does. A first message is held as the session's next event.
     */
    override suspend fun start(directory: String, prompt: String?, agent: AgentChoice?): JsonObject {
        started.add(directory to prompt)
        startedOn.add(agent)
        log.add("start $directory")
        holdStart?.await()
        fail()
        if (prompt != null) recorded.add(sessionEvent("user.input", recorded.size + 1, "text" to prompt))
        return announced(answer("started-${started.size}", 0))
    }

    override suspend fun cancelStart() {
        log.add("cancel start")
    }

    /**
     * The detach is answered at once unless [holdDetach] is set. What [whileDetaching] emits
     * is handed to the listeners before the answer, but they have not run when this returns:
     * a real answer, too, can be there before the listeners had their turn.
     */
    override suspend fun detach() {
        detached += 1
        log.add("detach")
        whileDetaching?.let {
            whileDetaching = null
            it()
        }
        holdDetach?.await()
    }

    override suspend fun call(method: String, params: JsonObject): JsonElement {
        calls.add(method to params)
        holdCall?.await()
        fail()
        return if (method == "session.history") history else JsonObject(emptyMap())
    }

    override val events: Flow<ViewEvent> = live
}

/**
 * The scripted way to the server gives the next herd of [herds] on each [open]. It
 * throws [UnknownHostKey] unless the trusted host key is [hostKey]. For another trusted key a
 * real connection throws `ChangedHostKey`; a test sets [failure] to play that.
 *
 * @param hostKey The fingerprint the server shows.
 * @param herds The connections to hand out, in order; a test adds more for reconnects.
 */
class FakeConnector(private val hostKey: String = "SHA256:serverkey", vararg herds: FakeHerd) : Connector {
    /** The connections not handed out yet. */
    val herds = ArrayDeque(herds.toList())

    /** The targets of every [open], in order. */
    val opened = mutableListOf<SshTarget>()

    /** If set, the next [open] throws it once. */
    var failure: Exception? = null

    /** True plays a phone without a network: every [open] fails. */
    var offline = false

    /** False plays a network that is gone without a word: an [open] never ends. */
    var answers = true

    override suspend fun open(target: SshTarget, trustedHostKey: String?): Connected {
        opened.add(target)
        if (offline) throw IOException("no route to host")
        if (!answers) awaitCancellation()
        failure?.let {
            failure = null
            throw it
        }
        if (trustedHostKey != hostKey) throw UnknownHostKey(hostKey)
        val herd = herds.removeFirst()
        return Connected(
            herd,
            "1.2.3",
            herd.chat,
            web = { port -> herd.web(port) },
            shell = herd.shells::open,
            canStart = herd.canStart,
            host = "buildbox",
            review = herd.review,
        )
    }
}

/**
 * A phone that sleeps through every long wait: only the time of [Sleep.pause] that counts asleep ends it. Waits
 * of up to 15 s keep it awake, as in the app.
 */
class SleepingPhone : Sleep {
    /** Whether the app keeps the phone awake now. */
    val awake: Boolean get() = asked || works > 0

    private var asked = false
    private var works = 0

    override suspend fun pause(ms: Long, asleepMs: Long) {
        asked = asleepMs <= 15_000
        delay(asleepMs)
    }

    override fun stayAwake() {
        asked = true
    }

    override fun maySleep() {
        asked = false
    }

    override suspend fun whileAwake(work: suspend () -> Unit) {
        works += 1
        try {
            work()
        } finally {
            works -= 1
        }
    }
}

/** A [Notifier] that keeps what it was asked to show. */
class RecordingNotifier : Notifier {
    /** The ids of the steps that have a notification now. */
    val shown = mutableListOf<Int>()

    /** Every id a notification was ever posted for, in order. */
    val posted = mutableListOf<Int>()

    /** Every link a notification said the user is needed for, in order. */
    val needed = mutableListOf<Link>()

    /** For each link in [needed], whether its notification was silent. */
    val silent = mutableListOf<Boolean>()

    /** The link such a notification stands for now; null for none. */
    var needs: Link? = null

    override fun escalation(escalation: Escalation) {
        shown.add(escalation.id)
        posted.add(escalation.id)
    }

    override fun keepOnly(ids: Set<Int>) {
        shown.retainAll(ids)
    }

    override fun connectionNeedsUser(state: AppState?, silent: Boolean) {
        needs = state?.link?.also {
            needed += it
            this.silent += silent
        }
    }
}

/** An [SshIdentity] on a P-256 key pair held in memory. */
class SoftwareIdentity(private val pair: KeyPair = newPair()) : SshIdentity {
    override val publicKey: ECPublicKey = pair.public as ECPublicKey

    override fun sign(message: ByteArray): ByteArray = Signature.getInstance("SHA256withECDSA").run {
        initSign(pair.private)
        update(message)
        sign()
    }

    private companion object {
        fun newPair(): KeyPair = KeyPairGenerator.getInstance("EC").run {
            initialize(ECGenParameterSpec("secp256r1"))
            generateKeyPair()
        }
    }
}

/** A [KeyVault] in memory. */
class FakeVault : KeyVault {
    private var current: SshIdentity? = null

    /** How many keys were created. */
    var created = 0

    override fun identity(): SshIdentity = current ?: regenerate()

    override fun regenerate(): SshIdentity = SoftwareIdentity().also {
        current = it
        created += 1
    }
}

/** A scripted [Review]: the commits and changes a test puts into it, and the comments it got. */
class FakeReview : Review {
    /** The commits, newest first. */
    val commits = mutableListOf<CommitInfo>()

    /** The uncommitted files. */
    var uncommitted: List<ReviewFile> = emptyList()

    /** The files of each commit, by its id. */
    val changes = mutableMapOf<String, List<ReviewFile>>()

    /** The whole diffs of files whose diff is cut, by path. */
    val wholes = mutableMapOf<String, ReviewFile>()

    /** The comments that arrived: the commit's id, the path, the line and the text. */
    val comments = mutableListOf<Sent>()

    /** If set, the next request fails with it once. */
    var failure: Exception? = null

    /** If set, a request waits for it before it answers. */
    var gate: CompletableDeferred<Unit>? = null

    /** One comment that arrived. */
    data class Sent(val commit: String?, val path: String, val line: DiffLine, val text: String)

    /** What every request does before it answers: wait for [gate], then throw [failure] once, each if set. */
    private suspend fun answer() {
        gate?.await()
        failure?.let {
            failure = null
            throw it
        }
    }

    override suspend fun log(limit: Int, skip: Int): CommitLog {
        answer()
        val page = commits.drop(skip)
        return CommitLog("main", uncommitted.size, page.take(limit), page.size > limit)
    }

    override suspend fun change(commit: String?): Change {
        answer()
        return Change(if (commit == null) uncommitted else changes.getValue(commit), leftOut = 0)
    }

    override suspend fun whole(file: ReviewFile): ReviewFile {
        answer()
        return wholes.getValue(file.path)
    }

    override suspend fun comment(commit: String?, file: ReviewFile, line: DiffLine, text: String) {
        answer()
        comments.add(Sent(commit, file.path, line, text))
    }
}

/**
 * A changed file for a [FakeReview], with the diff the app itself makes of two contents.
 *
 * @param before The old content; null for a new file.
 * @param after The new content; null for a deleted one.
 */
fun reviewFile(path: String, before: String?, after: String?): ReviewFile = ReviewFile(
    path = path,
    oldPath = null,
    status = if (before == null) "added" else if (after == null) "deleted" else "changed",
    old = before?.let { "old-$path" },
    new = after?.let { "new-$path" },
    diff = fileDiff(path, before.orEmpty(), after.orEmpty()),
)
