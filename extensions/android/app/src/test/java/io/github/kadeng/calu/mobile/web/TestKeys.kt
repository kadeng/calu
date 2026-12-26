package io.github.kadeng.calu.mobile.web

import java.io.File
import java.nio.file.Files
import java.security.KeyStore
import java.security.PrivateKey
import java.security.cert.X509Certificate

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
