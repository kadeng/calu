package io.github.kadeng.calu.mobile.web

import io.github.kadeng.calu.mobile.testing.FakeWeb
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.ConnectException
import java.net.Socket
import java.net.SocketTimeoutException
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** The proxy between the app's web view and `calu web`, with a TLS client of the JVM in place of the web view. */
class LocalWebProxyTest {
    @Test
    fun aRequestGoesThroughWithItsBodyAndTheAnswerComesBack() {
        val (own, store) = testKeys()
        FakeWeb("<p>hello</p>").use { web ->
            LocalWebProxy(own, web::dial).use { proxy ->
                val host = proxy.address.removePrefix("https://")
                val answer = ask(proxy.address, store, "GET /a HTTP/1.1\r\nHost: $host\r\nConnection: keep-alive\r\n\r\n")
                assertTrue(answer, answer.startsWith("HTTP/1.1 200 OK\r\n") && answer.endsWith("<p>hello</p>"))
                assertEquals("close", web.await("GET /a ").headers["connection"])

                val post = "POST /b HTTP/1.1\r\nHost: $host\r\nOrigin: ${proxy.address}\r\nContent-Length: 5\r\n\r\nx=1&y"
                assertTrue(ask(proxy.address, store, post).endsWith("ok"))
                val got = web.await("POST /b ")
                assertEquals("x=1&y", got.body)
                assertEquals("http://$host", got.headers["origin"])
                assertEquals(host, got.headers["host"])
            }
        }
    }

    @Test
    fun nobodyButTheAppsOwnWebViewGetsThrough() {
        val (own, _) = testKeys()
        val (_, other) = testKeys()
        FakeWeb().use { web ->
            LocalWebProxy(own, web::dial).use { proxy ->
                val request = "GET / HTTP/1.1\r\nHost: x\r\n\r\n"
                assertThrows(IOException::class.java) { ask(proxy.address, shown = null, request) }
                // The other certificate has the same subject, so only its key tells the two apart.
                assertThrows(IOException::class.java) { ask(proxy.address, shown = other, request) }
                val plain = Socket("127.0.0.1", proxy.address.substringAfterLast(':').toInt()).use {
                    it.soTimeout = 10_000
                    it.getOutputStream().write(request.toByteArray())
                    try {
                        it.getInputStream().readBytes().decodeToString()
                    } catch (_: IOException) {
                        ""
                    }
                }
                assertFalse(plain, "HTTP" in plain)
                assertNull("nothing reached the server", web.requests.poll())
            }
        }
    }

    @Test
    fun aServerThatCannotBeReachedOrSaysNothingIsExplainedOnAPage() {
        val (own, store) = testKeys()
        val request = "GET / HTTP/1.1\r\nHost: x\r\n\r\n"
        LocalWebProxy(own) { throw IOException("no <way> there") }.use { proxy ->
            val page = ask(proxy.address, store, request)
            assertTrue(page, page.startsWith("HTTP/1.1 502 ") && "no &lt;way&gt; there" in page)
        }
        // Nothing, and the alert of a TLS server that got plain HTTP.
        for (answer in listOf(byteArrayOf(), byteArrayOf(0x15, 3, 1, 0, 2, 2, 70))) {
            LocalWebProxy(own) { answering(answer) }.use { proxy ->
                assertTrue("did not answer with HTTP" in ask(proxy.address, store, request))
            }
        }
    }

    /** A tunnel whose server sends [answer] and takes everything. */
    private fun answering(answer: ByteArray, onClose: () -> Unit = {}) = object : Tunnel {
        override val input = answer.inputStream()
        override val output = ByteArrayOutputStream()
        override fun close() = onClose()
    }

    @Test
    fun connectionsThatSayNothingNeitherPileUpNorLockTheWebViewOutForGood() {
        val (own, store) = testKeys()
        FakeWeb("<p>hello</p>").use { web ->
            LocalWebProxy(own, web::dial).use { proxy ->
                val before = Thread.activeCount()
                val idle = List(200) { Socket("127.0.0.1", proxy.address.substringAfterLast(':').toInt()) }
                // The ones above the limit are closed at once; the others hold a thread each.
                val refused = idle.count {
                    it.soTimeout = 500
                    try {
                        it.getInputStream().read() == -1
                    } catch (_: SocketTimeoutException) {
                        false
                    } catch (_: IOException) {
                        true
                    }
                }
                assertEquals(200 - 64, refused)
                assertTrue(Thread.activeCount() - before <= 64)
                idle.forEach(Socket::close)
                Thread.sleep(500)
                assertTrue("hello" in ask(proxy.address, store, "GET / HTTP/1.1\r\nHost: x\r\n\r\n"))
            }
        }
    }

    @Test
    fun aRequestThatIsStillDiallingWhenTheProxyClosesReachesNobody() {
        val (own, store) = testKeys()
        val dialling = CountDownLatch(1)
        val go = CountDownLatch(1)
        val closed = CountDownLatch(1)
        val tunnel = answering("HTTP/1.1 200 OK\r\n\r\n".toByteArray()) { closed.countDown() }
        val proxy = LocalWebProxy(own) {
            dialling.countDown()
            go.await()
            tunnel
        }
        thread(isDaemon = true) {
            try {
                ask(proxy.address, store, "POST /decide HTTP/1.1\r\nHost: x\r\n\r\n")
            } catch (_: IOException) {
                // The proxy is closed under the request.
            }
        }
        assertTrue(dialling.await(10, TimeUnit.SECONDS))
        proxy.close()
        go.countDown()
        assertTrue("the late tunnel is closed", closed.await(10, TimeUnit.SECONDS))
        assertEquals(0, tunnel.output.size())
    }

    /** An exception on one of the proxy's threads ends the whole app on Android. */
    @Test
    fun aConnectionMayEndWhileTheProxyCloses() {
        val (own, _) = testKeys()
        val failures = ConcurrentLinkedQueue<Throwable>()
        val before = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { _, failure -> failures += failure }
        try {
            repeat(2_000) {
                val proxy = LocalWebProxy(own) { throw IOException("not used") }
                // One connection: it ends by itself at about the moment when the proxy ends it.
                Socket("127.0.0.1", proxy.address.substringAfterLast(':').toInt()).close()
                proxy.close()
            }
            Thread.sleep(200)
        } finally {
            Thread.setDefaultUncaughtExceptionHandler(before)
        }
        assertEquals(emptyList<Throwable>(), failures.toList())
    }

    @Test
    fun afterClosingNothingListens() {
        val (own, _) = testKeys()
        val proxy = LocalWebProxy(own) { throw IOException("not used") }
        proxy.close()
        proxy.close()
        assertThrows(ConnectException::class.java) { Socket("127.0.0.1", proxy.address.substringAfterLast(':').toInt()).close() }
    }

    @Test
    fun theHeadKeepsAWebSocketAndAForeignOriginAsTheyAre() {
        val address = "https://$WEB_HOST:4711"
        val socket = "GET /ws HTTP/1.1\r\nHost: $WEB_HOST:4711\r\nConnection: Upgrade\r\nUpgrade: websocket\r\norigin: $address\r\n\r\n"
        assertEquals(
            socket.replace("origin: https://", "Origin: http://"),
            forwardedHead(socket, address).decodeToString(),
        )
        val foreign = "POST / HTTP/1.1\r\nOrigin: https://evil.example\r\n\r\n"
        assertEquals(
            "POST / HTTP/1.1\r\nOrigin: https://evil.example\r\nConnection: close\r\n\r\n",
            forwardedHead(foreign, address).decodeToString(),
        )
        // An origin that only begins like the proxy's address is a foreign one.
        val longer = "POST / HTTP/1.1\r\nOrigin: ${address}1\r\n\r\n"
        assertTrue("Origin: ${address}1\r\n" in forwardedHead(longer, address).decodeToString())
    }

    @Test
    fun aHeadThatEndsEarlyOrNeverIsRefused() {
        assertNull(readHead("".byteInputStream()))
        assertThrows(IOException::class.java) { readHead("GET / HT".byteInputStream()) }
        assertThrows(IOException::class.java) { readHead(("GET /" + "a".repeat(70_000)).byteInputStream()) }
    }

    @Test
    fun aHalfClosedRequestStillReceivesItsResponse() {
        val (own, store) = testKeys()
        val arrived = CountDownLatch(1)
        FakeWeb(reply = {
            arrived.countDown()
            Thread.sleep(100)
            "200 OK" to "<p>after half-close</p>"
        }).use { web ->
            LocalWebProxy(own, web::dial).use { proxy ->
                val host = proxy.address.removePrefix("https://")
                val port = proxy.address.substringAfterLast(':').toInt()
                val context = javax.net.ssl.SSLContext.getInstance("TLS").apply {
                    init(
                        javax.net.ssl.KeyManagerFactory.getInstance(javax.net.ssl.KeyManagerFactory.getDefaultAlgorithm())
                            .apply { init(store, TEST_STORE_PASSWORD) }.keyManagers,
                        javax.net.ssl.TrustManagerFactory.getInstance(javax.net.ssl.TrustManagerFactory.getDefaultAlgorithm())
                            .apply { init(store) }.trustManagers,
                        null,
                    )
                }
                (context.socketFactory.createSocket("127.0.0.1", port) as javax.net.ssl.SSLSocket).use { client ->
                    client.soTimeout = 10_000
                    client.startHandshake()
                    client.outputStream.write("GET /slow HTTP/1.1\r\nHost: $host\r\n\r\n".toByteArray())
                    client.outputStream.flush()
                    assertTrue(arrived.await(10, TimeUnit.SECONDS))
                    // Half-close the request stream while the response is still being prepared.
                    client.shutdownOutput()
                    val answer = client.inputStream.readBytes().decodeToString()
                    assertTrue(answer, answer.startsWith("HTTP/1.1 200 OK\r\n") && answer.endsWith("<p>after half-close</p>"))
                }
            }
        }
    }
}
