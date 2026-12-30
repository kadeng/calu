package io.github.kadeng.calu.mobile

import android.app.Application
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.SshConnector
import io.github.kadeng.calu.mobile.data.KeystoreSecretBox
import io.github.kadeng.calu.mobile.data.PrefsSettings
import io.github.kadeng.calu.mobile.lock.AppLock
import io.github.kadeng.calu.mobile.lock.LockWhen
import io.github.kadeng.calu.mobile.lock.SystemUnlockPrompt
import io.github.kadeng.calu.mobile.lock.UnlockPrompt
import io.github.kadeng.calu.mobile.notify.EscalationNotifier
import io.github.kadeng.calu.mobile.notify.PhoneSleep
import io.github.kadeng.calu.mobile.notify.createChannels
import io.github.kadeng.calu.mobile.ssh.AndroidKeyVault
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

/**
 * The app's process owns the one [Controller] and the one [AppLock]. The activity shows it, and the watch service
 * keeps it alive. When the process starts, it creates the app's notification channels
 * ([createChannels]). From then on it tells the controller when Android has a network again.
 */
class CaluApp : Application() {
    /**
     * The app's state and connection. Created at the first use; a test may set its own
     * before the activity starts.
     */
    val controller: Controller
        get() = replaced ?: own

    /** A controller that takes the place of the app's own, for UI tests; null for the app's own. */
    @Volatile
    var replaced: Controller? = null

    /** Android's check; a test may put a scripted one here before the activity starts. */
    lateinit var prompt: UnlockPrompt

    /** The app's lock. Created at the first use; a test may set its own before the activity starts. */
    val lock: AppLock
        get() = replacedLock ?: ownLock

    /** A lock that takes the place of the app's own, for UI tests; null for the app's own. */
    @Volatile
    var replacedLock: AppLock? = null

    private val settings by lazy { PrefsSettings(this, KeystoreSecretBox()) }

    private val ownLock by lazy { AppLock(settings, canAsk = { prompt.canAsk() }, now = SystemClock::elapsedRealtime) }

    private val own: Controller by lazy {
        val vault = AndroidKeyVault()
        Controller(
            settings = settings,
            vault = vault,
            connector = SshConnector(vault),
            notifier = EscalationNotifier(this) { lock.state.value.choice != LockWhen.NEVER },
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate),
            sleep = PhoneSleep(this),
        )
    }

    override fun onCreate() {
        super.onCreate()
        prompt = SystemUnlockPrompt(this)
        createChannels(this)
        val networks = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) = controller.networkAvailable()
        }
        getSystemService(ConnectivityManager::class.java)
            .registerDefaultNetworkCallback(networks, Handler(Looper.getMainLooper()))
    }
}
