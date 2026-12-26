package io.github.kadeng.calu.mobile.ui

import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.net.http.SslError
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.webkit.ClientCertRequest
import android.webkit.CookieManager
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.viewinterop.AndroidView
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.web.WebIdentity

/**
 * The server's web interface in a web view, under a bar with "Back to the app" and "Reload".
 *
 * Android's back goes back in the pages, and from the first page to the app. Each opening
 * starts signed out: the cookies and the storage of the app's web views are cleared before
 * the first page and when the screen is left.
 *
 * @param address The address of the app's proxy ([io.github.kadeng.calu.mobile.web.LocalWebProxy]).
 * @param identity The certificate the web view shows the proxy and accepts from it.
 * @param offline The line about a lost connection, shown above the page; empty while online.
 * @param onClose Called when the user leaves the web interface.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WebScreen(address: String, identity: WebIdentity, onClose: () -> Unit, offline: @Composable () -> Unit = {}) {
    // The page is loaded again after Android recreated the activity, e.g. on a rotation.
    var page by rememberSaveable(address) { mutableStateOf<String?>(null) }
    var view by remember { mutableStateOf<WebView?>(null) }
    var answer by remember { mutableStateOf<ValueCallback<Array<Uri>>?>(null) }
    val chooser = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        answer?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data))
        answer = null
    }
    val leave = {
        signOut {}
        onClose()
    }
    BackHandler { view?.takeIf { it.canGoBack() }?.goBack() ?: leave() }
    Scaffold(
        modifier = Modifier.testTag(Tags.WEB),
        topBar = {
            TopAppBar(
                navigationIcon = {
                    IconButton(onClick = leave, modifier = Modifier.testTag(Tags.BACK)) {
                        Icon(painterResource(R.drawable.ic_back), contentDescription = "Back to the app")
                    }
                },
                title = { Text("Web interface") },
                actions = { TextButton(onClick = { view?.reload() }) { Text("Reload") } },
            )
        },
    ) { inner ->
        Column(Modifier.fillMaxSize().padding(inner).imePadding()) {
            offline()
            AndroidView(
                factory = { context ->
                    webView(context, address, identity, onPage = { page = it }) { callback, intent ->
                        answer?.onReceiveValue(null)
                        answer = callback
                        try {
                            chooser.launch(intent)
                            true
                        } catch (_: ActivityNotFoundException) {
                            answer = null
                            false
                        }
                    }.also {
                        view = it
                        val shown = page
                        if (shown != null) {
                            it.loadUrl(shown)
                        } else {
                            it.clearCache(true)
                            // Not before the old sign-in is gone. The screen may have been left meanwhile.
                            signOut { if (view === it) it.loadUrl("$address/") }
                        }
                    }
                },
                onRelease = {
                    view = null
                    it.destroy()
                },
                modifier = Modifier.fillMaxSize(),
            )
        }
    }
}

/**
 * Forget the sign-in of the web interface: every cookie and all page storage of the app's web views.
 *
 * @param done Called on the main thread when the cookies are gone.
 */
private fun signOut(done: () -> Unit) {
    WebStorage.getInstance().deleteAllData()
    CookieManager.getInstance().removeAllCookies { done() }
}

/**
 * Build the web view of the web interface. It runs the pages' JavaScript, reads no files or
 * content of the phone, and shows only pages of [address]; a link to another site opens in
 * the phone's browser.
 *
 * @param onPage Called with the address of each page that is shown.
 * @param onChoose Called when a page asks for files, with the callback for the chosen ones and
 *   the intent that lets the user choose. It returns whether the question was asked.
 */
@SuppressLint("SetJavaScriptEnabled")
private fun webView(
    context: Context,
    address: String,
    identity: WebIdentity,
    onPage: (String) -> Unit,
    onChoose: (ValueCallback<Array<Uri>>, Intent) -> Boolean,
) = WebView(context).apply {
    // Without a size of its own the view "wraps its content", and a page's `vh` lengths are then 0.
    layoutParams = ViewGroup.LayoutParams(MATCH_PARENT, MATCH_PARENT)
    settings.javaScriptEnabled = true
    settings.domStorageEnabled = true
    settings.allowFileAccess = false
    settings.allowContentAccess = false
    webChromeClient = object : WebChromeClient() {
        override fun onShowFileChooser(
            view: WebView,
            callback: ValueCallback<Array<Uri>>,
            params: FileChooserParams,
        ) = onChoose(callback, params.createIntent())
    }
    webViewClient = object : WebViewClient() {
        override fun onReceivedClientCertRequest(view: WebView, request: ClientCertRequest) {
            if (address == "https://${request.host}:${request.port}") {
                request.proceed(identity.key, arrayOf(identity.certificate))
            } else {
                request.cancel()
            }
        }

        /** The proxy's certificate is self-signed, which is an error here; it has to be exactly the app's own. */
        @SuppressLint("WebViewClientOnReceivedSslError")
        override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
            val ours = Uri.parse(error.url).authority == Uri.parse(address).authority
            if (ours && identity.owns(error.certificate.x509Certificate)) handler.proceed() else handler.cancel()
        }

        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url
            if ("${url.scheme}://${url.authority}" == address) return false
            if (url.scheme == "https" || url.scheme == "http") {
                try {
                    context.startActivity(Intent(Intent.ACTION_VIEW, url).addCategory(Intent.CATEGORY_BROWSABLE))
                } catch (_: ActivityNotFoundException) {
                    // The phone has no browser; the page stays.
                }
            }
            return true
        }

        override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
            if (url.startsWith("$address/")) onPage(url)
        }
    }
}
