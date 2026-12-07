/**
 * Supervision of the bridge process (`calu ide`), whatever launcher starts it.
 *
 *     status: stopped --ensureStarted()--> starting --ide.initialize ok--> running
 *                                             |                               |
 *                        calu not found ------+--> missing                    |
 *                        start/initialize error --> error        unexpected exit --> exited
 *     running --stop()--> stopped        exited/error/missing --ensureStarted()/restart()--> starting
 *
 *     launcher.reconnects (SSH): unexpected exit --> wait reconnectDelayMs(n) --> starting --> ...
 *                                (not after a diagnosis that says a new start cannot help)
 *
 *     request(method, params) ──► calu ide
 *         error -32010, interactive ──► one prompt for the calu user password (shared by
 *                                       concurrent requests)
 *                                         ├─ password ──► ide.unlock ── ok ──► same request again
 *                                         │                           └─ refused ──► prompt again
 *                                         └─ cancelled ──► the waiting requests fail with
 *                                                          NOT_DONE_NO_PASSWORD, `locked` is true
 *         error -32010, background  ──► passed to the caller, never a prompt
 *     session(method, params) = request("session.call", {method, params})
 *
 *     start: ide.initialize ok ──► password in memory? ──► ide.unlock ── refused ──► forget it
 *
 * The one-password rule (spec sections 8 and 10): the calu user password the user typed is kept
 * in a `PasswordMemory`. It is a variable, never a file, a setting or a log. It lasts until the
 * IDE closes, or until the bridge refuses it. A restarted bridge is unlocked with it without a
 * prompt. An empty entry is sent
 * like any other. Nothing here refuses one; an empty user password itself means calu never asks.
 * The decisions are in `logic/Unlock.kt`.
 *
 * Ported from `extensions/vscode/src/bridge.ts`; no IntelliJ Platform dependency.
 */
package io.github.kadeng.calu.bridge

import io.github.kadeng.calu.json.EMPTY_OBJECT
import io.github.kadeng.calu.json.asObj
import io.github.kadeng.calu.json.int
import io.github.kadeng.calu.json.str
import io.github.kadeng.calu.logic.ExplicitAction
import io.github.kadeng.calu.logic.NeedAction
import io.github.kadeng.calu.logic.PasswordNeed
import io.github.kadeng.calu.logic.RoundEnd
import io.github.kadeng.calu.logic.RoundOutcome
import io.github.kadeng.calu.logic.UnlockResult
import io.github.kadeng.calu.logic.UnlockState
import io.github.kadeng.calu.logic.initialUnlockState
import io.github.kadeng.calu.logic.notDoneText
import io.github.kadeng.calu.logic.onDismiss
import io.github.kadeng.calu.logic.onExplicitUnlock
import io.github.kadeng.calu.logic.onNeedsPassword
import io.github.kadeng.calu.logic.onRoundAborted
import io.github.kadeng.calu.logic.onStatusLocked
import io.github.kadeng.calu.logic.onStoredResult
import io.github.kadeng.calu.logic.onUnlockRefused
import io.github.kadeng.calu.logic.onUnlockResult
import io.github.kadeng.calu.protocol.BridgeError
import io.github.kadeng.calu.protocol.CLIENT_NAME
import io.github.kadeng.calu.protocol.PROTOCOL_VERSION
import io.github.kadeng.calu.protocol.unlockedLogins
import io.github.kadeng.calu.rpc.RpcClient
import io.github.kadeng.calu.rpc.RpcClosedException
import io.github.kadeng.calu.rpc.RpcEvent
import io.github.kadeng.calu.rpc.RpcRequestException
import io.github.kadeng.calu.state.BridgeStatus
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlin.concurrent.thread

/** Milliseconds to wait for `ide.shutdown` and for the process to end before it is killed. */
const val STOP_TIMEOUT_MS: Long = 5000

/** Characters of the bridge's stderr kept for the diagnosis of an unexpected end. */
const val STDERR_TAIL_CHARS: Int = 4000

/**
 * The bridge's status as the chat view shows it.
 *
 * @property status One of the `BridgeStatus` names.
 * @property message Why (for "missing", "error", "exited", and while connecting again); else `null`.
 * @property version calu's version while "running"; else `null`.
 */
data class BridgeStatusInfo(val status: String, val message: String? = null, val version: String? = null)

/** Holds the accepted calu user password in memory until the IDE closes or the bridge refuses it. Thread-safe. */
class PasswordMemory {
    /** The password the bridge accepted last; `null` if none was typed yet or it was refused. */
    @Volatile
    var password: String? = null
}

/** Asks the user for the calu user password. The implementation shows a dialog; tests answer from a list. */
fun interface PasswordPrompt {
    /**
     * Ask for the calu user password (the text is `promptText(problem, left)`).
     *
     * @param problem Why the previous entry was not accepted (the bridge's message); `null` for
     *   the first entry of a round.
     * @param left How many entries the round still allows after a refused one; `null` for the
     *   first entry.
     * @return The password (possibly empty), or `null` if the user cancelled.
     */
    suspend fun ask(problem: String?, left: Int?): String?
}

/**
 * Owner of the bridge process of one project.
 *
 * @param launcher Starts the process.
 * @param scope Scope of the background work (reader threads' callbacks, reconnects); cancelling
 *   it does not stop the process: call `dispose`.
 * @param clientVersion Version string sent in `ide.initialize`.
 * @param prompt Asks for the password.
 * @param memory Where the accepted password is kept in memory; shared by the supervisors of one
 *   IDE process that reach the same calu. A password the bridge refuses is removed from it.
 * @param log Receives the bridge's stderr and lifecycle messages (never a password).
 * @param delayMs The reconnect wait; replaced in tests.
 */
class BridgeSupervisor(
    private val launcher: BridgeLauncher,
    private val scope: CoroutineScope,
    private val clientVersion: String,
    private val prompt: PasswordPrompt,
    private val memory: PasswordMemory = PasswordMemory(),
    private val log: (String) -> Unit = {},
    private val delayMs: (Int) -> Long = ::reconnectDelayMs,
) {
    /** One running bridge process with its RPC connection. */
    private class Running(val process: BridgeProcess, val rpc: RpcClient) {
        @Volatile var stopping = false
        @Volatile var unlock: UnlockState = initialUnlockState()
        @Volatile var round: CompletableDeferred<RoundEnd>? = null
        val exited = CompletableDeferred<Unit>()
        val stderrTail = StringBuilder()
    }

    private val lock = Any()
    private val startMutex = Mutex()

    @Volatile private var running: Running? = null

    @Volatile private var reportedLocked = false

    @Volatile private var disposed = false
    private var reconnectJob: Job? = null
    private var reconnectAttempt = 0
    private val statusFlow = MutableStateFlow(BridgeStatusInfo(BridgeStatus.STOPPED))

    /** Called on the reader thread for every notification of the bridge, in arrival order. */
    @Volatile var onNotification: (RpcEvent) -> Unit = {}

    /**
     * The further receivers of every notification. The reader thread calls them after
     * `onNotification`, in the order they were added. The file synchronisation listens here for
     * `ide.fs.changed`, after the chat has applied a session event.
     */
    val notificationListeners: MutableList<(RpcEvent) -> Unit> = java.util.concurrent.CopyOnWriteArrayList()

    /** Called with the new value when `locked` changes. */
    @Volatile var onLockedChange: (Boolean) -> Unit = {}

    /** Result of the last successful `ide.initialize`; `null` while not running. */
    @Volatile var initializeResult: JsonObject? = null
        private set

    /** The process status; a new value for every change. */
    val status: StateFlow<BridgeStatusInfo> get() = statusFlow

    /** The launcher's mode name ("local", "wsl", "ssh", "scripted"). */
    val launcherKind: String get() = launcher.kind

    /**
     * True if a protected credential exists and the bridge holds no login for it: after a
     * cancelled prompt, a refused remembered password, error -32010 without a held login, or as
     * last reported through `noteStatusLocked`. False while no bridge process runs.
     */
    val locked: Boolean get() = running?.unlock?.locked ?: false

    /**
     * Start the bridge if it is not running, and wait until `ide.initialize` succeeded.
     * Concurrent calls share one start.
     *
     * @return The `ide.initialize` result.
     * @throws LaunchException if calu is not found (status "missing"), the process cannot be
     *   started or `ide.initialize` fails (status "error"). The message is also in `status`.
     */
    suspend fun ensureStarted(): JsonObject = startMutex.withLock {
        val r = running
        val init = initializeResult
        if (r != null && init != null && statusFlow.value.status == BridgeStatus.RUNNING) return init
        startProcess()
    }

    /**
     * Stop the bridge, then start it again.
     *
     * @return The new `ide.initialize` result.
     * @throws LaunchException like `ensureStarted`.
     * @throws CancellationException If the caller is cancelled while the bridge stops. Then the
     *   bridge stays stopped and is not started again.
     */
    suspend fun restart(): JsonObject {
        stop()
        return ensureStarted()
    }

    /**
     * Send a request to the running bridge. If the bridge answers that a password is needed
     * (error -32010) and the request is interactive, the user is asked once (one prompt for all
     * concurrent requests), the password goes to the bridge with `ide.unlock`, and the request is
     * sent again without a password (rules: `onNeedsPassword`). `ide.unlock` itself is sent as it is.
     *
     * @param method A bridge request method.
     * @param params Its params (without `password`).
     * @param interactive False for requests the user did not ask for (start-up, timers): no
     *   prompt is shown and error -32010 is passed to the caller.
     * @return The response's `result`.
     * @throws IllegalStateException if the bridge is not running.
     * @throws RpcRequestException for an error answer, also -32010 if no password unlocked the
     *   bridge. The message is then `notDoneText`'s in two cases: the user cancelled, before or
     *   after the request started, or every password of the round was refused. In any other
     *   case it is the bridge's own message.
     * @throws RpcClosedException if the bridge exits before answering.
     */
    suspend fun request(method: String, params: JsonObject = EMPTY_OBJECT, interactive: Boolean = true): JsonElement {
        val startedAtDismissals = running?.unlock?.dismissals ?: 0
        var retries = 0
        while (true) {
            val r = requireRunning()
            val sentAtUnlocks = r.unlock.unlocks
            try {
                return r.rpc.request(method, params)
            } catch (error: RpcRequestException) {
                if (error.code != BridgeError.NEEDS_PASSWORD || method == "ide.unlock") throw error
                val need = PasswordNeed(interactive, unlockedLogins(error.data), startedAtDismissals, sentAtUnlocks, retries)
                val end = unlockFor(r, need)
                if (end != RoundEnd.UNLOCKED) {
                    val text = notDoneText(r.unlock, need, end) ?: throw error
                    throw RpcRequestException(error.method, error.code, text, error.data)
                }
            }
            retries++
        }
    }

    /**
     * Send a request of the session protocol to the attached session (`session.call`).
     *
     * @param method A session request method, e.g. "chat.send".
     * @param params Its params.
     * @param interactive See `request`.
     * @return The session's result.
     * @throws IllegalStateException if the bridge is not running.
     * @throws RpcRequestException like `request`; -32015 if no session is attached; the session's
     *   own errors with their code.
     * @throws RpcClosedException if the bridge exits before answering.
     */
    suspend fun session(method: String, params: JsonObject = EMPTY_OBJECT, interactive: Boolean = true): JsonElement =
        request("session.call", buildJsonObject { put("method", JsonPrimitive(method)); put("params", params) }, interactive)

    /**
     * Open the password prompt now (the chat's "Unlock" button), also after an earlier cancel.
     * Starts the bridge if it does not run; joins a prompt that is open; asks nothing if a login
     * is held.
     *
     * @return True if the bridge holds a login afterwards.
     * @throws LaunchException if the bridge cannot be started.
     */
    suspend fun unlock(): Boolean {
        ensureStarted()
        val r = requireRunning()
        val decision = synchronized(lock) { onExplicitUnlock(r.unlock).also { r.unlock = it.state } }
        reportLocked()
        val end = when (decision.action) {
            ExplicitAction.NONE -> null
            ExplicitAction.JOIN -> r.round?.await()
            ExplicitAction.PROMPT -> runRoundRegistered(r)
        }
        return end == RoundEnd.UNLOCKED || r.unlock.unlocked.isNotEmpty()
    }

    /**
     * Take over the bridge's own report of `locked` (`ide.status.locked`). Calls
     * `onLockedChange` if the value changes. Does nothing while no bridge process runs.
     *
     * @param locked The reported value (false if the member is missing).
     */
    fun noteStatusLocked(locked: Boolean) {
        val r = running ?: return
        synchronized(lock) { r.unlock = onStatusLocked(r.unlock, locked) }
        reportLocked()
    }

    /**
     * Stop the bridge: send `ide.shutdown`, close stdin, wait for the end and kill the process
     * after `STOP_TIMEOUT_MS`. A pending reconnect is cancelled. Postcondition: status "stopped".
     * Sessions keep running: they belong to `calu serve`, not to the bridge. Throws nothing but
     * the cancellation of the calling coroutine.
     */
    suspend fun stop() {
        synchronized(lock) { reconnectJob?.cancel(); reconnectJob = null; reconnectAttempt = 0 }
        val r = running
        if (r == null) {
            setStatus(BridgeStatusInfo(BridgeStatus.STOPPED))
            return
        }
        r.stopping = true
        try {
            withTimeoutOrNull(STOP_TIMEOUT_MS) { r.rpc.request("ide.shutdown") }
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) {
            // The process may be gone already; the wait below decides.
        }
        withContext(Dispatchers.IO) {
            try {
                r.process.stdin.close()
            } catch (_: Exception) {
            }
        }
        if (withTimeoutOrNull(STOP_TIMEOUT_MS) { r.exited.await() } == null) {
            r.process.destroy(true)
            withTimeoutOrNull(STOP_TIMEOUT_MS) { r.exited.await() }
        }
        setStatus(BridgeStatusInfo(BridgeStatus.STOPPED))
    }

    /**
     * End the process without the shutdown handshake (the project closes). No reconnect follows.
     * The process is asked to end first; it is killed if it still runs after `STOP_TIMEOUT_MS`.
     */
    fun dispose() {
        disposed = true
        synchronized(lock) { reconnectJob?.cancel(); reconnectJob = null }
        val r = running ?: return
        r.stopping = true
        r.process.destroy(false)
        thread(isDaemon = true, name = "calu-bridge-kill") {
            if (r.process.waitFor(STOP_TIMEOUT_MS) == null) r.process.destroy(true)
        }
    }

    /**
     * Start the process and run `ide.initialize` (body of `ensureStarted`, under `startMutex`).
     *
     * @return The `ide.initialize` result.
     * @throws LaunchException see `ensureStarted`.
     */
    private suspend fun startProcess(): JsonObject {
        setStatus(BridgeStatusInfo(BridgeStatus.STARTING, launcher.startingText()))
        log("[calu] starting the bridge (${launcher.kind}): ${launcher.describe()}")
        val process = try {
            withContext(Dispatchers.IO) { launcher.launch() }
        } catch (error: LaunchException) {
            fail(if (error.missing) BridgeStatus.MISSING else BridgeStatus.ERROR, error.message ?: "calu could not be started.", error.missing)
        }
        val r = connect(process)
        running = r
        val result: JsonObject
        try {
            result = r.rpc.request(
                "ide.initialize",
                buildJsonObject { put("client", JsonPrimitive(CLIENT_NAME)); put("client_version", JsonPrimitive(clientVersion)) },
            ).asObj() ?: EMPTY_OBJECT
        } catch (error: CancellationException) {
            throw error
        } catch (error: Exception) {
            r.stopping = true
            r.process.destroy(true)
            withTimeoutOrNull(STOP_TIMEOUT_MS) { r.exited.await() }
            val code = r.process.waitFor(1)
            val diagnosis = code?.let { launcher.diagnose(it, synchronized(r.stderrTail) { r.stderrTail.toString() }) }
            if (diagnosis != null && diagnosis.retry && launcher.reconnects) scheduleReconnect(diagnosis.message)
            fail(BridgeStatus.ERROR, diagnosis?.message ?: "calu ide did not initialize: ${errorText(error)}", false, keepStatus = diagnosis?.retry == true && launcher.reconnects)
        }
        val spoken = result.int("protocol_version")
        if (spoken != null && spoken != PROTOCOL_VERSION) {
            log("[calu] calu speaks protocol $spoken, the plugin $PROTOCOL_VERSION: update both to the same version.")
        }
        initializeResult = result
        unlockWithRemembered(r)
        if (running !== r) fail(BridgeStatus.ERROR, "calu ide exited while it started.", false)
        synchronized(lock) { reconnectAttempt = 0 }
        setStatus(BridgeStatusInfo(BridgeStatus.RUNNING, null, result.str("bridge_version")))
        return result
    }

    /**
     * Connect an RPC client to a started process: one thread reads stdout, one stderr, one waits
     * for the end. The end closes the client and sets the status ("exited", or a new start for a
     * launcher that reconnects).
     *
     * @param process The started process.
     * @return The record of the running bridge.
     */
    private fun connect(process: BridgeProcess): Running {
        val out = process.stdin
        val writeLock = Any()
        lateinit var r: Running
        val rpc = RpcClient(
            write = { line -> synchronized(writeLock) { out.write(line.toByteArray(Charsets.UTF_8)); out.flush() } },
            onEvent = { event ->
                if (running === r) {
                    onNotification(event)
                    for (listener in notificationListeners) listener(event)
                }
            },
            onProtocolError = { message -> log("[calu] protocol: $message") },
        )
        r = Running(process, rpc)
        val reader = thread(isDaemon = true, name = "calu-bridge-stdout") {
            try {
                val input = process.stdout.reader(Charsets.UTF_8)
                val buffer = CharArray(1 shl 16)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    try {
                        rpc.feed(String(buffer, 0, n))
                    } catch (error: Exception) {
                        log("[calu] a notification could not be handled: ${error.message}")
                    }
                }
            } catch (_: Exception) {
            }
        }
        val errors = thread(isDaemon = true, name = "calu-bridge-stderr") {
            try {
                process.stderr.bufferedReader(Charsets.UTF_8).forEachLine { line ->
                    log(line)
                    synchronized(r.stderrTail) {
                        r.stderrTail.append(line).append('\n')
                        if (r.stderrTail.length > STDERR_TAIL_CHARS) r.stderrTail.delete(0, r.stderrTail.length - STDERR_TAIL_CHARS)
                    }
                }
            } catch (_: Exception) {
            }
        }
        thread(isDaemon = true, name = "calu-bridge-wait") {
            val code = try {
                process.waitFor(0)
            } catch (_: InterruptedException) {
                null
            }
            reader.join(2000)
            errors.join(500)
            val description = "exited with code ${code ?: "?"}"
            rpc.close("calu ide $description")
            log("[calu] the bridge $description")
            if (running === r) {
                running = null
                initializeResult = null
                reportLocked()
                if (!r.stopping && !disposed) onUnexpectedExit(r, code ?: -1, description)
            }
            r.exited.complete(Unit)
        }
        return r
    }

    /**
     * Report an unexpected end of the bridge and, for a launcher that reconnects, plan a new start.
     *
     * @param r The ended process.
     * @param code Its exit code.
     * @param description "exited with code N".
     */
    private fun onUnexpectedExit(r: Running, code: Int, description: String) {
        val diagnosis = launcher.diagnose(code, synchronized(r.stderrTail) { r.stderrTail.toString() })
        val message = diagnosis?.message ?: "calu ide $description."
        if (launcher.reconnects && diagnosis?.retry != false) {
            setStatus(BridgeStatusInfo(BridgeStatus.EXITED, message))
            scheduleReconnect(message)
        } else {
            setStatus(BridgeStatusInfo(BridgeStatus.EXITED, message))
        }
    }

    /**
     * Start the bridge again after the wait of the next attempt, until a start succeeds, a
     * diagnosis says that it cannot, or `stop`/`dispose` is called.
     *
     * @param why The message of the failure that led here.
     */
    private fun scheduleReconnect(why: String) {
        synchronized(lock) {
            if (disposed || reconnectJob?.isActive == true) return
            val attempt = ++reconnectAttempt
            reconnectJob = scope.launch {
                val wait = delayMs(attempt)
                setStatus(BridgeStatusInfo(BridgeStatus.EXITED, "$why Connecting again in ${(wait + 999) / 1000} s (attempt $attempt)."))
                delay(wait)
                synchronized(lock) { reconnectJob = null }
                try {
                    ensureStarted()
                } catch (_: LaunchException) {
                    // startProcess planned the next attempt if one can help.
                }
            }
        }
    }

    /**
     * Return the running bridge process.
     *
     * @return The record of the process.
     * @throws IllegalStateException if no bridge process runs or its connection is closed.
     */
    private fun requireRunning(): Running {
        val r = running
        if (r == null || r.rpc.closed) throw IllegalStateException("The calu bridge is not running.")
        return r
    }

    /** Call `onLockedChange` if `locked` differs from the value reported last. */
    private fun reportLocked() {
        val now = locked
        val changed = synchronized(lock) { (now != reportedLocked).also { reportedLocked = now } }
        if (changed) onLockedChange(now)
    }

    /**
     * Handle error -32010 of one request: fail, retry, wait for the open prompt, or open one.
     *
     * @param r The process that answered.
     * @param need The request's facts.
     * @return `RoundEnd.UNLOCKED` if the request is to be sent again (also for `RETRY`); else
     *   how the round it opened or joined ended, or `null` if it fails without one (`FAIL`, or
     *   the round to join was already over).
     */
    private suspend fun unlockFor(r: Running, need: PasswordNeed): RoundEnd? {
        val decision = synchronized(lock) { onNeedsPassword(r.unlock, need).also { r.unlock = it.state } }
        reportLocked()
        return when (decision.action) {
            NeedAction.FAIL -> null
            NeedAction.RETRY -> RoundEnd.UNLOCKED
            NeedAction.JOIN -> r.round?.await()
            NeedAction.PROMPT -> runRoundRegistered(r)
        }
    }

    /**
     * Run a prompt round and register it as the open one, so that other requests can wait for
     * it. Precondition: `r.unlock.promptOpen` is true.
     *
     * @param r The process to unlock.
     * @return How the round ended; `ABORTED` for a cancelled coroutine or any failure.
     *   Postcondition: no prompt is open in the state.
     */
    private suspend fun runRoundRegistered(r: Running): RoundEnd {
        val round = CompletableDeferred<RoundEnd>()
        r.round = round
        val end = try {
            runRound(r)
        } catch (error: CancellationException) {
            RoundEnd.ABORTED
        } catch (error: Exception) {
            log("[calu] unlocking failed: ${errorText(error)}")
            RoundEnd.ABORTED
        }
        r.round = null
        synchronized(lock) { if (r.unlock.promptOpen) r.unlock = onRoundAborted(r.unlock) }
        reportLocked()
        round.complete(end)
        return end
    }

    /**
     * Ask for a password and send it with `ide.unlock` until it is accepted, the user cancels,
     * or `MAX_ATTEMPTS_PER_ROUND` entries were refused. An accepted password is put into the
     * `PasswordMemory`.
     *
     * @param r The process to unlock.
     * @return `UNLOCKED` after an accepted password, `DISMISSED` after a cancel, `REFUSED` after
     *   `MAX_ATTEMPTS_PER_ROUND` refused passwords.
     * @throws Exception what the prompt throws, and errors of `ide.unlock` other than -32010.
     */
    private suspend fun runRound(r: Running): RoundEnd {
        var problem: String? = null
        var left: Int? = null
        var attempt = 1
        while (true) {
            val password = prompt.ask(problem, left)
            if (password == null) {
                synchronized(lock) { r.unlock = onDismiss(r.unlock) }
                reportLocked()
                return RoundEnd.DISMISSED
            }
            val step = try {
                val result = r.rpc.request("ide.unlock", buildJsonObject { put("password", JsonPrimitive(password)) })
                memory.password = password
                synchronized(lock) { onUnlockResult(r.unlock, unlockFacts(result)) }
            } catch (error: RpcRequestException) {
                if (error.code != BridgeError.NEEDS_PASSWORD) throw error
                synchronized(lock) { onUnlockRefused(r.unlock, error.bridgeMessage, attempt) }
            }
            synchronized(lock) { r.unlock = step.state }
            reportLocked()
            when (step.outcome) {
                RoundOutcome.DONE -> return RoundEnd.UNLOCKED
                RoundOutcome.GIVE_UP -> return RoundEnd.REFUSED
                RoundOutcome.ASK_AGAIN -> {}
            }
            problem = step.problem
            left = step.left
            attempt++
        }
    }

    /**
     * Send the password kept in memory with `ide.unlock`, right after `ide.initialize`. A
     * refused password is forgotten; the next interactive request that needs one asks. Other
     * failures are logged and change nothing. Throws nothing but the cancellation of the calling
     * coroutine.
     *
     * @param r The new process.
     */
    private suspend fun unlockWithRemembered(r: Running) {
        val password = memory.password ?: return
        try {
            val decision = try {
                val result = r.rpc.request("ide.unlock", buildJsonObject { put("password", JsonPrimitive(password)) })
                onStoredResult(r.unlock, unlockFacts(result), false)
            } catch (error: RpcRequestException) {
                val refused = error.code == BridgeError.NEEDS_PASSWORD
                if (!refused) log("[calu] unlocking with the password in memory failed: ${error.bridgeMessage}")
                onStoredResult(r.unlock, null, refused)
            }
            synchronized(lock) { r.unlock = decision.state }
            if (decision.forget) {
                memory.password = null
                log("[calu] the password in memory was refused; it is forgotten.")
            }
            reportLocked()
        } catch (error: CancellationException) {
            throw error
        } catch (error: Exception) {
            log("[calu] the password in memory was not used: ${errorText(error)}")
        }
    }

    /**
     * Set an error status, log the message, and throw it.
     *
     * @param status "error" or "missing".
     * @param message User-facing message.
     * @param missing Whether calu itself was not found.
     * @param keepStatus True if a reconnect was planned and its status message must stay.
     * @return Never returns normally.
     * @throws LaunchException always.
     */
    private fun fail(status: String, message: String, missing: Boolean, keepStatus: Boolean = false): Nothing {
        if (!keepStatus) setStatus(BridgeStatusInfo(status, message))
        log("[calu] $message")
        throw LaunchException(missing, message)
    }

    /**
     * Publish a status.
     *
     * @param info The new status.
     */
    private fun setStatus(info: BridgeStatusInfo) {
        statusFlow.value = info
    }
}

/**
 * Reduce an `ide.unlock` result to the fact the decisions use, tolerating a missing member.
 *
 * @param result The result as received (any JSON value).
 * @return The login names in `result.unlocked` (empty if missing).
 */
fun unlockFacts(result: JsonElement?): UnlockResult = UnlockResult(unlockedLogins(result))

/**
 * Return a printable message for any failure of a bridge request.
 *
 * @param error The caught exception.
 * @return For an `RpcRequestException` the bridge's message without method and code; else the
 *   exception's message, or its class name if it has none.
 */
fun errorText(error: Throwable): String = when (error) {
    is RpcRequestException -> error.bridgeMessage
    else -> error.message ?: error.javaClass.simpleName
}

/**
 * Return the error code of a failed bridge request.
 *
 * @param error The caught exception.
 * @return The JSON-RPC error code, or `null` if it is not an `RpcRequestException`.
 */
fun errorCode(error: Throwable): Int? = (error as? RpcRequestException)?.code
