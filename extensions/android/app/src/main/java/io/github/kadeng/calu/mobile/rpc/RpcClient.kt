package io.github.kadeng.calu.mobile.rpc

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

/** The bridge answered a request with an error: its JSON-RPC [code] and message. */
class RpcError(val code: Int, message: String) : Exception(message)

/** The connection ended before a request was answered, or a request was made after its end. */
class RpcClosed(reason: String) : Exception(reason)

/** How many notifications of the bridge may wait for a slow collector. */
const val EVENT_BUFFER = 4096

/** A notification of the bridge: a message with a [method] and no id. */
data class RpcEvent(val method: String, val params: JsonObject)

/**
 * JSON-RPC 2.0 over lines, one JSON object per line, as `calu ide` speaks it.
 *
 * The client has no thread and no socket of its own. The caller connects it to a transport:
 * [writeLine] sends one line to the bridge, [feed] takes each line the bridge wrote, and
 * [close] is called when the transport ends.
 *
 * @param writeLine Sends one line, without its newline. It may throw; the request that tried
 *   to send then fails with that exception.
 */
class RpcClient(private val writeLine: suspend (String) -> Unit) {
    private val nextId = AtomicInteger(1)
    private val pending = ConcurrentHashMap<Int, CompletableDeferred<JsonElement>>()
    private val notifications = MutableSharedFlow<RpcEvent>(extraBufferCapacity = EVENT_BUFFER)

    @Volatile
    private var closedBecause: String? = null
    private val ended = CompletableDeferred<String>()

    /**
     * The bridge's notifications, in the order they arrived. A notification that arrives
     * while nothing collects is lost, so a caller starts collecting before it sends the
     * request that causes notifications. None is lost to a collector that is slow: when
     * [EVENT_BUFFER] of them wait unread, [feed] closes the connection instead.
     */
    val events: SharedFlow<RpcEvent> = notifications

    /**
     * Send a request and wait for its answer.
     *
     * @param method The request's method, e.g. "ide.herd.waiting".
     * @param params Its params.
     * @return The `result` of the answer.
     * @throws RpcError if the bridge answers with an error.
     * @throws RpcClosed if the connection is closed, or closes before the answer arrives.
     * @throws Exception whatever [writeLine] throws when it sends the request.
     */
    suspend fun request(method: String, params: JsonObject = JsonObject(emptyMap())): JsonElement {
        closedBecause?.let { throw RpcClosed(it) }
        val id = nextId.getAndIncrement()
        val answer = CompletableDeferred<JsonElement>()
        pending[id] = answer
        val line = buildJsonObject {
            put("jsonrpc", "2.0")
            put("id", id)
            put("method", method)
            put("params", params)
        }
        try {
            writeLine(Json.encodeToString(JsonObject.serializer(), line))
            // A close between the check above and the registration would leave this waiting.
            closedBecause?.let { answer.completeExceptionally(RpcClosed(it)) }
            return answer.await()
        } finally {
            pending.remove(id)
        }
    }

    /**
     * Take one line the bridge wrote: an answer completes its request, a notification goes to
     * [events]. A line that is no JSON-RPC message is ignored. An answer whose error is no
     * object fails its request as an unknown error (code -32603). A notification that finds
     * [EVENT_BUFFER] others unread closes the connection ([close]), because a chat that
     * skipped an event of its session would show a wrong transcript; the caller connects
     * again and reads the session's state anew. After a close, by this or by [close], every
     * line is ignored.
     *
     * @param line The line, without its newline.
     */
    fun feed(line: String) {
        // After the close nothing is taken any more. A notification that got through behind
        // one that was refused would hide the hole from a collector that counts on the order.
        if (closedBecause != null || line.isBlank()) return
        val message = try {
            Json.parseToJsonElement(line) as? JsonObject
        } catch (_: Exception) {
            null
        } ?: return
        val id = (message["id"] as? JsonPrimitive)?.intOrNull
        val method = (message["method"] as? JsonPrimitive)?.takeIf { it.isString }?.content
        if (method != null) {
            val params = message["params"] as? JsonObject ?: JsonObject(emptyMap())
            if (!notifications.tryEmit(RpcEvent(method, params))) close("The app fell behind the server's events.")
            return
        }
        val waiting = id?.let { pending[it] } ?: return
        val error = message["error"]
        if (error != null && error !is JsonNull) {
            val fields = error as? JsonObject ?: JsonObject(emptyMap())
            val code = (fields["code"] as? JsonPrimitive)?.intOrNull ?: -32603
            val text = (fields["message"] as? JsonPrimitive)?.content ?: "unknown error"
            waiting.completeExceptionally(RpcError(code, text))
        } else {
            waiting.complete(message["result"] ?: JsonNull)
        }
    }

    /**
     * Mark the connection as ended and fail every waiting request with [RpcClosed].
     * Later calls change nothing.
     *
     * @param reason Why it ended, for the exceptions.
     */
    fun close(reason: String) {
        if (closedBecause != null) return
        closedBecause = reason
        for (waiting in pending.values) waiting.completeExceptionally(RpcClosed(reason))
        ended.complete(reason)
    }

    /**
     * Wait until the connection ended.
     *
     * @return The reason [close] was given first.
     */
    suspend fun awaitClosed(): String = ended.await()
}

/** The JSON-RPC code of an error, or null for any other exception. */
fun Throwable.rpcCode(): Int? = (this as? RpcError)?.code

/** Read a number member of a JSON object; 0 if it is missing or no number. */
internal fun JsonObject.intOf(key: String): Int =
    (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.let { runCatching { it.int }.getOrNull() } ?: 0

/** Read a string member of a JSON object; "" if it is missing, null or no string. */
internal fun JsonObject.textOf(key: String): String =
    (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.jsonPrimitive?.content ?: ""
