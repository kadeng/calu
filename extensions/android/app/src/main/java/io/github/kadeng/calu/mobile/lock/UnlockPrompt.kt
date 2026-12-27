package io.github.kadeng.calu.mobile.lock

import android.app.KeyguardManager
import android.content.Context
import android.hardware.biometrics.BiometricManager.Authenticators.BIOMETRIC_WEAK
import android.hardware.biometrics.BiometricManager.Authenticators.DEVICE_CREDENTIAL
import android.hardware.biometrics.BiometricPrompt
import android.os.CancellationSignal

/** Android's own check of who holds the phone; tests script one. */
interface UnlockPrompt {
    /** Whether the phone has a screen lock, and so something to ask for. */
    fun canAsk(): Boolean

    /**
     * Ask for the fingerprint, the face, or the PIN, pattern or password of the phone.
     *
     * @param context The activity on screen.
     * @param title What the check is for.
     * @param cancel Takes the question off the screen.
     * @param onResult Called on the main thread once: true if the user passed. False comes with what
     *   Android says about a failure, e.g. too many tries; "" if the user or the system took the
     *   question away.
     */
    fun ask(context: Context, title: String, cancel: CancellationSignal, onResult: (Boolean, String) -> Unit)
}

/** [UnlockPrompt] with the framework's [BiometricPrompt]. The app sees and stores nothing of what is entered. */
class SystemUnlockPrompt(context: Context) : UnlockPrompt {
    private val keyguard = context.getSystemService(KeyguardManager::class.java)

    override fun canAsk(): Boolean = keyguard.isDeviceSecure

    override fun ask(context: Context, title: String, cancel: CancellationSignal, onResult: (Boolean, String) -> Unit) {
        val answer = object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) = onResult(true, "")

            override fun onAuthenticationError(code: Int, message: CharSequence) {
                val takenAway = code == BiometricPrompt.BIOMETRIC_ERROR_USER_CANCELED ||
                    code == BiometricPrompt.BIOMETRIC_ERROR_CANCELED
                onResult(false, if (takenAway) "" else message.toString())
            }
        }
        BiometricPrompt.Builder(context)
            .setTitle(title)
            .setAllowedAuthenticators(BIOMETRIC_WEAK or DEVICE_CREDENTIAL)
            .build()
            .authenticate(cancel, context.mainExecutor, answer)
    }
}
