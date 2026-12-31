package io.github.kadeng.calu.mobile.testing

import io.github.kadeng.calu.mobile.web.Tunnel
import java.io.Closeable
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/**
 * A request [FakeWeb] got.
 *
 * @property line The request line, e.g. "GET / HTTP/1.1".
 * @property headers The headers by lower-case name.
 * @property body The body; "" for none.
 */
data class WebRequest(val line: String, val headers: Map<String, String>, val body: String)

/**
 * A stand-in for `calu web`: plain HTTP on a free port of 127.0.0.1, one request per connection.
 *
 * A request is answered with what [reply] gives for it: by default [page] to a GET and "ok" to a POST. A WebSocket handshake is
 * accepted, and the first text message (up to 125 bytes) is sent back once. The requests can be
 * read from [requests].
 *
 * @param page The HTML page of every GET.
 * @param reply Gives the status, e.g. "200 OK", and the HTML for a request. It is called on a thread of its own.
 */
class FakeWeb(
    private val page: String = "<!doctype html><title>fake</title>",
    private val reply: (WebRequest) -> Pair<String, String> = { "200 OK" to if (it.line.startsWith("POST")) "ok" else page },
) : Closeable {
    private val listener = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))

    /** The requests in the order they came. */
    val requests = ConcurrentLinkedQueue<WebRequest>()

    init {
        thread(isDaemon = true) {
            try {
                while (true) listener.accept().let { thread(isDaemon = true) { it.use(::answer) } }
            } catch (_: IOException) {
                // The listener was closed.
            }
        }
    }

    /** Open a connection to this server, in place of a channel of the SSH connection. */
    fun dial(): Tunnel {
        val socket = Socket("127.0.0.1", listener.localPort)
        return object : Tunnel {
            override val input: InputStream = socket.getInputStream()
            override val output: OutputStream = socket.getOutputStream()
            override fun shutdownOutput() {
                try {
                    socket.shutdownOutput()
                } catch (_: IOException) {
                    // The socket is already closed.
                }
            }
            override fun close() = socket.close()
        }
    }

    /** Wait up to 30 seconds for a request whose line starts with [start], and take it out of [requests]. */
    fun await(start: String): WebRequest {
        val end = System.nanoTime() + TimeUnit.SECONDS.toNanos(30)
        while (System.nanoTime() < end) {
            requests.firstOrNull { it.line.startsWith(start) }?.let { if (requests.remove(it)) return it }
            Thread.sleep(20)
        }
        throw AssertionError("no request \"$start\" came, only ${requests.map { it.line }}")
    }

    override fun close() = listener.close()

    private fun answer(socket: Socket) {
        val input = socket.getInputStream()
        val output = socket.getOutputStream()
        val line = readLine(input)
        val headers = generateSequence { readLine(input).ifEmpty { null } }
            .associate { it.substringBefore(':').lowercase() to it.substringAfter(':').trim() }
        val body = String(ByteArray(headers["content-length"]?.toInt() ?: 0).also { exactly(input, it) })
        val request = WebRequest(line, headers, body)
        requests += request
        val key = headers["sec-websocket-key"]
        if (key != null) return echo(key, headers["sec-websocket-protocol"], input, output)
        val (status, html) = reply(request)
        val content = html.toByteArray()
        output.write(
            ("HTTP/1.1 $status\r\nContent-Type: text/html\r\nContent-Length: ${content.size}\r\n" +
                "Connection: close\r\n\r\n").toByteArray() + content,
        )
    }

    /** Accept a WebSocket and send its first message back. */
    private fun echo(key: String, protocols: String?, input: InputStream, output: OutputStream) {
        val digest = MessageDigest.getInstance("SHA-1").digest("${key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11".toByteArray())
        val protocol = protocols?.let { "Sec-WebSocket-Protocol: ${it.substringBefore(',')}\r\n" }.orEmpty()
        output.write(
            ("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n$protocol" +
                "Sec-WebSocket-Accept: ${Base64.getEncoder().encodeToString(digest)}\r\n\r\n").toByteArray(),
        )
        val head = ByteArray(6).also { exactly(input, it) }
        val text = ByteArray(head[1].toInt() and 0x7f).also { exactly(input, it) }
        for (index in text.indices) text[index] = (text[index].toInt() xor head[2 + index % 4].toInt()).toByte()
        output.write(byteArrayOf(0x81.toByte(), text.size.toByte()) + text)
        input.read()
    }

    private fun readLine(input: InputStream): String {
        val line = StringBuilder()
        while (true) {
            val byte = input.read()
            if (byte < 0 || byte == '\n'.code) return line.toString().trimEnd('\r')
            line.append(byte.toChar())
        }
    }

    private fun exactly(input: InputStream, into: ByteArray) {
        var at = 0
        while (at < into.size) {
            val count = input.read(into, at, into.size - at)
            if (count < 0) throw IOException("the stream ended")
            at += count
        }
    }
}
