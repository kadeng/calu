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
import java.security.KeyStore
import java.security.cert.X509Certificate
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager
import kotlin.concurrent.thread

/** The proxy between the app's web view and `calu web`, with a TLS client of the JVM in place of the web view. */
class LocalWebProxyTest {
    /**
     * Send one request to the proxy and return the whole answer.
     *
     * @param shown The key store whose certificate the client shows; null for none.
     * @throws IOException if the proxy refuses the client.
     */
    private fun ask(proxy: LocalWebProxy, shown: KeyStore?, request: String): String {
        val keys = shown?.let {
            KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm()).apply { init(it, TEST_STORE_PASSWORD) }
        }
        val anyServer = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>?, authType: String?) = Unit
            override fun checkServerTrusted(chain: Array<X509Certificate>?, authType: String?) = Unit
            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }
        val context = SSLContext.getInstance("TLS").apply { init(keys?.keyManagers, arrayOf(anyServer), null) }
        return context.socketFactory.createSocket("127.0.0.1", portOf(proxy)).use {
            it.soTimeout = 10_000
            it.getOutputStream().write(request.toByteArray())
            it.getInputStream().readBytes().decodeToString().ifEmpty { throw IOException("refused") }
        }
    }

    private fun portOf(proxy: LocalWebProxy) = proxy.address.substringAfterLast(':').toInt()

    @Test
    fun aRequestGoesThroughWithItsBodyAndTheAnswerComesBack() {
        val (own, store) = testKeys()
        FakeWeb("<p>hello</p>").use { web ->
            LocalWebProxy(own, web::dial).use { proxy ->
                val host = proxy.address.removePrefix("https://")
                val answer = ask(proxy, store, "GET /a HTTP/1.1\r\nHost: $host\r\nConnection: keep-alive\r\n\r\n")
                assertTrue(answer, answer.startsWith("HTTP/1.1 200 OK\r\n") && answer.endsWith("<p>hello</p>"))
                assertEquals("close", web.await("GET /a ").headers["connection"])

                val post = "POST /b HTTP/1.1\r\nHost: $host\r\nOrigin: ${proxy.address}\r\nContent-Length: 5\r\n\r\nx=1&y"
                assertTrue(ask(proxy, store, post).endsWith("ok"))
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
                assertThrows(IOException::class.java) { ask(proxy, shown = null, request) }
                // The other certificate has the same subject, so only its key tells the two apart.
                assertThrows(IOException::class.java) { ask(proxy, shown = other, request) }
                val plain = Socket("127.0.0.1", portOf(proxy)).use {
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
            val page = ask(proxy, store, request)
            assertTrue(page, page.startsWith("HTTP/1.1 502 ") && "no &lt;way&gt; there" in page)
        }
        // Nothing, and the alert of a TLS server that got plain HTTP.
        for (answer in listOf(byteArrayOf(), byteArrayOf(0x15, 3, 1, 0, 2, 2, 70))) {
            LocalWebProxy(own) { answering(answer) }.use { proxy ->
                assertTrue("did not answer with HTTP" in ask(proxy, store, request))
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
                val idle = List(200) { Socket("127.0.0.1", portOf(proxy)) }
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
                assertTrue("hello" in ask(proxy, store, "GET / HTTP/1.1\r\nHost: x\r\n\r\n"))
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
                ask(proxy, store, "POST /decide HTTP/1.1\r\nHost: x\r\n\r\n")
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

    @Test
    fun afterClosingNothingListens() {
        val (own, _) = testKeys()
        val proxy = LocalWebProxy(own) { throw IOException("not used") }
        proxy.close()
        proxy.close()
        assertThrows(ConnectException::class.java) { Socket("127.0.0.1", portOf(proxy)).close() }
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
}
