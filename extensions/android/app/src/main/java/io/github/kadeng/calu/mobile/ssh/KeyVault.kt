package io.github.kadeng.calu.mobile.ssh

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec

/**
 * The app's SSH key: its public half, and signing with the private half. The private key
 * itself is not part of the interface, because the app never holds it.
 */
interface SshIdentity {
    /** The public key, on the curve P-256. */
    val publicKey: ECPublicKey

    /**
     * Sign a message with the private key (ECDSA with SHA-256).
     *
     * @return The signature in DER form.
     * @throws java.security.GeneralSecurityException if the key cannot sign, e.g. because it
     *   was deleted meanwhile.
     */
    fun sign(message: ByteArray): ByteArray
}

/** Where the app's SSH key is kept. */
interface KeyVault {
    /** The app's key; the first call creates it. */
    fun identity(): SshIdentity

    /**
     * Delete the key and create a new one. Nothing is changed on any server: a server that
     * holds the old public key keeps its line, for which no private key exists any more.
     *
     * @return The new key.
     */
    fun regenerate(): SshIdentity
}

/**
 * The app's SSH key inside the Android Keystore.
 *
 * The key pair is generated in the Keystore under the alias [alias] and cannot be exported:
 * the private key stays in the Keystore (on a phone with secure hardware, inside it) and only
 * this app may ask the Keystore to sign with it. The key needs no screen unlock per use, so
 * that the app can reconnect in the background. Android excludes Keystore keys from backups
 * and removes them when the app is uninstalled.
 *
 * @param alias The Keystore alias of the key.
 */
class AndroidKeyVault(private val alias: String = "calu-ssh") : KeyVault {
    private val store: KeyStore = KeyStore.getInstance(PROVIDER).apply { load(null) }

    @Synchronized
    override fun identity(): SshIdentity {
        if (!store.containsAlias(alias)) generate()
        return read()
    }

    @Synchronized
    override fun regenerate(): SshIdentity {
        if (store.containsAlias(alias)) store.deleteEntry(alias)
        generate()
        return read()
    }

    /** Create the key pair in the Keystore: P-256, for signing with SHA-256 only. */
    private fun generate() {
        val spec = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .build()
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, PROVIDER).run {
            initialize(spec)
            generateKeyPair()
        }
    }

    /** The key under [alias] as an identity that signs through the Keystore. */
    private fun read(): SshIdentity {
        val public = store.getCertificate(alias).publicKey as ECPublicKey
        val private = store.getKey(alias, null) as PrivateKey
        return object : SshIdentity {
            override val publicKey: ECPublicKey = public

            override fun sign(message: ByteArray): ByteArray =
                Signature.getInstance("SHA256withECDSA").run {
                    initSign(private)
                    update(message)
                    sign()
                }
        }
    }

    private companion object {
        const val PROVIDER = "AndroidKeyStore"
    }
}
