package io.github.kadeng.calu.mobile.herd

import io.github.kadeng.calu.mobile.BuildConfig
import io.github.kadeng.calu.mobile.rpc.RpcClient
import io.github.kadeng.calu.mobile.rpc.RpcError
import io.github.kadeng.calu.mobile.rpc.intOf
import io.github.kadeng.calu.mobile.rpc.textOf
import io.github.kadeng.calu.state.parseQuestions
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.filter
import kotlinx.coroutines.flow.map
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put

/** The bridge's error code for "a credential needs a password" (`calu.ide.access`). */
const val NEEDS_PASSWORD = -32010

/** JSON-RPC's code for a method the bridge does not have. */
const val METHOD_NOT_FOUND = -32601

/** The bridge's capability "`ide.start` takes the directory of the new session". */
const val START_DIRECTORY = "start.directory"

/**
 * [Herd] over the bridge protocol of `calu ide` (`ide.herd.*`, `calu.ide.herdview`).
 *
 * @param rpc The JSON-RPC client of a running `calu ide`.
 * @param arrived Says how many bytes the transport below [rpc] has received ([received]).
 * @param onClose Ends that transport; called by [close].
 */
class BridgeHerd(
    private val rpc: RpcClient,
    private val arrived: () -> Long = { 0 },
    private val onClose: () -> Unit = {},
) : Herd {

    /** What the bridge said it can do beyond the first version of its protocol; empty before [initialize]. */
    var capabilities: List<String> = emptyList()
        private set

    /**
     * The name under which the bridge's host stands in the session lists; "" before
     * [initialize] and for a bridge that does not say it.
     */
    var hostname: String = ""
        private set

    /**
     * Greet the bridge and check that it answers the herd requests.
     *
     * @return The server's calu version.
     * @throws TooOld if the bridge does not announce the capability "herd".
     * @throws Exception whatever the transport throws when the greeting cannot be sent.
     */
    suspend fun initialize(): String {
        val hello = rpc.request(
            "ide.initialize",
            buildJsonObject {
                put("client", "android")
                put("client_version", BuildConfig.VERSION_NAME)
            },
        ).jsonObject
        capabilities = (hello["capabilities"] as? JsonArray).orEmpty()
            .mapNotNull { (it as? JsonPrimitive)?.content }
        hostname = hello.textOf("hostname")
        val version = hello.textOf("bridge_version")
        if ("herd" !in capabilities) {
            throw TooOld("The calu on the server ($version) is too old for this app. Update calu there.")
        }
        return version
    }

    override suspend fun unlock(password: String): Boolean = try {
        rpc.request("ide.unlock", buildJsonObject { put("password", password) })
        true
    } catch (refused: RpcError) {
        if (refused.code != NEEDS_PASSWORD) throw refused
        false
    }

    override suspend fun waiting(): List<Escalation> =
        ask("ide.herd.waiting").array("escalations").map(::escalation)

    override suspend fun resolve(id: Int, decision: Decision, note: String): Boolean {
        val answer = ask(
            "ide.herd.resolve",
            buildJsonObject {
                put("id", id)
                put("decision", decision.wire)
                put("note", note)
            },
        )
        return (answer["resolved"] as? JsonPrimitive)?.booleanOrNull ?: false
    }

    override suspend fun sessions(all: Boolean): List<SessionInfo> =
        ask("ide.herd.sessions", buildJsonObject { put("all", all) }).array("sessions").map { row ->
            SessionInfo(
                id = row.textOf("id"),
                name = row.textOf("name"),
                where = row.textOf("where"),
                state = row.textOf("state"),
                openEscalations = row.intOf("open_escalations"),
                startedAt = row.textOf("started_at"),
                endedAt = row.textOf("ended_at").ifEmpty { null },
                stale = (row["stale"] as? JsonPrimitive)?.booleanOrNull ?: false,
                agent = row.textOf("agent"),
            )
        }

    override suspend fun agents(directory: String): List<AgentChoice> = try {
        ask("ide.agents", buildJsonObject { put("directory", directory) }).array("agents").map { row ->
            AgentChoice(row.textOf("harness"), row.textOf("name"), row.textOf("model").ifEmpty { null })
        }
    } catch (_: TooOld) {
        emptyList()
    }

    override suspend fun history(sessionId: String, limit: Int): History {
        val answer = ask(
            "ide.herd.history",
            buildJsonObject {
                put("session_id", sessionId)
                put("limit", limit)
            },
        )
        val turns = answer.array("turns").map { row ->
            Turn(row.intOf("index"), row.textOf("markdown"), row.textOf("started_at"))
        }
        return History(turns, answer.intOf("total"))
    }

    override suspend fun watch() {
        ask("ide.herd.watch")
    }

    override val changes: Flow<Changed> = rpc.events
        .filter { it.method == "ide.herd.changed" }
        .map { event ->
            Changed(
                waiting = event.params.array("waiting").map(::escalation),
                new = (event.params["new"] as? JsonArray).orEmpty()
                    .mapNotNull { (it as? JsonPrimitive)?.intOrNull },
            )
        }

    override suspend fun ping() {
        rpc.request("ide.ping")
    }

    override val received: Long get() = arrived()

    override suspend fun awaitEnd(): String = rpc.awaitClosed()

    override fun close() {
        rpc.close("the app closed the connection")
        onClose()
    }

    /**
     * Send a herd request and name the two failures the app treats on their own.
     *
     * @throws NeedsPassword for the bridge's error [NEEDS_PASSWORD].
     * @throws TooOld for [METHOD_NOT_FOUND].
     * @throws Exception whatever [RpcClient.request] throws otherwise, such as a failed write to the
     *   bridge; it reaches the caller unchanged.
     */
    private suspend fun ask(method: String, params: JsonObject = JsonObject(emptyMap())): JsonObject = try {
        rpc.request(method, params) as? JsonObject ?: JsonObject(emptyMap())
    } catch (refused: RpcError) {
        when (refused.code) {
            NEEDS_PASSWORD -> throw NeedsPassword(refused.message ?: "the calu user password is needed")
            METHOD_NOT_FOUND -> throw TooOld("The calu on the server is too old for this app. Update calu there.")
            else -> throw refused
        }
    }

    private fun escalation(row: JsonObject) = Escalation(
        id = row.intOf("id"),
        sessionId = row.textOf("session_id"),
        where = row.textOf("where"),
        about = row.textOf("about"),
        reason = row.textOf("reason"),
        rendered = row.textOf("rendered"),
        createdAt = row.textOf("created_at"),
        unanswerable = (row["unanswerable"] as? JsonPrimitive)?.let { runCatching { it.boolean }.getOrNull() } ?: false,
        questions = parseQuestions(row["questions"]),
    )
}

/** The objects of an array member; an entry that is no object is left out. */
private fun JsonObject.array(key: String): List<JsonObject> =
    (this[key] as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }

private fun JsonArray?.orEmpty(): List<JsonElement> = this ?: emptyList()
