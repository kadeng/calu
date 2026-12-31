package io.github.kadeng.calu.mobile.chat

import io.github.kadeng.calu.json.objOrEmpty
import io.github.kadeng.calu.json.str
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.rpc.RpcClient
import io.github.kadeng.calu.state.ViewEvent
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.mapNotNull
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

/**
 * What the chat asks of a connection: one session attached at a time, its events, and the
 * requests of the session protocol. [BridgeSessionLink] is `calu ide`; tests script one.
 */
interface SessionLink {
    /**
     * Attach the connection to a session; a session attached before is detached. A session
     * that no longer runs is continued by the calu server as a new session, if a server runs.
     *
     * @param sessionId The session's id.
     * @param afterSeq 0 for every event the session still holds; otherwise only the events
     *   after that sequence number.
     * @param automatic True if the app attaches by itself, after a connection was restored.
     *   The bridge then does not continue an ended session while another session works in
     *   its directory, because that could stop the other one. This holds unless the setting
     *   `serve.one_session_per_directory` is off there; it is on by default.
     * @return The bridge's answer: `session_id` (the attached session, which differs from
     *   [sessionId] after a continuation), `snapshot`, `events` and `complete` (false if
     *   events after [afterSeq] are missing).
     * @throws io.github.kadeng.calu.mobile.rpc.RpcError if the bridge refuses, e.g. because no
     *   server runs that could continue an ended session.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcClosed if the connection ended.
     */
    suspend fun attach(sessionId: String, afterSeq: Int, automatic: Boolean): JsonObject

    /**
     * Ask the calu server for a new session and attach the connection to it. The request
     * waits until a server started the session. With the server's default setting, a
     * session that runs in the same directory is ended by the new one.
     *
     * @param directory Where the session works: an absolute path on the server, or one that
     *   begins with `~/`, the home of the SSH user there.
     * @param prompt The first message to the agent; null starts a session that waits for one.
     * @param agent The coding agent and model it runs on; null for the server's default.
     * @return As [attach]: `session_id` is the new session.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcError if no server runs, or the server
     *   refuses, e.g. because the directory does not exist or it does not serve it.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcClosed if the connection ended.
     */
    suspend fun start(directory: String, prompt: String?, agent: AgentChoice? = null): JsonObject

    /**
     * Take back a request of this connection that still waits for the calu server to start a
     * session: a [start], or an [attach] of an ended session. The request then fails. If no
     * server has taken it up yet, no session starts. A server that has taken it up stops the
     * session it was starting. If the server has already recorded the start, or the request could
     * not be marked as failed, the session runs on with nobody attached. Without such a request
     * it does nothing.
     */
    suspend fun cancelStart()

    /** Detach from the attached session. Its events stop. */
    suspend fun detach()

    /**
     * Send one request of the session protocol to the attached session.
     *
     * @param method The request, e.g. "chat.send".
     * @return The session's result.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcError if the session or the bridge refuses.
     * @throws io.github.kadeng.calu.mobile.rpc.RpcClosed if the connection ended.
     */
    suspend fun call(method: String, params: JsonObject = JsonObject(emptyMap())): JsonElement

    /**
     * What the bridge reports about the attached session, as events for the view model's
     * reducer: each event of the session under its own method, and the state of the bridge's
     * connection to the session as `ui.link`. An event that arrives while nothing collects
     * is lost, so a caller collects before it attaches.
     */
    val events: Flow<ViewEvent>
}

/**
 * [SessionLink] over the bridge protocol of `calu ide`: `ide.attach`, `ide.start`,
 * `ide.detach`, `session.call`, and the notifications `session.event` and `ide.link`.
 *
 * @param rpc The JSON-RPC client of a running `calu ide`.
 */
class BridgeSessionLink(private val rpc: RpcClient) : SessionLink {
    override suspend fun attach(sessionId: String, afterSeq: Int, automatic: Boolean): JsonObject {
        val params = buildJsonObject {
            put("session", sessionId)
            if (afterSeq > 0) put("after_seq", afterSeq)
            if (automatic) put("automatic", true)
        }
        return rpc.request("ide.attach", params) as? JsonObject ?: JsonObject(emptyMap())
    }

    override suspend fun start(directory: String, prompt: String?, agent: AgentChoice?): JsonObject {
        val params = buildJsonObject {
            put("kind", "new")
            put("directory", directory)
            prompt?.let { put("prompt", it) }
            agent?.let { put("harness", it.harness) }
            agent?.model?.let { put("model", it) }
        }
        return rpc.request("ide.start", params) as? JsonObject ?: JsonObject(emptyMap())
    }

    override suspend fun cancelStart() {
        rpc.request("ide.start.cancel")
    }

    override suspend fun detach() {
        rpc.request("ide.detach")
    }

    override suspend fun call(method: String, params: JsonObject): JsonElement = rpc.request(
        "session.call",
        buildJsonObject {
            put("method", method)
            put("params", params)
        },
    )

    override val events: Flow<ViewEvent> = rpc.events.mapNotNull { event ->
        when (event.method) {
            "session.event" -> event.params.str("method")?.let { ViewEvent(it, event.params.objOrEmpty("params")) }
            "ide.link" -> ViewEvent("ui.link", event.params)
            else -> null
        }
    }
}
