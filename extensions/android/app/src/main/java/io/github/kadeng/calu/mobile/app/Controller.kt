package io.github.kadeng.calu.mobile.app

import io.github.kadeng.calu.mobile.chat.ChatPhase
import io.github.kadeng.calu.mobile.chat.ChatSession
import io.github.kadeng.calu.mobile.chat.ChatState
import io.github.kadeng.calu.mobile.chat.NewSession
import io.github.kadeng.calu.mobile.chat.hasEnded
import io.github.kadeng.calu.mobile.chat.placeholderFor
import io.github.kadeng.calu.mobile.chat.sessionId
import io.github.kadeng.calu.mobile.data.SettingsStore
import io.github.kadeng.calu.mobile.data.isMuted
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.herd.Changed
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.Escalation
import io.github.kadeng.calu.mobile.herd.Herd
import io.github.kadeng.calu.mobile.herd.NeedsPassword
import io.github.kadeng.calu.mobile.herd.SessionInfo
import io.github.kadeng.calu.mobile.herd.TooOld
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.review.ReviewSession
import io.github.kadeng.calu.mobile.review.ReviewState
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.mobile.ssh.ChangedHostKey
import io.github.kadeng.calu.mobile.ssh.KeyRefused
import io.github.kadeng.calu.mobile.ssh.KeyVault
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.ssh.UnknownHostKey
import io.github.kadeng.calu.mobile.ssh.authorizedKeysLine
import io.github.kadeng.calu.mobile.ssh.fingerprint
import io.github.kadeng.calu.mobile.ssh.publicKeyBlob
import io.github.kadeng.calu.mobile.terminal.TerminalDisplay
import io.github.kadeng.calu.mobile.terminal.TerminalSession
import io.github.kadeng.calu.mobile.terminal.TerminalSize
import io.github.kadeng.calu.mobile.terminal.TermlibDisplay
import io.github.kadeng.calu.mobile.web.LocalWebProxy
import io.github.kadeng.calu.mobile.web.WebIdentity
import io.github.kadeng.calu.mobile.web.chatPanePath
import io.github.kadeng.calu.mobile.web.keystoreWebIdentity
import io.github.kadeng.calu.mobile.web.servesChatPane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.selects.select
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.IOException

/** The most turns of a conversation the app asks for; the bridge gives no more in one answer. */
const val HISTORY_MOST = 200

/** How many turns the history view asks for first. */
const val HISTORY_FIRST = 50

/** How long `calu web` may take to answer before a chat opens without its chat pane, in milliseconds. */
private const val PANE_ANSWER_MS = 5_000L

/** How long the server may take to list the coding agents for a new session, in milliseconds. */
private const val AGENTS_ANSWER_MS = 10_000L

/** Why a connection was given up on which nothing arrives. */
private const val NO_ANSWER = "The server does not answer."

/** The state of the connection to the server. */
sealed interface Link {
    /** No connection, and none wanted. */
    data object Offline : Link

    /** A connection is being opened. */
    data object Connecting : Link

    /**
     * The server showed a host key the user has to accept before the app goes on.
     *
     * @property fingerprint The key the server showed.
     * @property previous The key the app trusted for this server until now; null for a server
     *   it sees for the first time.
     */
    data class HostKey(val fingerprint: String, val previous: String?) : Link

    /**
     * The server needs the calu user password.
     *
     * @property wrong True after a password the server did not accept.
     */
    data class Password(val wrong: Boolean) : Link

    /** Connected; [version] is the server's calu version. */
    data class Online(val version: String) : Link

    /**
     * The connection failed or was lost.
     *
     * @property message Why, for the user.
     * @property retrying True if the app tries again by itself.
     */
    data class Failed(val message: String, val retrying: Boolean) : Link
}

/**
 * The history view of one session.
 *
 * @property turns The turns, oldest first; null while they load.
 * @property total How many turns the conversation has.
 * @property limit How many turns were asked for.
 */
data class HistoryState(val session: SessionInfo, val turns: List<Turn>?, val total: Int, val limit: Int)

/** The four parts of the app once it is connected. */
enum class Tab { WAITING, SESSIONS, TERMINAL, SETTINGS }

/**
 * The step whose view is open.
 *
 * @property escalation The step as the server listed it last.
 * @property gone True if it no longer waits although it was not decided here: somebody else
 *   decided it, or its session ended.
 */
data class OpenStep(val escalation: Escalation, val gone: Boolean = false)

/**
 * The way of the app's web view to the server's web interface.
 *
 * @property address The address of the app's own proxy ([LocalWebProxy.address]).
 * @property identity The certificate that both the web view and the proxy show.
 * @property path The page that is opened first, a path on that address, e.g. "/".
 * @property password The calu user password the app logged in with, which signs in to `calu web` as
 *   well; null if the server asked the app for none, and then `calu web` asks for its own.
 */
class WebAccess(val address: String, val identity: WebIdentity, val path: String = "/", val password: String? = null)

/**
 * Everything the screens show.
 *
 * @property loaded True from the first time the connection was online until the user
 *   disconnects or a failure needs the user: the lists are worth showing, even while the
 *   connection is being restored.
 * @property tab The part of the app that is shown while nothing covers it; the list of waiting
 *   steps on each new connection the user makes.
 * @property waiting The steps that wait for a decision, oldest first.
 * @property step The open view of one step, or null. It is shown over everything else.
 * @property showEnded Whether [sessions] includes the sessions that ended last.
 * @property history The open history view, or null.
 * @property chat The open chat with a session, or null. It stays open while the connection
 *   is being restored, with the transcript it had.
 * @property review The review of the changes in the open chat's project, or null. It is shown
 *   over the chat and closes with it.
 * @property web The open web interface, or null. While [chat] is set, it is the chat pane with that
 *   chat's session. It is shown over the chat and the tabs, under [review], and stays open while the
 *   connection is being restored.
 * @property canReview True if the server of the last online connection can show commits and diffs.
 * @property canStart True if the server of the last online connection can start a session
 *   in a directory the app names.
 * @property host The name under which that server stands in the session lists, e.g. in
 *   [SessionInfo.where]; "" if it is not known.
 * @property message A one-off message for the user, e.g. a failed request; null for none.
 * @property busy True while a request of the user runs.
 * @property muteUntil A value of [SettingsStore.muteUntil].
 * @property passwordRemembered True if the app holds a remembered calu user password.
 * @property publicKey The app's public key as a line for `authorized_keys`; "" until it was read.
 * @property keyFingerprint The fingerprint of that key; "" until it was read.
 */
data class AppState(
    val link: Link = Link.Offline,
    val loaded: Boolean = false,
    val tab: Tab = Tab.WAITING,
    val waiting: List<Escalation> = emptyList(),
    val step: OpenStep? = null,
    val sessions: List<SessionInfo> = emptyList(),
    val showEnded: Boolean = false,
    val history: HistoryState? = null,
    val chat: ChatState? = null,
    val review: ReviewState? = null,
    val web: WebAccess? = null,
    val canReview: Boolean = false,
    val canStart: Boolean = false,
    val host: String = "",
    val message: String? = null,
    val busy: Boolean = false,
    val muteUntil: Long = 0,
    val passwordRemembered: Boolean = false,
    val publicKey: String = "",
    val keyFingerprint: String = "",
)

/**
 * The app's state and everything that changes it: the connection with its host key and
 * password questions, the lists, the decisions, and the notifications about new steps.
 *
 * One controller lives as long as the app's process. Its methods are called on the thread of
 * [scope] (the main thread in the app) and return at once; their effect shows in [state].
 *
 * @param settings What the app remembers.
 * @param vault The app's SSH key.
 * @param connector Opens connections.
 * @param notifier Shows notifications about steps that wait.
 * @param scope Runs the controller's coroutines; single-threaded.
 * @param io Runs the reads of the key store.
 * @param webIdentity Reads the app's certificate for its web view, or creates it.
 * @param compute Runs the replay of a session's events when a chat attaches.
 * @param now The clock, in milliseconds since the epoch.
 * @param sleep Waits while the phone may sleep, and keeps it awake while a connection is opened or checked.
 * @param retryDelaysMs The waits before the first, second, ... attempt to restore a lost
 *   connection; the last one repeats.
 * @param openTimeoutMs How long the connection may take to open, and then the login with the first lists.
 * @param pingEveryMs How often the server is asked for a sign of life while the phone is awake.
 * @param pingAsleepMs How often it is asked while the phone sleeps, which wakes the phone.
 * @param pingTimeoutMs How long nothing at all may arrive after that request before the connection
 *   counts as lost.
 * @param newDisplay Makes the picture of a terminal, see [TerminalSession].
 */
class Controller(
    val settings: SettingsStore,
    private val vault: KeyVault,
    private val connector: Connector,
    private val notifier: Notifier,
    private val scope: CoroutineScope,
    private val io: CoroutineDispatcher = Dispatchers.IO,
    private val webIdentity: () -> WebIdentity = { keystoreWebIdentity() },
    private val compute: CoroutineDispatcher = Dispatchers.Default,
    private val now: () -> Long = System::currentTimeMillis,
    private val sleep: Sleep = NeverAsleep,
    private val retryDelaysMs: List<Long> = listOf(5_000, 15_000, 60_000),
    private val openTimeoutMs: Long = 60_000,
    private val pingEveryMs: Long = 30_000,
    private val pingAsleepMs: Long = 300_000,
    private val pingTimeoutMs: Long = 15_000,
    newDisplay: ((ByteArray) -> Unit, (TerminalSize) -> Unit) -> TerminalDisplay = ::TermlibDisplay,
) {
    private val current = MutableStateFlow(
        AppState(muteUntil = settings.muteUntil, passwordRemembered = settings.password != null),
    )

    /** What the screens show. */
    val state: StateFlow<AppState> = current

    /** The open connection. The threads of [web] read it, too. */
    @Volatile
    private var opened: Connected? = null

    /** The shell of the Terminal tab. It ends with the connection. */
    val terminal = TerminalSession(scope, io, newDisplay) { opened?.takeIf { current.value.link is Link.Online }?.shell }

    /**
     * The password that unlocked the database on the last connection; null if none was needed.
     * It is kept in memory while the app restores a lost connection by itself, and forgotten
     * when the user disconnects, after a failure that needs the user, and when the server
     * shows another host key.
     */
    private var password: String? = null

    /** What the user typed and has not sent. */
    val drafts = Drafts()

    /** The proxy of the open web interface; null for none. */
    private var web: LocalWebProxy? = null
    private var connection: Job? = null
    private var wanted = false
    private var attempts = 0
    private var visible = false

    /** Whether the connection is one that an earlier process of the app had ([resume]). */
    private var resumed = false

    /** Whether the user had this connection before, so that a failed attempt is repeated and the user told what it needs. */
    private val restoring: Boolean get() = resumed || current.value.loaded

    /** Holds a value from the moment the connection should be checked until [keepAlive] has seen it. */
    private val checkNow = Channel<Unit>(Channel.CONFLATED)
    private var chat: ChatSession? = null

    /** Waits to open the chat pane over [chat]; null or ended if nothing waits. */
    private var paneOpening: Job? = null

    /** How many requests of the user run now; [AppState.busy] is true while it is not 0. */
    private var running = 0

    /** The review that is open over the chat; null for none. Its state is [AppState.review]. */
    var review: ReviewSession? = null
        private set

    /** The detach of the chat that was closed last on the open connection; null for none. */
    private var detaching: Job? = null

    /**
     * The ids of the open steps that get no notification any more: the user was told about them,
     * by a notification or on screen, or they arrived while notifications were muted. The settings
     * keep them for the next process of the app.
     */
    private val told = settings.told.toMutableSet()

    /** The step a tap on a notification asked for, until the list with it was read; null for none. */
    private var asked: Int? = null

    /** The steps whose decision is on its way to the server. */
    private val deciding = mutableSetOf<Int>()

    init {
        scope.launch { showKey { vault.identity() } }
    }

    /** Whether the user wants a connection: true from [connect] until [disconnect] or a failure that needs the user. */
    val wantsConnection: Boolean get() = wanted

    /**
     * Tell the controller whether the app's screens are visible. A new step gets no
     * notification if the screen shows it (see [onScreen]). A visible screen also asks what
     * the connection needs of the user, so the notification about that is removed.
     *
     * When the screens become visible, a lost connection is restored at once instead of after the
     * rest of its wait, and an open one is asked for a sign of life: Android may have cut it off
     * from the network while another app was on the screen.
     */
    fun setVisible(shown: Boolean) {
        val comes = shown && !visible
        visible = shown
        if (shown) notifier.connectionNeedsUser(null)
        if (comes) checkOrRetry()
    }

    /**
     * Android has a network again, or another one than before: if the app waits to restore a lost
     * connection, it does so now. An open one is asked for a sign of life, because it may
     * have ended with the old network.
     */
    fun networkAvailable() = checkOrRetry()

    /** Ask an open connection for a sign of life now, or restore a lost one now. */
    private fun checkOrRetry() {
        checkNow.trySend(Unit)
        retryNow()
    }

    /** Restore a lost connection now if the app waits to do so; otherwise do nothing. */
    private fun retryNow() {
        if ((current.value.link as? Link.Failed)?.retrying == true) connect()
    }

    /** Show a part of the app. The Waiting and Sessions tabs get fresh lists from the server while it is online. */
    fun showTab(tab: Tab) {
        current.update { it.copy(tab = tab) }
        val lists = tab == Tab.WAITING || tab == Tab.SESSIONS
        if (lists && current.value.link is Link.Online) refresh()
    }

    /**
     * Open the view of a step that waits. A step that is not in the list is looked for in the
     * next list the server gives; if it does not wait there either, a message says so.
     */
    fun openStep(id: Int) {
        asked = id
        val step = current.value.waiting.firstOrNull { it.id == id } ?: return
        asked = null
        current.update { it.copy(step = OpenStep(step)) }
    }

    /** Close the view of the step. What was typed in it stays in [drafts] while the step waits. */
    fun closeStep() {
        current.update { it.copy(step = null) }
        keepDrafts()
    }

    /** Connect to the server of the settings. A connection that exists is replaced. */
    fun connect() {
        wanted = true
        attempts = 0
        start()
    }

    /**
     * Restore the connection that an earlier process of the app had when Android ended it. Other than after
     * [connect], a first attempt that fails is repeated like that of a lost connection. If this
     * process has a connection or opens one, nothing happens.
     */
    fun resume() {
        if (wanted) return
        resumed = true
        connect()
    }

    /**
     * End the connection, and forget what belongs to it: the lists, the open step and history, the chat
     * with its pane and review, the web interface with its proxy, the shell with its last screen, the
     * unsent texts, and the calu user password in memory. A password stored on the phone stays. The
     * notifications about steps are removed, and the connection screen comes back.
     */
    fun disconnect() {
        wanted = false
        resumed = false
        connection?.cancel()
        sleep.maySleep()
        forgetAll()
        told.clear()
        settings.told = told
        asked = null
        notifier.keepOnly(emptySet())
        current.update {
            it.copy(
                link = Link.Offline,
                loaded = false,
                tab = Tab.WAITING,
                waiting = emptyList(),
                sessions = emptyList(),
                step = null,
                history = null,
                chat = null,
            )
        }
    }

    /** Accept the host key the server showed ([Link.HostKey]) and go on connecting. */
    fun trustHostKey() {
        val asked = current.value.link as? Link.HostKey ?: return
        val target = settings.connection
        settings.trustHostKey(target.host, target.port, asked.fingerprint)
        start()
    }

    /**
     * Answer [Link.Password]. Without an open connection, it connects again instead.
     *
     * @param password The calu user password.
     * @param remember True stores it on the phone, encrypted, for later connections, once
     *   the server has accepted it.
     */
    fun submitPassword(password: String, remember: Boolean) {
        val open = opened ?: return start()
        connection?.cancel()
        connection = scope.launch {
            sleep.stayAwake()
            current.update { it.copy(link = Link.Connecting) }
            this@Controller.password = password
            guarded(open) { serve(open, remember) }
        }
    }

    /** Read the lists again. Without an online connection the state gets "Not connected.". */
    fun refresh() = act { herd -> reload(herd) }

    /**
     * Decide a step, then read the lists again. The view of the step closes when the server
     * has taken the decision. If the step was decided already, the state gets a message saying
     * so. Without an online connection nothing is sent, and the state gets "Not connected."
     * instead. If the connection is lost before the server answers, nobody knows whether the
     * decision arrived, and a message says so; after a disconnect by the user it does not.
     *
     * @param id The step.
     * @param decision The decision to send.
     * @param note Text for Claude and for the record; may be "". For [Decision.ANSWER] the answer.
     */
    fun resolve(id: Int, decision: Decision, note: String) = act { herd ->
        deciding += id
        val taken = try {
            herd.resolve(id, decision, note)
        } catch (closed: RpcClosed) {
            if (current.value.link !is Link.Offline) {
                say("The connection was lost before the server confirmed your decision. If the step still waits, decide it again.")
            }
            throw closed
        } finally {
            deciding -= id
        }
        if (!taken) {
            say("This step was decided already.")
        } else if (current.value.step?.escalation?.id == id) {
            closeStep()
        }
        reload(herd)
    }

    /**
     * Choose whether the session list includes the sessions that ended last, then read the
     * lists again. Without an online connection the choice is kept for the next read, and the
     * state gets "Not connected.".
     */
    fun setShowEnded(show: Boolean) {
        current.update { it.copy(showEnded = show) }
        act { herd -> reload(herd) }
    }

    /**
     * Open the history view of a session and load its newest turns. Without an online
     * connection the view stays without turns and the state gets "Not connected.".
     *
     * @param limit How many turns to ask for, at most [HISTORY_MOST].
     */
    fun openHistory(session: SessionInfo, limit: Int = HISTORY_FIRST) {
        val asked = limit.coerceIn(1, HISTORY_MOST)
        current.update { it.copy(history = HistoryState(session, turns = null, total = 0, limit = asked)) }
        act { herd ->
            val history = herd.history(session.id, asked)
            current.update {
                // The user may have closed the view or opened another one meanwhile.
                if (it.history?.session?.id != session.id) it
                else it.copy(history = HistoryState(session, history.turns, history.total, asked))
            }
        }
    }

    /** Close the history view. */
    fun closeHistory() {
        current.update { it.copy(history = null) }
    }

    /**
     * Open the chat with a session: attach it and follow what happens in it. A chat that was
     * open is closed first. The server continues a session that has ended as a new session,
     * if a calu server runs there; otherwise the chat says why it could not attach. Without an
     * online connection nothing is opened and the state gets "Not connected.".
     *
     * Once the session is attached, the chat pane of `calu web` opens over the chat, if `calu web`
     * answers ([openPaneOnceAttached]).
     */
    fun openChat(session: SessionInfo) = chatWith(session, start = null)

    /**
     * Ask the server for a new session and open the chat with it. A chat that was open is
     * closed first. The chat says why if the server does not start the session: no server
     * runs, the directory does not exist, or the server does not serve it. With the server's
     * default setting the new session ends one that runs in the same directory. Without an
     * online connection nothing is asked and the state gets "Not connected."; on a server
     * whose calu cannot start a session in a named directory ([AppState.canStart] is false)
     * the state gets a message that says so. The chat pane opens as in [openChat].
     *
     * @param directory Where Claude works: an absolute path on the server, or one that
     *   begins with `~/`.
     * @param prompt The first message to the agent; blank starts a session that waits for one.
     * @param agent The coding agent and model, one of [agentsIn]; null for the server's default.
     */
    fun startChat(directory: String, prompt: String, agent: AgentChoice? = null) {
        if (current.value.link is Link.Online && !current.value.canStart) {
            return say("The calu on the server is too old to start a session from here. Update calu there.")
        }
        val start = NewSession(directory.trim(), prompt.trim(), agent)
        chatWith(placeholderFor(start, current.value.host), start)
    }

    /**
     * Ask the server what a new session in a directory can run on.
     *
     * @param directory As for [startChat].
     * @return The choices, the server's default first. Empty if there is nothing to choose from: no
     *   connection, no answer within [AGENTS_ANSWER_MS], a server that does not know the
     *   request, or a directory it refuses. A start then takes the default or says what is wrong.
     */
    suspend fun agentsIn(directory: String): List<AgentChoice> {
        val open = opened?.takeIf { current.value.link is Link.Online } ?: return emptyList()
        return try {
            withTimeoutOrNull(AGENTS_ANSWER_MS) { open.herd.agents(directory.trim()) }.orEmpty()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            emptyList()
        }
    }

    /**
     * Open the chat with [session], which exists, or which the server is asked to [start].
     *
     * @param underPane True if the open chat pane has attached this session already: the pane stays,
     *   and the chat attaches with `automatic` of `SessionLink.attach`, which limits when an ended
     *   session is continued. False closes an open pane and opens the one of this session.
     */
    private fun chatWith(session: SessionInfo, start: NewSession?, underPane: Boolean = false) {
        val open = opened?.takeIf { current.value.link is Link.Online } ?: return say("Not connected.")
        if (!underPane) closePane()
        closeReview()
        detaching = chat?.close() ?: detaching
        lateinit var opening: ChatSession
        opening = ChatSession(
            session = session,
            scope = scope,
            compute = compute,
            // A chat that was closed meanwhile may still report; only the open one is shown.
            publish = { shown -> if (chat === opening) current.update { it.copy(chat = shown) } },
            report = ::say,
            start = start,
            keepUnsent = { id, text -> drafts.messages.merge(id, text) { typed, unsent -> "$unsent\n$typed" } },
        )
        chat = opening
        current.update { it.copy(chat = opening.state) }
        // The chat that was closed last detaches first. Its request and this chat's attach
        // would otherwise race to the bridge, and a detach that arrives second detaches this chat.
        opening.follow(open.chat, automatic = underPane, after = detaching)
        if (!underPane) openPaneOnceAttached(open)
    }

    /**
     * Open the chat pane over the chat that was just opened, as soon as its session is attached. It
     * stays closed if `calu web` does not answer within [PANE_ANSWER_MS]: the app's own chat is
     * there then, and its button "Web chat" opens the pane with a page that says what is wrong.
     */
    private fun openPaneOnceAttached(open: Connected) {
        paneOpening = scope.launch {
            val answers = async {
                val port = settings.connection.webPort
                withTimeoutOrNull(PANE_ANSWER_MS) { runInterruptible(io) { servesChatPane { open.web(port) } } } == true
            }
            // The pane needs the session's id, which a new or continued session has only then. An
            // ended session gets no pane: the pane would continue it.
            current.first { state -> state.chat?.let { it.phase == ChatPhase.Attached && !hasEnded(it.view) } == true }
            if (answers.await()) openPane()
        }
    }

    /** Open the chat pane of `calu web` over the open chat, with the chat's session. Without a chat it does nothing. */
    fun openPane() {
        val shown = current.value.chat ?: return
        openWeb(chatPanePath(shown.session, shown.sessionId))
    }

    /** Close the chat pane, or do not open it any more. The app's own chat stays. */
    fun closePane() {
        paneOpening?.cancel()
        paneOpening = null
        if (chat != null) closeWeb()
    }

    /**
     * The chat pane has attached a session. If it is another one than that of the app's own chat,
     * which the user chose in the pane or the server continued, the chat below the pane changes to it,
     * and with it the title, the review and the comments. Without an open pane, or without an
     * online connection, it does nothing.
     *
     * @param id The session's id.
     * @param directory The directory it works in, on the app's server.
     */
    fun paneAttached(id: String, directory: String) {
        val shown = current.value.chat ?: return
        if (web == null || id.isEmpty() || current.value.link !is Link.Online) return
        if (id == shown.sessionId && !hasEnded(shown.view)) return
        val listed = current.value.sessions.firstOrNull { it.id == id }
        val session = listed ?: placeholderFor(NewSession(directory, ""), current.value.host).copy(id = id)
        chatWith(session, start = null, underPane = true)
    }

    /** Close the chat with its pane and detach its session; the session goes on. Then read the lists again. */
    fun closeChat() {
        closePane()
        closeReview()
        detaching = chat?.close() ?: detaching
        chat = null
        current.update { it.copy(chat = null) }
        if (current.value.link is Link.Online) refresh()
    }

    /**
     * Attach the chat's session again, e.g. after an attach that failed or after the session
     * ended. The server continues a session that has ended as a new session (see [openChat]).
     * If the chat's new session was not started yet, the server is asked for it again (see
     * [startChat]); that can start a second session if only the answer to the first request
     * was lost. Without an open chat or an online connection it does nothing.
     */
    fun retryChat() {
        val open = opened?.takeIf { current.value.link is Link.Online } ?: return
        chat?.follow(open.chat)
    }

    /**
     * Open the review of the changes in the open chat's project and read its commits. Without an
     * open chat it does nothing.
     */
    fun openReview() {
        if (chat == null) return
        closeReview()
        lateinit var opening: ReviewSession
        opening = ReviewSession(
            scope = scope,
            source = { opened?.review?.takeIf { current.value.link is Link.Online } },
            publish = { shown -> if (review === opening) current.update { it.copy(review = shown) } },
            report = ::say,
        )
        review = opening
        opening.reload()
    }

    /** Close the review and return to the chat. */
    fun closeReview() {
        review?.close()
        review = null
        current.update { it.copy(review = null) }
    }

    /** Send a message to Claude in the open chat; see [ChatSession.send]. */
    fun sendChat(text: String) {
        chat?.send(text)
    }

    /** The chat's input field took the unsent message back; see [ChatSession.takeUnsent]. */
    fun takeUnsentChat() {
        chat?.takeUnsent()
    }

    /** Interrupt Claude's running turn in the open chat. */
    fun interruptChat() {
        chat?.interrupt()
    }

    /**
     * Allow or deny a step that waits in the open chat's session; see [ChatSession.decide].
     *
     * @param key The escalation's key in the chat's view model.
     * @param note Text for Claude and for the record; may be "".
     */
    fun decideChat(key: String, allow: Boolean, note: String) {
        chat?.decide(key, allow, note)
    }

    /** Answer the questions Claude asked in the open chat; see [ChatSession.answer]. */
    fun answerChat(key: String, answer: String) {
        chat?.answer(key, answer)
    }

    /**
     * Mute or unmute the notifications about steps that wait. A step that arrived during the
     * mute gets no notification after it either.
     *
     * @param until A value of [SettingsStore.muteUntil]; 0 unmutes.
     */
    fun mute(until: Long) {
        settings.muteUntil = until
        current.update { it.copy(muteUntil = until) }
    }

    /**
     * End the connection, remove the notifications about steps, and replace the app's SSH key
     * by a new one. The old private key is deleted, so the app can log in to a server again
     * only after the new public key was installed there. Nothing is changed on any server:
     * the old line stays in its `authorized_keys` until a person removes it, and no private
     * key exists for it any more.
     */
    fun regenerateKey() {
        disconnect()
        scope.launch { showKey { vault.regenerate() } }
    }

    /** Forget the calu user password: the remembered one, and the one the web interface would sign in with. */
    fun forgetPassword() {
        password = null
        remember(null)
    }

    /** Store the calu user password in the settings, or remove it with null, and say so in the state. */
    private fun remember(password: String?) {
        settings.password = password
        current.update { it.copy(passwordRemembered = password != null) }
    }

    /** Take [AppState.message] off the screen. */
    fun dismissMessage() {
        current.update { it.copy(message = null) }
    }

    /**
     * Read the key off the main thread and put its public half into the state. A key that
     * cannot be read puts a message on the screen instead.
     */
    private suspend fun showKey(read: () -> io.github.kadeng.calu.mobile.ssh.SshIdentity) {
        try {
            val public = withContext(io) { read().publicKey }
            current.update {
                it.copy(publicKey = authorizedKeysLine(public), keyFingerprint = fingerprint(publicKeyBlob(public)))
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failed: Exception) {
            say("The app's SSH key could not be read: ${failed.message}")
        }
    }

    /** Cancel what the connection does now and open a new one. */
    private fun start() {
        connection?.cancel()
        drop()
        connection = scope.launch { open() }
    }

    /** Close the open connection, if there is one. An open chat stays, without a connection. */
    private fun drop() {
        if (opened != null) chat?.offline()
        terminal.connectionEnded()
        opened?.herd?.close()
        opened = null
        // A detach that was on its way went with the connection.
        detaching = null
    }

    /**
     * Open a connection and serve it until it ends. A failure the user has to act on (an
     * unknown or changed host key, a refused key, a server that is too old, incomplete
     * settings) stops here with its [Link]; any other goes to [lost], also an attempt that has not
     * ended after [openTimeoutMs]. The phone is kept awake until the first report of the watch
     * was handled, for [pingEveryMs] at most, or until the attempt failed.
     *
     * When the server asks for the password, this returns early with [Link.Password] and
     * keeps the connection open for [submitPassword]. A remembered password the server
     * refuses is forgotten on the way (see [serve]).
     */
    private suspend fun open() {
        val target = settings.connection
        if (!target.complete) return stop("Enter the server and the user first.")
        sleep.stayAwake()
        current.update { it.copy(link = Link.Connecting) }
        val open = try {
            withTimeoutOrNull(openTimeoutMs) {
                connector.open(
                    SshTarget(target.host.trim(), target.port, target.user.trim(), target.command),
                    settings.trustedHostKey(target.host, target.port),
                )
            } ?: return lost(NO_ANSWER)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (unknown: UnknownHostKey) {
            return askUser(Link.HostKey(unknown.fingerprint, previous = null))
        } catch (changed: ChangedHostKey) {
            // It may be another server, which gets no password the user did not give it.
            password = null
            // It holds the password and would sign in with it by itself.
            closeWeb()
            return askUser(Link.HostKey(changed.actual, previous = changed.expected))
        } catch (refused: KeyRefused) {
            return stop(refused.message ?: "The server refused the app's key.")
        } catch (old: TooOld) {
            return stop(old.message ?: "The calu on the server is too old.")
        } catch (failed: Exception) {
            return lost(failed.message ?: failed.toString())
        }
        opened = open
        guarded(open) { serve(open) }
    }

    /** Run [block] on a connection; a failure closes the connection and goes to [lost]. */
    private suspend fun guarded(open: Connected, block: suspend () -> Unit) {
        try {
            block()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failed: Exception) {
            if (opened === open) drop()
            lost(failed.message ?: failed.toString())
        }
    }

    /**
     * Use a connection until it ends: log in ([logIn]), attach the open chat's session again, follow
     * the watch and ask for a sign of life. A report of the watch notifies the user about the new waiting
     * steps, unless the screens show them or notifications are muted (see [changed]).
     *
     * It returns normally only when the user has to enter the password ([Link.Password]).
     *
     * @param remember As for [logIn].
     * @throws IOException when the connection ended or the server stopped answering.
     */
    private suspend fun serve(open: Connected, remember: Boolean = false) {
        val herd = open.herd
        // A network that is gone without a word leaves a request without an answer for good.
        if (!(withTimeoutOrNull(openTimeoutMs) { logIn(herd, remember) } ?: throw IOException(NO_ANSWER))) return
        attempts = 0
        current.update {
            it.copy(link = Link.Online(open.version), loaded = true, canStart = open.canStart, canReview = open.review != null, host = open.host)
        }
        // A chat that was open when the connection ended goes on with the new one, if its
        // session is among the running ones that were just read.
        chat?.reconnected(open.chat) { id ->
            current.value.sessions.any { it.id == id && it.endedAt == null && !it.stale }
        }
        coroutineScope {
            // A report is handled with requests to the server. The collector must not wait for
            // them: while it waits, the connection's other notifications, which are the
            // events of an open chat, pile up behind it. So it only keeps the newest report,
            // which names every waiting step, and a second coroutine handles it.
            val reports = Channel<Changed>(Channel.CONFLATED)
            // Undispatched: the collector listens before the watch's first report can arrive.
            launch(start = CoroutineStart.UNDISPATCHED) { herd.changes.collect { reports.send(it) } }
            val informed = CompletableDeferred<Unit>()
            launch {
                for (report in reports) {
                    // The check of the connection in the other coroutine may end or wait meanwhile.
                    sleep.whileAwake { changed(herd, report) }
                    informed.complete(Unit)
                }
            }
            launch {
                // A pause lets the phone sleep, and what came while it was offline is not notified yet.
                withTimeoutOrNull(pingEveryMs) { informed.await() }
                keepAlive(herd)
            }
            herd.watch()
            throw IOException(herd.awaitEnd())
        }
    }

    /**
     * Log in to the database if the server asks for the password, and load the lists.
     *
     * The password is the one the user entered or the one that is still known from the last
     * connection ([password]), and otherwise the remembered one. A password that the server refuses
     * is forgotten, and the user is asked for another one ([Link.Password]).
     *
     * @param remember True stores the password on the phone once the server has accepted it.
     * @return False if the user has to enter the password.
     */
    private suspend fun logIn(herd: Herd, remember: Boolean): Boolean {
        try {
            reload(herd)
            // This server asks for none, so the web interface does not offer it another one's.
            password = null
        } catch (_: NeedsPassword) {
            val known = password ?: settings.password
            if (known == null || !herd.unlock(known)) {
                forgetPassword()
                askUser(Link.Password(wrong = known != null))
                return false
            }
            password = known
            if (remember) remember(known)
            reload(herd)
        }
        return true
    }

    /**
     * Ask the server for a sign of life every [pingEveryMs], or every [pingAsleepMs] while the phone sleeps,
     * and at once when the screens become visible or Android has another network. The phone is kept awake until
     * the answer is there or the connection counts as lost.
     *
     * The answer waits behind what the server sent before it. The replay of a long session has tens of
     * megabytes, which take a slow network longer than [pingTimeoutMs]. Such a connection is not
     * closed: the app would only ask for the same replay again. So the connection counts as lost once neither
     * the answer nor a single other byte ([Herd.received]) came for [pingTimeoutMs].
     *
     * @throws IOException when the connection counts as lost.
     */
    private suspend fun keepAlive(herd: Herd): Unit = coroutineScope {
        // What asked for a check before this connection was there.
        checkNow.tryReceive()
        while (true) {
            val pause = launch { sleep.pause(pingEveryMs, pingAsleepMs) }
            select {
                pause.onJoin {}
                checkNow.onReceive {}
            }
            pause.cancelAndJoin()
            sleep.stayAwake()
            val answer = async { herd.ping() }
            var before = herd.received
            while (withTimeoutOrNull(pingTimeoutMs) { answer.await() } == null) {
                val now = herd.received
                if (now == before) throw IOException(NO_ANSWER)
                before = now
            }
            sleep.maySleep()
        }
    }

    /**
     * Take a report of the watch: notify about its new steps (those not in [told]),
     * remove the notifications of steps that no longer wait, and read the lists again.
     *
     * A step that arrives while notifications are muted gets none, also not after the mute.
     * A step gets no notification either if the screen shows it when it arrives ([onScreen]).
     */
    private suspend fun changed(herd: Herd, report: Changed) {
        val open = report.waiting.map { it.id }.toSet()
        val fresh = report.waiting.filter { told.add(it.id) }
        told.retainAll(open)
        settings.told = told
        if (!isMuted(settings.muteUntil, now())) fresh.filterNot(::onScreen).forEach(notifier::escalation)
        notifier.keepOnly(open)
        reload(herd)
    }

    /**
     * Whether the user sees a new step without a notification: the app is visible, and nothing
     * covers the list of the Waiting tab or the chat with the step's session. The chat pane covers
     * nothing: it shows the steps of the same session.
     */
    private fun onScreen(step: Escalation): Boolean {
        val shown = current.value
        if (!visible || shown.step != null || shown.review != null) return false
        if (shown.web != null && shown.chat == null) return false
        return shown.chat?.let { it.sessionId == step.sessionId } ?: (shown.tab == Tab.WAITING)
    }

    /**
     * Read the waiting steps and the sessions into the state. The open step is marked as gone
     * if it no longer waits, unless its decision is on its way from here. A step that was
     * asked for is opened ([openStep]).
     */
    private suspend fun reload(herd: Herd) {
        val waiting = herd.waiting()
        val sessions = herd.sessions(current.value.showEnded)
        current.update { state ->
            val step = state.step?.let { open ->
                val now = waiting.firstOrNull { it.id == open.escalation.id }
                if (now != null) OpenStep(now) else open.copy(gone = open.escalation.id !in deciding)
            }
            state.copy(waiting = waiting, sessions = sessions, step = step)
        }
        keepDrafts()
        asked?.let {
            openStep(it)
            if (asked != null) say("This step no longer waits.")
            asked = null
        }
    }

    /** Forget what was typed for the steps that neither wait nor are open. */
    private fun keepDrafts() {
        val shown = current.value
        drafts.keepSteps((shown.waiting + listOfNotNull(shown.step?.escalation)).map { it.id.toString() }.toSet())
    }

    /**
     * Show a link that waits for the user, and let the phone sleep. If the user had this connection before
     * and the app is not visible, a notification says so, because no step is announced until
     * then. During a mute it is silent.
     */
    private fun askUser(link: Link) {
        current.update { it.copy(link = link) }
        if (restoring && !visible) {
            notifier.connectionNeedsUser(current.value, silent = isMuted(settings.muteUntil, now()))
        }
        sleep.maySleep()
    }

    /**
     * End the wish for a connection with a failure only the user can fix, and show it ([askUser],
     * which notifies the user if the app is not visible). It clears [AppState.loaded], so the
     * connection screen comes back in place of the tabs. The next connection may be to another
     * server, so it closes the open step and the history view, and gives up all that [forgetAll]
     * names: the connection, the chat, the web interface, the terminal, the password in memory and
     * the unsent texts.
     *
     * @param message Why, for the user.
     */
    private fun stop(message: String) {
        wanted = false
        forgetAll()
        askUser(Link.Failed(message, retrying = false))
        resumed = false
        current.update {
            it.copy(loaded = false, tab = Tab.WAITING, step = null, history = null, chat = null)
        }
    }

    /**
     * Close the connection and give up what belongs to it and to the server: the chat, the web
     * interface, the terminal with its last screen, the password in memory and the unsent texts. The
     * next connection may be to another server.
     */
    private fun forgetAll() {
        forgetChat()
        closeWeb()
        terminal.leave()
        drop()
        password = null
        drafts.clear()
    }

    /**
     * Give up the open chat together with its connection. It sends nothing more, and what
     * was on its way reports nothing: its failure would show up on the connection screen.
     */
    private fun forgetChat() {
        closePane()
        closeReview()
        chat?.offline()
        chat?.close()
        chat = null
    }

    /**
     * React to a failed or lost connection: try again after a wait if the user had this connection
     * before and still wants it, otherwise show the failure and stop.
     */
    private fun lost(reason: String) {
        drop()
        if (!wanted || !restoring) return stop(reason)
        val wait = retryDelaysMs[minOf(attempts, retryDelaysMs.lastIndex)]
        attempts += 1
        current.update { it.copy(link = Link.Failed(reason, retrying = true)) }
        connection = scope.launch {
            sleep.pause(wait)
            open()
        }
    }

    /**
     * Run a request of the user on the open connection and report its failure as a message.
     * Without an online connection it says "Not connected." instead. A connection that ends
     * while the answer is awaited reports nothing here; the coroutine that serves it reports that.
     * A request that cannot be written any more is reported like any other failure.
     */
    private fun act(block: suspend (Herd) -> Unit) {
        val herd = opened?.herd?.takeIf { current.value.link is Link.Online } ?: return say("Not connected.")
        scope.launch {
            running += 1
            current.update { it.copy(busy = true) }
            try {
                block(herd)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: RpcClosed) {
                // The connection ended; the coroutine that serves it reports that.
            } catch (failed: Exception) {
                say(failed.message ?: failed.toString())
            } finally {
                running -= 1
                current.update { it.copy(busy = running > 0) }
            }
        }
    }

    /**
     * Open the server's web interface: start the proxy its web view needs ([LocalWebProxy]) and
     * put it into [AppState.web]. Does nothing if it is open. Without an online connection the
     * state gets "Not connected.".
     *
     * @param path The page to open, see [WebAccess.path].
     */
    fun openWeb(path: String = "/") {
        if (current.value.link !is Link.Online) return say("Not connected.")
        val under = chat
        scope.launch {
            val (identity, proxy) = try {
                withContext(io) {
                    val identity = webIdentity()
                    identity to LocalWebProxy(identity) {
                        val open = opened ?: throw IOException("The app has no connection to the server now.")
                        val port = settings.connection.webPort
                        try {
                            open.web(port)
                        } catch (failed: IOException) {
                            throw IOException(
                                "Nothing answered on port $port of the server (${failed.message}). If calu web uses " +
                                    "another port there, disconnect in the app's settings and enter it on the " +
                                    "connection screen.",
                            )
                        }
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failed: Exception) {
                return@launch say("The web interface cannot be opened: ${failed.message}")
            }
            // Meanwhile a second tap may have opened it, or the user has disconnected or left the chat.
            if (web != null || !wanted || chat !== under) return@launch proxy.close()
            web = proxy
            current.update { it.copy(web = WebAccess(proxy.address, identity, path, password)) }
        }
    }

    /** Close the web interface and its proxy; does nothing if it is not open. */
    fun closeWeb() {
        web?.close()
        web = null
        current.update { it.copy(web = null) }
    }

    /** Put a one-off message on the screen. */
    private fun say(message: String) {
        current.update { it.copy(message = message) }
    }
}
