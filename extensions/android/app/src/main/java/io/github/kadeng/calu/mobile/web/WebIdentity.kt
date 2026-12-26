package io.github.kadeng.calu.mobile.web

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.math.BigInteger
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import javax.security.auth.x500.X500Principal

/**
 * The key and the self-signed certificate that both ends of the web interface's connection
 * inside the phone show each other: the app's web view and the app's [LocalWebProxy].
 *
 * Each end accepts exactly this certificate, so another app can neither use the proxy nor
 * pretend to be it. TLS 1.3 signs a client's and a server's proof differently, so what one
 * end shows cannot be used as the proof of the other.
 *
 * @property key The private key; a reference into the key store in the app.
 * @property certificate Its certificate.
 */
class WebIdentity(val key: PrivateKey, val certificate: X509Certificate) {
    /** Whether [other] is exactly this identity's certificate. */
    fun owns(other: X509Certificate?): Boolean = other != null && certificate.encoded.contentEquals(other.encoded)
}

/**
 * The app's [WebIdentity], kept in the Android Keystore under [alias]; the first call creates
 * it. The private key cannot be exported, only this app may use it, and Android removes it
 * with the app.
 *
 * @param alias The Keystore alias; tests use their own.
 * @throws java.security.GeneralSecurityException if the Keystore cannot create or read the key.
 */
@Synchronized
fun keystoreWebIdentity(alias: String = "calu-web"): WebIdentity {
    val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
    if (!store.containsAlias(alias)) {
        val spec = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            // TLS hashes the message itself and asks the key to sign the hash: DIGEST_NONE.
            .setDigests(KeyProperties.DIGEST_NONE, KeyProperties.DIGEST_SHA256)
            .setCertificateSubject(X500Principal("CN=$WEB_HOST"))
            .setCertificateSerialNumber(BigInteger.ONE)
            .build()
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").run {
            initialize(spec)
            generateKeyPair()
        }
    }
    return WebIdentity(store.getKey(alias, null) as PrivateKey, store.getCertificate(alias) as X509Certificate)
}
