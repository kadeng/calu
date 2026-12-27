package io.github.kadeng.calu.mobile.web

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.security.KeyStore
import java.security.PrivateKey
import java.security.cert.X509Certificate
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

/** The password of the key stores [testKeys] makes. */
val TEST_STORE_PASSWORD = "secret".toCharArray()

/**
 * A new key with its self-signed certificate, as [WebIdentity] and as the key store that
 * holds it. The JDK's `keytool` makes it in a temporary directory, which is deleted again.
 */
fun testKeys(): Pair<WebIdentity, KeyStore> {
    val folder = Files.createTempDirectory("calu-test-keys").toFile()
    try {
        val file = File(folder, "keys")
        val made = ProcessBuilder(
            File(System.getProperty("java.home"), "bin/keytool").path,
            "-genkeypair", "-alias", "k", "-keyalg", "EC", "-groupname", "secp256r1", "-dname", "CN=$WEB_HOST",
            "-storetype", "PKCS12", "-storepass", String(TEST_STORE_PASSWORD), "-keystore", file.path,
        ).redirectErrorStream(true).redirectOutput(File(folder, "log")).start().waitFor()
        check(made == 0) { File(folder, "log").readText() }
        val store = KeyStore.getInstance("PKCS12").apply { file.inputStream().use { load(it, TEST_STORE_PASSWORD) } }
        val identity = WebIdentity(
            store.getKey("k", TEST_STORE_PASSWORD) as PrivateKey,
            store.getCertificate("k") as X509Certificate,
        )
        return identity to store
    } finally {
        folder.deleteRecursively()
    }
}

/** A new [WebIdentity] for a test that needs no client of its own. */
fun testWebIdentity(): WebIdentity = testKeys().first

/**
 * Send one request to a [LocalWebProxy] and return the whole answer.
 *
 * @param address The proxy's address.
 * @param shown The key store whose certificate the client shows; null for none.
 * @throws IOException if the proxy refuses the client.
 */
fun ask(address: String, shown: KeyStore?, request: String): String {
    val keys = shown?.let {
        KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm()).apply { init(it, TEST_STORE_PASSWORD) }
    }
    val anyServer = object : X509TrustManager {
        override fun checkClientTrusted(chain: Array<X509Certificate>?, authType: String?) = Unit
        override fun checkServerTrusted(chain: Array<X509Certificate>?, authType: String?) = Unit
        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }
    val context = SSLContext.getInstance("TLS").apply { init(keys?.keyManagers, arrayOf(anyServer), null) }
    return context.socketFactory.createSocket("127.0.0.1", address.substringAfterLast(':').toInt()).use {
        it.soTimeout = 10_000
        it.getOutputStream().write(request.toByteArray())
        it.getInputStream().readBytes().decodeToString().ifEmpty { throw IOException("refused") }
    }
}
