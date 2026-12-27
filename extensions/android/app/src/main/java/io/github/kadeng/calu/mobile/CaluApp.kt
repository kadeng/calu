package io.github.kadeng.calu.mobile

import android.app.Application
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.Looper
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.SshConnector
import io.github.kadeng.calu.mobile.data.KeystoreSecretBox
import io.github.kadeng.calu.mobile.data.PrefsSettings
import io.github.kadeng.calu.mobile.notify.EscalationNotifier
import io.github.kadeng.calu.mobile.notify.createChannels
import io.github.kadeng.calu.mobile.ssh.AndroidKeyVault
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob

/**
 * The app's process owns the one [Controller]. The activity shows it, and the watch service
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

    private val own: Controller by lazy {
        val vault = AndroidKeyVault()
        Controller(
            settings = PrefsSettings(this, KeystoreSecretBox()),
            vault = vault,
            connector = SshConnector(vault),
            notifier = EscalationNotifier(this),
            scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate),
        )
    }

    override fun onCreate() {
        super.onCreate()
        createChannels(this)
        val networks = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) = controller.networkAvailable()
        }
        getSystemService(ConnectivityManager::class.java)
            .registerDefaultNetworkCallback(networks, Handler(Looper.getMainLooper()))
    }
}
