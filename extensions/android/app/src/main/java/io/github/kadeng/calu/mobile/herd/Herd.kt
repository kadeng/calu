package io.github.kadeng.calu.mobile.herd

import io.github.kadeng.calu.state.QuestionView
import kotlinx.coroutines.flow.Flow

/** One step that waits for a person's decision, as `ide.herd.waiting` lists it. */
data class Escalation(
    val id: Int,
    val sessionId: String,
    /** "host:directory" of the session. */
    val where: String,
    /** What the step is: the command, the edited path, or the tool's name. */
    val about: String,
    /** Why calu asks. */
    val reason: String,
    /** The step as the decision card shows it; "" in a change notification. */
    val rendered: String,
    /** ISO 8601. */
    val createdAt: String,
    /** True if the session is gone, so that an answer reaches nobody. */
    val unanswerable: Boolean,
    /**
     * What Claude asks, if the step is a question of Claude: it takes [Decision.ANSWER], and
     * [rendered] is not meant for a person. Empty for every other step, in a change
     * notification, and from a server that does not say it.
     */
    val questions: List<QuestionView> = emptyList(),
)

/** One session, as `ide.herd.sessions` lists it. */
data class SessionInfo(
    val id: String,
    /** The name a person gave it; "" for none. */
    val name: String,
    /** "host:directory". */
    val where: String,
    val state: String,
    val openEscalations: Int,
    /** ISO 8601. */
    val startedAt: String,
    /** ISO 8601, or null while it runs. */
    val endedAt: String?,
    /** True if its process seems gone. */
    val stale: Boolean,
    /** The coding agent it runs on, e.g. "Claude Code"; "" from a server that does not say it. */
    val agent: String = "",
)

/**
 * A coding agent with one of its models, on which a new session can run (`ide.agents`).
 *
 * @property harness The agent's name in calu's settings, e.g. "pydantic_ai".
 * @property name Its name for people, e.g. "Claude Code".
 * @property model The model as the agent names it; null for the agent's own default.
 */
data class AgentChoice(val harness: String, val name: String, val model: String?) {
    /** Names this choice among the others of a server. */
    val key: String get() = if (model == null) harness else "$harness $model"
}

/** One recorded turn of a conversation, as Markdown. */
data class Turn(val index: Int, val markdown: String, val startedAt: String)

/** The turns `ide.herd.history` returned, and how many the conversation has. */
data class History(val turns: List<Turn>, val total: Int)

/** What the watch reported: the open escalations, and the ids that are new since its last report. */
data class Changed(val waiting: List<Escalation>, val new: List<Int>)

/**
 * What a person does with an escalation; [wire] is what the bridge is sent. [ANSWER] answers
 * Claude's questions, with the answer as the note. [CANCEL] is no decision about the step: it
 * clears an escalation whose session is gone.
 */
enum class Decision(val wire: String) {
    ALLOW("allow"),
    DENY("deny"),
    ANSWER("answer"),
    CANCEL("cancel"),
}

/** The server needs the calu user password before it can read its database. */
class NeedsPassword(message: String) : Exception(message)

/** The calu on the server is too old to answer the app's requests. */
class TooOld(message: String) : Exception(message)

/**
 * What the app asks of a calu server: the steps that wait, their decision, the sessions and
 * their history. [BridgeHerd] talks to `calu ide` over a connection; tests use a scripted one.
 *
 * Every suspending method except [awaitEnd] throws [io.github.kadeng.calu.mobile.rpc.RpcError]
 * if the server refuses, [io.github.kadeng.calu.mobile.rpc.RpcClosed] if the connection ended,
 * and the transport's own exception if the request cannot be sent. [waiting], [resolve],
 * [sessions] and [history] throw [NeedsPassword] if the server needs the calu user password
 * first. These four and [watch] throw [TooOld] if the server does not know the request.
 */
interface Herd {
    /**
     * Give the server the calu user password.
     *
     * @return True if the server could open its database login with it.
     */
    suspend fun unlock(password: String): Boolean

    /**
     * List the steps that wait for a decision, oldest first. The server first closes the
     * waiting steps of sessions that are gone.
     *
     * @throws NeedsPassword if the server needs the calu user password first.
     */
    suspend fun waiting(): List<Escalation>

    /**
     * Decide a step.
     *
     * @param note Text for Claude and for the record; may be "". For [Decision.ANSWER] the answer.
     * @return False if the step was decided already.
     */
    suspend fun resolve(id: Int, decision: Decision, note: String): Boolean

    /**
     * List the sessions of every host. The server first closes the waiting steps of sessions
     * that are gone.
     *
     * @param all True adds the sessions that ended last.
     */
    suspend fun sessions(all: Boolean): List<SessionInfo>

    /**
     * List what a new session in a directory can run on, the default first. The settings of the
     * directory's project decide.
     *
     * @param directory An absolute path on the server, or one that begins with `~/`.
     * @return The choices; empty from a server that does not know the request.
     * @throws NeedsPassword if the server needs the calu user password first.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcError for a directory that is written in another way.
     */
    suspend fun agents(directory: String): List<AgentChoice>

    /** Read the newest [limit] recorded turns of a session's conversation, oldest first. */
    suspend fun history(sessionId: String, limit: Int): History

    /** Ask the server to report changes of the waiting steps; they arrive on [changes]. */
    suspend fun watch()

    /** The watch's reports, from [watch] on. */
    val changes: Flow<Changed>

    /**
     * Ask the server for a sign of life; it throws if the connection is gone. The answer comes behind
     * everything the server sent before it, which can take minutes; see [received].
     */
    suspend fun ping()

    /**
     * How many bytes have arrived on this connection so far. It also grows while one long answer
     * arrives, so it tells a slow connection from a dead one.
     */
    val received: Long

    /**
     * Wait until the connection ended, by [close] or by itself.
     *
     * @return Why it ended, in words for the user.
     */
    suspend fun awaitEnd(): String

    /** End the connection. Requests that wait fail. */
    fun close()
}
