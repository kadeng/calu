package io.github.kadeng.calu.mobile.testing

import io.github.kadeng.calu.mobile.app.Connected
import io.github.kadeng.calu.mobile.app.Connector
import io.github.kadeng.calu.mobile.app.Notifier
import io.github.kadeng.calu.mobile.herd.Changed
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.Escalation
import io.github.kadeng.calu.mobile.herd.Herd
import io.github.kadeng.calu.mobile.herd.History
import io.github.kadeng.calu.mobile.herd.NeedsPassword
import io.github.kadeng.calu.mobile.herd.SessionInfo
import io.github.kadeng.calu.mobile.herd.Turn
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.mobile.ssh.KeyVault
import io.github.kadeng.calu.mobile.ssh.SshIdentity
import io.github.kadeng.calu.mobile.ssh.SshTarget
import io.github.kadeng.calu.mobile.ssh.UnknownHostKey
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableSharedFlow
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec

/** An escalation for tests; every field has a plain default. */
fun escalation(
    id: Int,
    about: String = "rm -rf build",
    reason: String = "The command deletes files.",
    where: String = "buildbox:/home/kai/project",
    rendered: String = "```\n$about\n```",
    unanswerable: Boolean = false,
    createdAt: String = "2026-12-03T10:00:00+00:00",
) = Escalation(id, "session-$id", where, about, reason, rendered, createdAt, unanswerable)

/** A running session for tests. */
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

    /** How many times the app asked for a sign of life. */
    var pings = 0

    /** False makes [ping] never answer. */
    var answersPings = true

    /** True once [close] was called. */
    var closed = false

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

    private fun report(new: List<Int>) {
        if (watching) reports.tryEmit(Changed(open.map { it.copy(rendered = "") }, new))
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    private fun check() {
        if (end.isCompleted) throw RpcClosed(end.getCompleted())
        if (!unlocked) throw NeedsPassword("the calu user password is needed")
    }

    override suspend fun unlock(password: String): Boolean {
        if (password == this.password) unlocked = true
        return unlocked
    }

    override suspend fun waiting(): List<Escalation> {
        check()
        return open.toList()
    }

    override suspend fun resolve(id: Int, decision: Decision, note: String): Boolean {
        check()
        resolved.add(Triple(id, decision, note))
        val found = open.removeAll { it.id == id }
        if (found) report(emptyList())
        return found
    }

    override suspend fun sessions(all: Boolean): List<SessionInfo> {
        check()
        return allSessions.filter { all || it.endedAt == null }
    }

    override suspend fun history(sessionId: String, limit: Int): History {
        check()
        val recorded = turns[sessionId].orEmpty()
        return History(recorded.takeLast(limit), recorded.size)
    }

    override suspend fun watch() {
        check()
        watching = true
        report(open.map { it.id })
    }

    override val changes: Flow<Changed> = reports

    override suspend fun ping() {
        pings += 1
        if (!answersPings) awaitCancellation()
        check()
    }

    override suspend fun awaitEnd(): String = end.await()

    override fun close() {
        closed = true
        end.complete("the app closed the connection")
    }
}

/**
 * The scripted way to the server gives the next herd of [herds] on each [open]. It makes the
 * host key check that a real connection makes first.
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

    override suspend fun open(target: SshTarget, trustedHostKey: String?): Connected {
        opened.add(target)
        failure?.let {
            failure = null
            throw it
        }
        if (trustedHostKey != hostKey) throw UnknownHostKey(hostKey)
        return Connected(herds.removeFirst(), "1.2.3")
    }
}

/** A [Notifier] that keeps what it was asked to show. */
class RecordingNotifier : Notifier {
    /** The ids of the steps that have a notification now. */
    val shown = mutableListOf<Int>()

    /** Every id a notification was ever posted for, in order. */
    val posted = mutableListOf<Int>()

    override fun escalation(escalation: Escalation) {
        shown.add(escalation.id)
        posted.add(escalation.id)
    }

    override fun keepOnly(ids: Set<Int>) {
        shown.retainAll(ids)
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
