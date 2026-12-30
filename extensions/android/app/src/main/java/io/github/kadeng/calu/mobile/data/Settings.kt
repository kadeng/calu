package io.github.kadeng.calu.mobile.data

import android.content.Context
import android.content.SharedPreferences
import io.github.kadeng.calu.mobile.lock.LockWhen
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** The port of calu's web interface where none is chosen. */
const val WEB_PORT = 8800

/** The sizes the text of the terminal can have, in sp. */
val TERMINAL_TEXT_SIZES = 6..30

/** The size it has until the user changes it. */
const val TERMINAL_TEXT_SIZE = 12

/** The value of [SettingsStore.muteUntil] for "muted until I say otherwise". */
const val MUTED_FOREVER = Long.MAX_VALUE

/**
 * The server the app connects to, as the user entered it.
 *
 * @property host The server's name or address; "" before the user entered one.
 * @property port Its SSH port.
 * @property user The account on the server.
 * @property command How calu is started there.
 * @property webPort The port of its web interface on the server (`calu serve --web-port`).
 */
data class ConnectionSettings(
    val host: String = "",
    val port: Int = 22,
    val user: String = "",
    val command: String = "calu",
    val webPort: Int = WEB_PORT,
) {
    /** True if the fields a connection needs are filled in. */
    val complete: Boolean get() = host.isNotBlank() && user.isNotBlank() && port in 1..65535 && webPort in 1..65535
}

/** What the app remembers between its starts. */
interface SettingsStore {
    /** The server the app connects to. */
    var connection: ConnectionSettings

    /**
     * Until when notifications about escalations are muted: milliseconds since the epoch,
     * 0 for "not muted", [MUTED_FOREVER] for no end.
     */
    var muteUntil: Long

    /** When the user has to unlock the app. */
    var lockWhen: LockWhen

    /**
     * The calu user password the user asked the app to remember; null for none, and if the
     * stored one cannot be decrypted.
     */
    var password: String?

    /** The size of the terminal's text in sp, one of [TERMINAL_TEXT_SIZES]. */
    var terminalTextSize: Int

    /** The ids of the steps on the connected server that get no notification any more. */
    var told: Set<Int>

    /** The fingerprint of the host key the user accepted for a server; null for none. */
    fun trustedHostKey(host: String, port: Int): String?

    /** Remember the host key the user accepted for a server; it replaces an earlier one. */
    fun trustHostKey(host: String, port: Int, fingerprint: String)
}

/**
 * Whether notifications are muted at a moment.
 *
 * @param muteUntil A value of [SettingsStore.muteUntil].
 * @param now Milliseconds since the epoch.
 */
fun isMuted(muteUntil: Long, now: Long): Boolean = muteUntil > now

/** Settings that live in memory only, for tests and previews. */
class MemorySettings(
    override var connection: ConnectionSettings = ConnectionSettings(),
    override var muteUntil: Long = 0,
    override var password: String? = null,
    override var lockWhen: LockWhen = LockWhen.EVERY_TIME,
    override var terminalTextSize: Int = TERMINAL_TEXT_SIZE,
) : SettingsStore {
    override var told: Set<Int> = emptySet()
        set(value) {
            field = value.toSet()
        }

    private val hostKeys = mutableMapOf<String, String>()

    override fun trustedHostKey(host: String, port: Int): String? = hostKeys["$host:$port"]

    override fun trustHostKey(host: String, port: Int, fingerprint: String) {
        hostKeys["$host:$port"] = fingerprint
    }
}

/** Encrypts a short secret so that only this app on this phone can read it again. */
interface SecretBox {
    /** Encrypt [plain]; the result is text that [open] reads. */
    fun seal(plain: String): String

    /**
     * Decrypt what [seal] returned.
     *
     * @return The secret, or null if [sealed] cannot be read (another key, damaged text).
     */
    fun open(sealed: String): String?
}

/**
 * A [SecretBox] on an AES-256-GCM key in the Android Keystore. The key cannot be exported
 * and only this app may use it; Android excludes it from backups.
 *
 * @param alias The Keystore alias of the key; it is created at the first [seal] or [open].
 */
class KeystoreSecretBox(private val alias: String = "calu-secrets") : SecretBox {
    private val store: KeyStore = KeyStore.getInstance(PROVIDER).apply { load(null) }

    override fun seal(plain: String): String {
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, key()) }
        val sealed = cipher.iv + cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
        return Base64.getEncoder().encodeToString(sealed)
    }

    override fun open(sealed: String): String? = try {
        val bytes = Base64.getDecoder().decode(sealed)
        val cipher = Cipher.getInstance(TRANSFORMATION).apply {
            init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(TAG_BITS, bytes, 0, IV_BYTES))
        }
        String(cipher.doFinal(bytes, IV_BYTES, bytes.size - IV_BYTES), Charsets.UTF_8)
    } catch (_: Exception) {
        null
    }

    /** The key under [alias]; created if the Keystore has none. */
    @Synchronized
    private fun key(): SecretKey {
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val spec = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build()
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, PROVIDER).run {
            init(spec)
            generateKey()
        }
    }

    private companion object {
        const val PROVIDER = "AndroidKeyStore"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val IV_BYTES = 12
        const val TAG_BITS = 128
    }
}

/**
 * The app's settings in its private preferences file. The remembered password is stored
 * encrypted by [box]; everything else (the server's address, the accepted host keys, the
 * mute) is no secret and stored as it is.
 *
 * @param context Any context of the app.
 * @param box Encrypts the remembered password.
 * @param name The name of the preferences file; tests use their own.
 */
class PrefsSettings(context: Context, private val box: SecretBox, name: String = "calu") : SettingsStore {
    private val prefs: SharedPreferences =
        context.applicationContext.getSharedPreferences(name, Context.MODE_PRIVATE)

    override var connection: ConnectionSettings
        get() = ConnectionSettings(
            host = prefs.getString("host", "") ?: "",
            port = prefs.getInt("port", 22),
            user = prefs.getString("user", "") ?: "",
            command = prefs.getString("command", "calu") ?: "calu",
            webPort = prefs.getInt("web_port", WEB_PORT),
        )
        set(value) {
            prefs.edit()
                .putString("host", value.host.trim())
                .putInt("port", value.port)
                .putString("user", value.user.trim())
                .putString("command", value.command.trim().ifEmpty { "calu" })
                .putInt("web_port", value.webPort)
                .apply()
        }

    override var muteUntil: Long
        get() = prefs.getLong("mute_until", 0)
        set(value) {
            prefs.edit().putLong("mute_until", value).apply()
        }

    override var lockWhen: LockWhen
        get() = prefs.getString("lock_when", null).let { kept -> LockWhen.entries.firstOrNull { it.name == kept } }
            ?: LockWhen.EVERY_TIME
        set(value) {
            prefs.edit().putString("lock_when", value.name).apply()
        }

    override var password: String?
        get() = prefs.getString("password", null)?.let(box::open)
        set(value) {
            val edit = prefs.edit()
            if (value == null) edit.remove("password") else edit.putString("password", box.seal(value))
            edit.apply()
        }

    override var terminalTextSize: Int
        get() = prefs.getInt("terminal_text_size", TERMINAL_TEXT_SIZE)
        set(value) {
            prefs.edit().putInt("terminal_text_size", value).apply()
        }

    override var told: Set<Int>
        get() = prefs.getStringSet("told", null).orEmpty().mapNotNull(String::toIntOrNull).toSet()
        set(value) {
            prefs.edit().putStringSet("told", value.map(Int::toString).toSet()).apply()
        }

    override fun trustedHostKey(host: String, port: Int): String? = prefs.getString("hostkey:$host:$port", null)

    override fun trustHostKey(host: String, port: Int, fingerprint: String) {
        prefs.edit().putString("hostkey:$host:$port", fingerprint).apply()
    }
}
