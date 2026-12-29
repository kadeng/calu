package io.github.kadeng.calu.mobile.herd

import io.github.kadeng.calu.mobile.BuildConfig
import io.github.kadeng.calu.mobile.chat.BridgeSessionLink
import io.github.kadeng.calu.mobile.rpc.RpcClient
import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.mobile.rpc.RpcError
import io.github.kadeng.calu.state.QuestionOption
import io.github.kadeng.calu.state.QuestionView
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The scripted bridge answers each request at once with what [answers] holds for its method
 * (the JSON of a `result`, or of an `error` if it starts with `{"code"`). For a method that
 * [answers] does not hold, it answers with the error -32601 "no method". It keeps the
 * requests it got.
 */
internal class ScriptedBridge(private val answers: Map<String, String>) {
    /** The requests the client sent: method and params. */
    val requests = mutableListOf<Pair<String, JsonObject>>()

    val rpc: RpcClient = RpcClient(::answer)

    private fun answer(line: String) {
        val request = Json.parseToJsonElement(line).jsonObject
        val id = request.getValue("id").jsonPrimitive.int
        val method = request.getValue("method").jsonPrimitive.content
        requests.add(method to request.getValue("params").jsonObject)
        val answer = answers[method] ?: """{"code":-32601,"message":"no method $method"}"""
        val member = if (answer.startsWith("{\"code\"")) "error" else "result"
        rpc.feed("""{"jsonrpc":"2.0","id":$id,"$member":$answer}""")
    }
}

class BridgeHerdTest {
    private fun herd(vararg answers: Pair<String, String>): Pair<BridgeHerd, ScriptedBridge> {
        val bridge = ScriptedBridge(answers.toMap())
        return BridgeHerd(bridge.rpc) to bridge
    }

    @Test
    fun greetingReturnsServerVersion() = runTest {
        val (herd, bridge) = herd(
            "ide.initialize" to """{"bridge_version":"0.9.1","capabilities":["cwd","ping","herd"]}""",
        )
        assertEquals("0.9.1", herd.initialize())
        assertEquals("android", bridge.requests.single().second.getValue("client").jsonPrimitive.content)
        assertEquals(BuildConfig.VERSION_NAME, bridge.requests.single().second.getValue("client_version").jsonPrimitive.content)
    }

    @Test
    fun oldBridgeIsRefused() = runTest {
        val (herd, _) = herd("ide.initialize" to """{"bridge_version":"0.8.0","capabilities":["cwd","ping"]}""")
        val failure = runCatching { herd.initialize() }.exceptionOrNull()
        assertTrue(failure is TooOld)
        assertTrue(failure!!.message!!.contains("0.8.0"))

        val (old, _) = herd()
        assertTrue(runCatching { old.waiting() }.exceptionOrNull() is TooOld)
    }

    @Test
    fun theGreetingTellsTheHostAndWhetherASessionCanBeStartedInANamedDirectory() = runTest {
        val (herd, _) = herd(
            "ide.initialize" to
                """{"bridge_version":"0.9.5","hostname":"buildbox","capabilities":["herd","start.directory"]}""",
        )
        herd.initialize()
        assertEquals("buildbox", herd.hostname)
        assertTrue(START_DIRECTORY in herd.capabilities)

        // A bridge of before: no host name, and it would start a session in its own directory.
        val (older, _) = herd("ide.initialize" to """{"bridge_version":"0.9.1","capabilities":["cwd","ping","herd"]}""")
        older.initialize()
        assertEquals("", older.hostname)
        assertFalse(START_DIRECTORY in older.capabilities)
    }

    @Test
    fun aNewSessionIsAskedForWithItsDirectoryAndTakenBackByItsOwnRequest() = runTest {
        val bridge = ScriptedBridge(
            mapOf("ide.start" to """{"attached":true,"session_id":"n1"}""", "ide.start.cancel" to """{"cancelled":1}"""),
        )
        val link = BridgeSessionLink(bridge.rpc)

        assertEquals("n1", link.start("~/work/api", "Add a health check").getValue("session_id").jsonPrimitive.content)
        link.start("/srv/api", null)
        link.start("/srv/api", null, AgentChoice("pydantic_ai", "Pydantic AI", "subq:subq-savant-latest"))
        link.start("/srv/api", null, AgentChoice("antigravity", "Antigravity CLI", null))
        link.cancelStart()

        assertEquals(
            listOf(
                "ide.start" to """{"kind":"new","directory":"~/work/api","prompt":"Add a health check"}""",
                // Without a first message the member is left out: the session then waits for one.
                "ide.start" to """{"kind":"new","directory":"/srv/api"}""",
                "ide.start" to
                    """{"kind":"new","directory":"/srv/api","harness":"pydantic_ai","model":"subq:subq-savant-latest"}""",
                // The agent's own default model has no name.
                "ide.start" to """{"kind":"new","directory":"/srv/api","harness":"antigravity"}""",
                "ide.start.cancel" to "{}",
            ),
            bridge.requests.map { (method, params) -> method to params.toString() },
        )
    }

    @Test
    fun theAgentsAreAskedForWithTheDirectoryAndAnOlderServerHasNone() = runTest {
        val (herd, bridge) = herd(
            "ide.agents" to """{"agents":[{"harness":"claude","name":"Claude Code","model":"opus"},
                {"harness":"antigravity","name":"Antigravity CLI","model":null}]}""",
        )
        assertEquals(
            listOf(AgentChoice("claude", "Claude Code", "opus"), AgentChoice("antigravity", "Antigravity CLI", null)),
            herd.agents("~/work/api"),
        )
        assertEquals("ide.agents" to """{"directory":"~/work/api"}""", bridge.requests.single().let { it.first to it.second.toString() })

        val (older, _) = herd()
        assertEquals(emptyList<AgentChoice>(), older.agents("~/work/api"))

        val (refusing, _) = herd("ide.agents" to """{"code":-32602,"message":"directory is an absolute path"}""")
        assertEquals(-32602, (runCatching { refusing.agents("api") }.exceptionOrNull() as RpcError).code)
    }

    @Test
    fun theWaitingStepsAreReadWithEveryField() = runTest {
        val (herd, _) = herd(
            "ide.herd.waiting" to """{"escalations":[
                {"id":7,"session_id":"s1","where":"box:/work","about":"git push","reason":"It publishes.",
                 "rendered":"**Bash** `git push`","created_at":"2026-12-03T10:00:00+00:00","unanswerable":false},
                {"id":9,"session_id":"s2","where":"box:/other","about":"Write a.py","reason":"",
                 "rendered":"","created_at":"2026-12-03T10:05:00+00:00","unanswerable":true},
                "not an object"]}""",
        )
        val waiting = herd.waiting()
        assertEquals(
            Escalation(
                id = 7,
                sessionId = "s1",
                where = "box:/work",
                about = "git push",
                reason = "It publishes.",
                rendered = "**Bash** `git push`",
                createdAt = "2026-12-03T10:00:00+00:00",
                unanswerable = false,
            ),
            waiting[0],
        )
        assertEquals(9, waiting[1].id)
        assertTrue(waiting[1].unanswerable)
        assertEquals(2, waiting.size)
    }

    @Test
    fun aQuestionIsToldFromAStepByWhatClaudeAsks() = runTest {
        fun row(id: Int, questions: String) = """{"id":$id,"session_id":"s1","where":"box:/work","about":"a","reason":"r",
            "rendered":"x","created_at":"2026-12-03T10:00:00+00:00","unanswerable":false$questions}"""
        val asked = ""","questions":[{"question":"Which?","header":"Style","multiSelect":true,
            "options":[{"label":"Tabs","description":"wide"},{"label":"Spaces","description":""}]}]"""
        val rows = listOf(row(1, asked), row(2, ""","questions":[]"""), row(3, "")).joinToString()
        val (herd, _) = herd("ide.herd.waiting" to """{"escalations":[$rows]}""")
        val (question, command, ofAnOlderServer) = herd.waiting()
        val options = listOf(QuestionOption("Tabs", "wide"), QuestionOption("Spaces", ""))
        assertEquals(listOf(QuestionView("Which?", "Style", options, multiSelect = true)), question.questions)
        assertEquals(emptyList<QuestionView>(), command.questions)
        assertEquals(emptyList<QuestionView>(), ofAnOlderServer.questions)
    }

    @Test
    fun theBridgesPasswordErrorHasItsOwnException() = runTest {
        val (herd, _) = herd(
            "ide.herd.waiting" to """{"code":-32010,"message":"The login needs the user password."}""",
            "ide.unlock" to """{"code":-32010,"message":"wrong password"}""",
        )
        val failure = runCatching { herd.waiting() }.exceptionOrNull()
        assertTrue(failure is NeedsPassword)
        assertEquals("The login needs the user password.", failure!!.message)
        assertFalse(herd.unlock("guess"))
    }

    @Test
    fun unlockSendsThePasswordAndPassesOtherErrorsOn() = runTest {
        val (herd, bridge) = herd("ide.unlock" to "{}")
        assertTrue(herd.unlock("secret"))
        assertEquals("secret", bridge.requests.single().second.getValue("password").jsonPrimitive.content)

        val (broken, _) = herd("ide.unlock" to """{"code":-32000,"message":"the database is away"}""")
        val failure = runCatching { broken.unlock("secret") }.exceptionOrNull()
        assertEquals(-32000, (failure as RpcError).code)
    }

    @Test
    fun aDecisionIsSentWithItsWireNameAndNote() = runTest {
        val (herd, bridge) = herd("ide.herd.resolve" to """{"resolved":true}""")
        assertTrue(herd.resolve(7, Decision.DENY, "not on main"))
        val (method, params) = bridge.requests.single()
        assertEquals("ide.herd.resolve", method)
        assertEquals(7, params.getValue("id").jsonPrimitive.int)
        assertEquals("deny", params.getValue("decision").jsonPrimitive.content)
        assertEquals("not on main", params.getValue("note").jsonPrimitive.content)

        val (late, _) = herd("ide.herd.resolve" to """{"resolved":false}""")
        assertFalse(late.resolve(7, Decision.ALLOW, ""))
        assertEquals(listOf("allow", "deny", "answer", "cancel"), Decision.entries.map { it.wire })
    }

    @Test
    fun aRunningSessionHasNoEnd() = runTest {
        val (herd, bridge) = herd(
            "ide.herd.sessions" to """{"sessions":[
                {"id":"s1","name":"release","agent":"Antigravity CLI","where":"box:/work","state":"running","open_escalations":2,
                 "started_at":"2026-12-03T09:00:00+00:00","ended_at":null,"stale":false,"conversation_id":"c1"},
                {"id":"s2","name":"","where":"box:/old","state":"ended","open_escalations":0,
                 "started_at":"2026-12-02T09:00:00+00:00","ended_at":"2026-12-02T10:00:00+00:00","stale":true,
                 "conversation_id":null}]}""",
        )
        val sessions = herd.sessions(all = true)
        assertEquals(true, bridge.requests.single().second.getValue("all").jsonPrimitive.content.toBoolean())
        val running = SessionInfo(
            id = "s1",
            name = "release",
            where = "box:/work",
            state = "running",
            openEscalations = 2,
            startedAt = "2026-12-03T09:00:00+00:00",
            endedAt = null,
            stale = false,
            agent = "Antigravity CLI",
        )
        assertEquals(running, sessions[0])
        assertEquals("", sessions[1].agent)
        assertEquals("2026-12-02T10:00:00+00:00", sessions[1].endedAt)
        assertTrue(sessions[1].stale)
        assertNull(sessions[0].endedAt)
    }

    @Test
    fun theHistoryIsAskedForOneSessionAndALimit() = runTest {
        val (herd, bridge) = herd(
            "ide.herd.history" to
                """{"turns":[{"index":4,"markdown":"# Turn","started_at":"2026-12-03T09:30:00+00:00"}],""" +
                """"total":12}""",
        )
        val history = herd.history("s1", 50)
        assertEquals(History(listOf(Turn(4, "# Turn", "2026-12-03T09:30:00+00:00")), 12), history)
        val params = bridge.requests.single().second
        assertEquals("s1", params.getValue("session_id").jsonPrimitive.content)
        assertEquals(50, params.getValue("limit").jsonPrimitive.int)
    }

    @Test
    fun aReportOfTheWatchArrivesOnChanges() = runTest {
        val (herd, bridge) = herd("ide.herd.watch" to "{}")
        herd.watch()
        val report = async(start = CoroutineStart.UNDISPATCHED) { herd.changes.first() }
        bridge.rpc.feed("""{"jsonrpc":"2.0","method":"ide.link","params":{}}""")
        bridge.rpc.feed(
            """{"jsonrpc":"2.0","method":"ide.herd.changed","params":{"new":[9],"waiting":[
                {"id":9,"session_id":"s2","where":"box:/other","about":"Write a.py","reason":"r",
                 "rendered":"","created_at":"2026-12-03T10:05:00+00:00","unanswerable":false}]}}""".replace("\n", " "),
        )
        assertEquals(listOf(9), report.await().new)
        assertEquals("Write a.py", report.await().waiting.single().about)
    }

    @Test
    fun closeEndsTheTransportAndTheRequests() = runTest {
        var transportClosed = false
        val bridge = ScriptedBridge(emptyMap())
        val herd = BridgeHerd(bridge.rpc) { transportClosed = true }
        herd.close()
        assertTrue(transportClosed)
        assertEquals("the app closed the connection", herd.awaitEnd())
        assertTrue(runCatching { herd.ping() }.exceptionOrNull() is RpcClosed)
    }
}
