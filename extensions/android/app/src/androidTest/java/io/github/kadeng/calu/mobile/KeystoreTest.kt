package io.github.kadeng.calu.mobile

import android.content.Context
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.KeystoreSecretBox
import io.github.kadeng.calu.mobile.data.PrefsSettings
import io.github.kadeng.calu.mobile.ssh.AndroidKeyVault
import io.github.kadeng.calu.mobile.ssh.authorizedKeysLine
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import android.security.keystore.KeyInfo
import android.security.keystore.KeyProperties
import java.security.KeyFactory
import java.security.KeyStore
import java.security.Signature
import java.security.spec.ECPrivateKeySpec
import java.security.spec.InvalidKeySpecException

private const val KEY_ALIAS = "calu-test-ssh"
private const val BOX_ALIAS = "calu-test-secrets"
private const val PREFS = "calu-test"

/** The parts of the app that need the phone's key store, with aliases and a file of their own. */
@RunWith(AndroidJUnit4::class)
class KeystoreTest {
    private val context: Context = InstrumentationRegistry.getInstrumentation().targetContext
    private val store: KeyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    /** Delete the tests' two keys from the phone's key store, and the tests' preferences file. */
    @After
    fun removeTheTestKeys() {
        for (alias in listOf(KEY_ALIAS, BOX_ALIAS)) if (store.containsAlias(alias)) store.deleteEntry(alias)
        context.deleteSharedPreferences(PREFS)
    }

    @Test
    fun theKeyIsCreatedOnceAndSignsThroughTheKeystore() {
        val vault = AndroidKeyVault(KEY_ALIAS)
        val identity = vault.identity()
        val again = AndroidKeyVault(KEY_ALIAS).identity()
        assertEquals(authorizedKeysLine(identity.publicKey), authorizedKeysLine(again.publicKey))
        assertEquals(256, identity.publicKey.params.order.bitLength())

        val message = "a message to sign".toByteArray()
        val verifier = Signature.getInstance("SHA256withECDSA")
        verifier.initVerify(identity.publicKey)
        verifier.update(message)
        assertTrue(verifier.verify(identity.sign(message)))
    }

    @Test
    fun thePrivateKeyCannotBeTakenOutOfTheKeystore() {
        AndroidKeyVault(KEY_ALIAS).identity()
        val private = store.getKey(KEY_ALIAS, null)
        // The Keystore hands out a reference: it has no encoded form to copy, and the
        // Keystore's own key factory refuses to give the private number.
        assertNull(private.encoded)
        val factory = KeyFactory.getInstance(private.algorithm, "AndroidKeyStore")
        assertThrows(InvalidKeySpecException::class.java) { factory.getKeySpec(private, ECPrivateKeySpec::class.java) }
        // What the Keystore says about the key: for signing only.
        val info = factory.getKeySpec(private, KeyInfo::class.java)
        assertEquals(KeyProperties.PURPOSE_SIGN, info.purposes)
        assertEquals(KeyProperties.ORIGIN_GENERATED, info.origin)
    }

    @Test
    fun aNewKeyReplacesTheOldOne() {
        val vault = AndroidKeyVault(KEY_ALIAS)
        val before = authorizedKeysLine(vault.identity().publicKey)
        val after = authorizedKeysLine(vault.regenerate().publicKey)
        assertNotEquals(before, after)
        assertEquals(after, authorizedKeysLine(vault.identity().publicKey))
        assertEquals(1, store.aliases().toList().count { it == KEY_ALIAS })
    }

    @Test
    fun sealedSecretRoundTripsWithoutPlainText() {
        val box = KeystoreSecretBox(BOX_ALIAS)
        val sealed = box.seal("user-pw")
        assertTrue("user-pw" !in sealed)
        assertNotEquals(sealed, box.seal("user-pw"))
        assertEquals("user-pw", KeystoreSecretBox(BOX_ALIAS).open(sealed))
        assertNull(box.open("not sealed by this box"))
        assertNull(box.open(sealed.dropLast(4) + "AAAA"))
    }

    @Test
    fun settingsPersistAndThePasswordIsEncryptedOnDisk() {
        val first = PrefsSettings(context, KeystoreSecretBox(BOX_ALIAS), PREFS)
        assertEquals(ConnectionSettings(), first.connection)
        assertNull(first.password)
        first.connection = ConnectionSettings(" buildbox ", 2222, "kai", " ")
        first.muteUntil = 12_345
        first.password = "user-pw"
        first.trustHostKey("buildbox", 2222, "SHA256:abc")

        val second = PrefsSettings(context, KeystoreSecretBox(BOX_ALIAS), PREFS)
        assertEquals(ConnectionSettings("buildbox", 2222, "kai", "calu"), second.connection)
        assertEquals(12_345L, second.muteUntil)
        assertEquals("user-pw", second.password)
        assertEquals("SHA256:abc", second.trustedHostKey("buildbox", 2222))
        assertNull(second.trustedHostKey("buildbox", 22))

        val onDisk = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).all.values.joinToString()
        assertTrue("user-pw" !in onDisk)

        second.password = null
        assertNull(PrefsSettings(context, KeystoreSecretBox(BOX_ALIAS), PREFS).password)
    }
}
