package io.github.kadeng.calu.mobile.web

import java.io.BufferedInputStream
import java.io.Closeable
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.Socket
import java.security.Principal
import java.security.PrivateKey
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.Semaphore
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509ExtendedKeyManager
import javax.net.ssl.X509TrustManager

/** The only host name `calu web` answers to (`calu.web.app.WEB_HOST_NAME`). A web view resolves it to the phone itself. */
const val WEB_HOST = "calu.localhost"

/** Milliseconds a connection may stay silent during its handshake and the head of its request. */
private const val HEAD_TIMEOUT_MS = 30_000

/**
 * The most connections that may be in their handshake or the head of their request at a time. Every app on
 * the phone can open one, and each holds a thread; a web view uses six.
 */
private const val PENDING_LIMIT = 64

/** The most bytes of a request's head; a longer one ends the connection. */
private const val HEAD_LIMIT = 64 * 1024

/** One connection to `calu web` on the server. Closing it ends both streams. */
interface Tunnel : Closeable {
    val input: InputStream
    val output: OutputStream

    /**
     * Signal end-of-stream on [output] without closing [input] when supported, so a
     * half-closed HTTP request still receives its response. Defaults to closing [output].
     */
    fun shutdownOutput() {
        try {
            output.close()
        } catch (_: IOException) {
            // The stream is already closed.
        }
    }
}

/**
 * The web interface of the server, for the app's own web view: an HTTPS port on the phone's
 * loopback interface that passes each request on through [dial].
 *
 *     web view ──TLS 1.3, certificate of [identity] on both sides──► this proxy
 *              ──[dial]: a channel of the app's SSH connection──► calu web on the server
 *
 * A web view takes no socket factory, so there has to be a port, and every app on the phone can
 * connect to it. Only one that shows the certificate of [identity] gets past the handshake.
 *
 * `calu web` speaks HTTP and does not know of the proxy. So the proxy changes the head of a request
 * (see [forwardedHead]) and nothing else, and each connection carries one request.
 *
 * It listens from its creation until [close]. If [dial] fails, the web view gets a page that
 * says why.
 *
 * @param identity The certificate both ends show.
 * @param dial Opens a connection to `calu web`. It is called on a thread of its own per
 *   request and may block; it throws an [IOException] if there is no way to `calu web`.
 */
class LocalWebProxy(private val identity: WebIdentity, private val dial: () -> Tunnel) : Closeable {
    private val threads = Executors.newCachedThreadPool { run -> Thread(run, "calu-web").apply { isDaemon = true } }
    private val open: MutableSet<Closeable> = ConcurrentHashMap.newKeySet()
    private val pending = Semaphore(PENDING_LIMIT)

    private val listener: SSLServerSocket = run {
        val context = SSLContext.getInstance("TLS")
        context.init(arrayOf(OwnKey(identity)), arrayOf(OwnCertificateOnly(identity)), null)
        val loopback = InetAddress.getByAddress(byteArrayOf(127, 0, 0, 1))
        (context.serverSocketFactory.createServerSocket(0, 50, loopback) as SSLServerSocket).apply {
            enabledProtocols = arrayOf("TLSv1.3")
            needClientAuth = true
        }
    }

    /** The address of the web interface for the web view, without a slash at the end. */
    val address: String = "https://$WEB_HOST:${listener.localPort}"

    init {
        threads.execute {
            try {
                while (true) {
                    val browser = listener.accept() as SSLSocket
                    if (pending.tryAcquire()) threads.execute { serve(browser) } else quietly(browser)
                }
            } catch (_: IOException) {
                // The listener was closed.
            } catch (_: RejectedExecutionException) {
                // It was closed just after it accepted a connection, which nobody serves.
            }
        }
    }

    /** Stop listening and end every open connection. Later calls do nothing. */
    override fun close() {
        if (listener.isClosed) return
        listener.close()
        // On a thread of its own: closing sends a message, which Android forbids on the main thread.
        // Without a copy of the set: Kotlin's `toList` fails if the only connection ends meanwhile.
        threads.execute { for (connection in open) quietly(connection) }
        threads.shutdown()
    }

    /**
     * Serve one connection of the web view to its end. If [dial] fails or `calu web` does not answer with
     * HTTP, the web view gets a [failurePage]. Any other failure ends the connection and is not reported.
     */
    private fun serve(browser: SSLSocket) {
        try {
            val requests: InputStream
            val head: String
            try {
                keep(browser)
                browser.soTimeout = HEAD_TIMEOUT_MS
                browser.startHandshake()
                requests = BufferedInputStream(browser.inputStream)
                head = readHead(requests) ?: return
            } finally {
                pending.release()
            }
            val tunnel = try {
                dial()
            } catch (failed: IOException) {
                return browser.outputStream.write(failurePage(failed.message ?: failed.toString()))
            }
            try {
                keep(tunnel)
                tunnel.output.write(forwardedHead(head, address))
                tunnel.output.flush()
                browser.soTimeout = 0
                threads.execute {
                    // The rest of the request, then what a WebSocket's page sends.
                    try {
                        pass(requests, tunnel.output)
                        tunnel.shutdownOutput()
                    } catch (_: IOException) {
                        // Either end is gone; closing the tunnel ends the other direction too.
                        quietly(tunnel)
                    }
                }
                val answers = BufferedInputStream(tunnel.input)
                answers.mark(1)
                if (answers.read() == 'H'.code) {
                    answers.reset()
                    pass(answers, browser.outputStream)
                } else {
                    browser.outputStream.write(
                        failurePage(
                            "calu web did not answer with HTTP. If it serves HTTPS itself (--web-tls-cert), " +
                                "the app cannot use it.",
                        ),
                    )
                }
            } finally {
                quietly(tunnel)
                open -= tunnel
            }
        } catch (_: IOException) {
            // The web view or the server ended the connection, or the client is not the app's web view.
        } catch (_: RejectedExecutionException) {
            // The proxy was closed meanwhile.
        } finally {
            quietly(browser)
            open -= browser
        }
    }

    /** Have [close] end this resource too. If the proxy is closed already, it ends the resource and throws. */
    private fun keep(resource: Closeable) {
        open += resource
        if (listener.isClosed) {
            quietly(resource)
            throw IOException("the web interface was closed")
        }
    }

    /** Copy a stream to its end, handing on each piece at once. */
    private fun pass(from: InputStream, to: OutputStream) {
        val buffer = ByteArray(16 * 1024)
        while (true) {
            val count = from.read(buffer)
            if (count < 0) return
            to.write(buffer, 0, count)
            to.flush()
        }
    }

    /** Close something whose failure to close changes nothing. */
    private fun quietly(resource: Closeable) {
        try {
            resource.close()
        } catch (_: IOException) {
            // It is gone either way.
        }
    }
}

/**
 * Read the head of an HTTP request: the request line and the headers, with the blank line.
 *
 * @return The head, or null if the stream ended before it began.
 * @throws IOException if it ends within the head, or the head is longer than [HEAD_LIMIT].
 */
internal fun readHead(from: InputStream): String? {
    val head = StringBuilder()
    while (!head.endsWith("\r\n\r\n")) {
        val byte = from.read()
        if (byte < 0) return if (head.isEmpty()) null else throw IOException("the request ended in its head")
        if (head.length >= HEAD_LIMIT) throw IOException("the head of the request is too long")
        head.append(byte.toChar())
    }
    return head.toString()
}

/**
 * The head of a request as `calu web` has to get it.
 *
 * - `Origin`, where it names this proxy, gets the scheme `calu web` serves, `http`, because it
 *   compares the two. The origin of any other page stays as it is, and `calu web` refuses it.
 * - `Connection: close`, except for a WebSocket: the next request comes on a connection of its
 *   own, and its head is changed as well.
 *
 * @param head The head as the web view sent it.
 * @param address The address of the proxy, `https://host:port`.
 */
internal fun forwardedHead(head: String, address: String): ByteArray {
    val lines = head.removeSuffix("\r\n\r\n").split("\r\n")
    val headers = lines.drop(1).map { it.substringBefore(':').trim().lowercase() to it }
    val webSocket = headers.any { (name, line) -> name == "upgrade" && line.contains("websocket", ignoreCase = true) }
    val kept = headers.mapNotNull { (name, line) ->
        when {
            name == "connection" && !webSocket -> null
            name == "origin" && line.substringAfter(':').trim() == address -> "Origin: http" + address.removePrefix("https")
            else -> line
        }
    }
    val added = listOfNotNull("Connection: close".takeUnless { webSocket })
    return (listOf(lines.first()) + kept + added).joinToString("\r\n", postfix = "\r\n\r\n").toByteArray(Charsets.ISO_8859_1)
}

/** A whole HTTP answer with a page that says why the web interface cannot be shown. */
internal fun failurePage(reason: String): ByteArray {
    val shown = reason.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    val body = """
        <!doctype html><meta name="viewport" content="width=device-width"><title>calu web</title>
        <style>:root { color-scheme: light dark } body { font: 1rem sans-serif; margin: 1.5rem }</style>
        <h1>The web interface does not answer</h1><p>$shown</p>
        <p>It runs with <code>calu serve</code> on the server, or on its own with <code>calu web</code>. An SSH key that is
        limited in <code>authorized_keys</code> also needs <code>port-forwarding</code>.</p>
    """.trimIndent().toByteArray()
    val head = "HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/html; charset=utf-8\r\n" +
        "Content-Length: ${body.size}\r\nConnection: close\r\n\r\n"
    return head.toByteArray() + body
}

/** Shows the certificate of [identity] to whoever connects. */
private class OwnKey(private val identity: WebIdentity) : X509ExtendedKeyManager() {
    override fun chooseServerAlias(keyType: String?, issuers: Array<Principal>?, socket: Socket?) = ALIAS
    override fun chooseEngineServerAlias(keyType: String?, issuers: Array<Principal>?, engine: SSLEngine?) = ALIAS
    override fun getServerAliases(keyType: String?, issuers: Array<Principal>?) = arrayOf(ALIAS)
    override fun getClientAliases(keyType: String?, issuers: Array<Principal>?): Array<String>? = null
    override fun chooseClientAlias(keyTypes: Array<String>?, issuers: Array<Principal>?, socket: Socket?): String? = null
    override fun getCertificateChain(alias: String?): Array<X509Certificate> = arrayOf(identity.certificate)
    override fun getPrivateKey(alias: String?): PrivateKey = identity.key

    private companion object {
        const val ALIAS = "calu-web"
    }
}

/** Accepts a client that shows exactly the certificate of [identity], and nobody else. */
private class OwnCertificateOnly(private val identity: WebIdentity) : X509TrustManager {
    override fun checkClientTrusted(chain: Array<X509Certificate>?, authType: String?) {
        if (!identity.owns(chain?.firstOrNull())) throw CertificateException("not this app's web view")
    }

    override fun checkServerTrusted(chain: Array<X509Certificate>?, authType: String?) =
        throw CertificateException("the proxy connects to no server through TLS")

    /** None is named: the web view answers for this address without choosing by issuer. */
    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}
