package io.github.kadeng.calu.mobile.rpc

import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

@OptIn(ExperimentalCoroutinesApi::class)
class RpcClientTest {
    private val sent = mutableListOf<String>()
    private val rpc = RpcClient { sent.add(it) }

    /** The id of the request the client sent last. */
    private fun lastId(): Int = Json.parseToJsonElement(sent.last()).jsonObject.getValue("id").jsonPrimitive.int

    @Test
    fun aRequestIsOneLineAndGetsTheAnswerWithItsId() = runTest {
        val answer = async { rpc.request("ide.herd.history", buildJsonObject { put("limit", 5) }) }
        runCurrent()

        val line = Json.parseToJsonElement(sent.single()).jsonObject
        assertEquals("2.0", line.getValue("jsonrpc").jsonPrimitive.content)
        assertEquals("ide.herd.history", line.getValue("method").jsonPrimitive.content)
        assertEquals(5, line.getValue("params").jsonObject.getValue("limit").jsonPrimitive.int)

        rpc.feed("""{"jsonrpc":"2.0","id":999,"result":"for another request"}""")
        rpc.feed("""{"jsonrpc":"2.0","id":${lastId()},"result":{"total":7}}""")
        assertEquals(7, answer.await().jsonObject.getValue("total").jsonPrimitive.int)
    }

    @Test
    fun anErrorAnswerFailsTheRequestWithItsCode() = runTest {
        val answer = async { runCatching { rpc.request("ide.herd.waiting") } }
        runCurrent()
        rpc.feed("""{"jsonrpc":"2.0","id":${lastId()},"error":{"code":-32010,"message":"password needed"}}""")

        val failure = answer.await().exceptionOrNull()
        assertEquals(-32010, failure?.rpcCode())
        assertEquals("password needed", failure?.message)
    }

    @Test
    fun aNotificationGoesToTheEvents() = runTest {
        val event = async(start = CoroutineStart.UNDISPATCHED) { rpc.events.first() }
        rpc.feed("""{"jsonrpc":"2.0","method":"ide.herd.changed","params":{"new":[4]}}""")

        assertEquals("ide.herd.changed", event.await().method)
        val newIds = event.await().params.getValue("new").jsonArray
        assertEquals(listOf(JsonPrimitive(4)), newIds.toList())
    }

    @Test
    fun nonAnswerLinesAreIgnored() = runTest {
        val answer = async { rpc.request("ide.ping") }
        runCurrent()
        rpc.feed("")
        rpc.feed("Welcome to buildbox!")
        rpc.feed("[1, 2]")
        rpc.feed("""{"jsonrpc":"2.0","id":"${lastId()}","result":1}""")
        assertTrue(answer.isActive)

        rpc.feed("""{"jsonrpc":"2.0","id":${lastId()},"result":{}}""")
        answer.await()
    }

    @Test
    fun closeFailsPendingAndLaterRequests() = runTest {
        val waiting = async { runCatching { rpc.request("ide.herd.waiting") } }
        val end = async { rpc.awaitClosed() }
        runCurrent()

        rpc.close("the server went away")
        rpc.close("a second reason")

        assertEquals("the server went away", (waiting.await().exceptionOrNull() as RpcClosed).message)
        assertEquals("the server went away", end.await())
        val later = runCatching { rpc.request("ide.ping") }.exceptionOrNull()
        assertEquals("the server went away", (later as RpcClosed).message)
    }

    @Test
    fun aCollectorThatFallsBehindEndsTheConnectionAndGetsNothingAfterTheHole() = runTest {
        fun event(seq: Int) = """{"jsonrpc":"2.0","method":"session.event","params":{"seq":$seq}}"""
        val seen = mutableListOf<Int>()
        val slow = launch {
            rpc.events.collect { event ->
                seen.add((event.params.getValue("seq") as JsonPrimitive).int)
                delay(1_000)
            }
        }
        runCurrent()

        // The collector has taken none yet: EVENT_BUFFER events wait, and one more finds no room.
        for (seq in 1..EVENT_BUFFER + 1) rpc.feed(event(seq))
        assertEquals("The app fell behind the server's events.", rpc.awaitClosed())
        // The collector takes two events, so there is room again. What arrives after the
        // refused event is still not handed on: the collector must not see an event behind
        // one it never got.
        advanceTimeBy(1_500)
        rpc.feed(event(EVENT_BUFFER + 2))
        advanceUntilIdle()
        slow.cancel()

        assertEquals((1..EVENT_BUFFER).toList(), seen)
        val later = runCatching { rpc.request("ide.ping") }.exceptionOrNull()
        assertEquals("The app fell behind the server's events.", (later as RpcClosed).message)
    }

    @Test
    fun withoutACollectorNotificationsAreDroppedAndTheConnectionStays() = runTest {
        for (seq in 1..EVENT_BUFFER + 10) rpc.feed("""{"jsonrpc":"2.0","method":"ide.log","params":{}}""")
        val answer = async { rpc.request("ide.ping") }
        runCurrent()
        rpc.feed("""{"jsonrpc":"2.0","id":${lastId()},"result":{}}""")
        answer.await()
    }

    @Test
    fun aLineThatCannotBeSentFailsItsRequest() = runTest {
        val broken = RpcClient { throw IOException("broken pipe") }
        val failure = runCatching { broken.request("ide.ping") }.exceptionOrNull()
        assertEquals("broken pipe", (failure as IOException).message)
    }

    @Test
    fun anErrorThatIsNoObjectFailsItsRequestAsUnknown() = runTest {
        for (error in listOf("\"refused\"", "[1, 2]", "false")) {
            val answer = async { runCatching { rpc.request("ide.ping") } }
            runCurrent()
            rpc.feed("""{"jsonrpc":"2.0","id":${lastId()},"error":$error}""")

            val failure = answer.await().exceptionOrNull()
            assertEquals(-32603, failure?.rpcCode())
            assertEquals("unknown error", failure?.message)
        }
    }
}
