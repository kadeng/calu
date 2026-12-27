package io.github.kadeng.calu.mobile.ui

import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.net.http.SslError
import android.os.SystemClock
import android.text.TextUtils
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.webkit.ClientCertRequest
import android.webkit.CookieManager
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.consumeWindowInsets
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
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.viewinterop.AndroidView
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.WebAccess
import io.github.kadeng.calu.mobile.web.WebIdentity

/** Where the sign-in page of `calu web` sends its form (`calu.web.app.LOGIN_PATH`). */
private const val LOGIN_PATH = "/_login"

/** The least time between two sign-ins the app makes by itself, in milliseconds. */
private const val SIGN_IN_AGAIN_MS = 10_000L

/**
 * The server's web interface in a web view, under a bar with "Back to the app" and "Reload".
 *
 * Android's back goes back in the pages, and from the first page to where the user came from. The
 * page that follows a sign-in is a first page: a web view cannot show the answer to a form again. If `calu web` forgets the sign-in, because it was started again, the screen signs in again with
 * the password of [access] and goes on to the page that was asked for. It does that at most once in
 * [SIGN_IN_AGAIN_MS], so that a login that does not hold ends at the sign-in page. Each opening clears the cookies and the storage of the app's web views and signs in anew
 * ([openFirstPage]); leaving the screen clears them, too.
 *
 * @param access The proxy's address and certificate, the first page and the password.
 * @param notices The lines above the page: about a lost connection, and about steps that wait.
 * @param onClose Called when the user leaves the web interface.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun WebScreen(access: WebAccess, onClose: () -> Unit, notices: @Composable () -> Unit = {}) {
    val address = access.address
    // The page is loaded again if Android made the activity anew all the same (see MainActivity).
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
    var signedInAt by remember { mutableLongStateOf(-SIGN_IN_AGAIN_MS) }

    /** Sign in again and go on to [path]; without a password, or just after the last time, the sign-in page stays. */
    fun signInAgain(path: String) {
        val now = SystemClock.elapsedRealtime()
        if (access.password == null || now - signedInAt < SIGN_IN_AGAIN_MS) return
        signedInAt = now
        view?.let { it.post { it.openFirstPage(access, path) } }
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
        Column(Modifier.fillMaxSize().padding(inner).consumeWindowInsets(inner).imePadding()) {
            notices()
            AndroidView(
                factory = { context ->
                    webView(context, address, access.identity, onPage = { page = it }, onSignedOut = ::signInAgain) { callback, intent ->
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
                            signOut { if (view === it) it.openFirstPage(access, access.path) }
                        }
                    }
                },
                onRelease = {
                    view = null
                    it.destroy()
                },
                modifier = Modifier.fillMaxSize().testTag(Tags.WEB_VIEW),
            )
        }
    }
}

/**
 * Open the page of [access] at [path]. With a password the web view first gets a page of the app that sends
 * it as the sign-in page of `calu web` would. `calu web` answers with the login of this web view and
 * leads on to that page. If it refuses the password, or there is none, its own sign-in page asks
 * the user and leads on in the same way.
 *
 * A form is needed because `calu web` refuses a POST that none of its own pages sent, and the one of
 * [WebView.postUrl] says `Origin: null`. The app's page has the origin of [WebAccess.address].
 */
private fun WebView.openFirstPage(access: WebAccess, path: String) {
    val password = access.password ?: return loadUrl(access.address + path)
    val page = """
        <!doctype html><meta name="viewport" content="width=device-width"><title>calu web</title>
        <style>:root { color-scheme: light dark }</style>
        <form method="post" action="$LOGIN_PATH">
        <input type="hidden" name="password" value="${TextUtils.htmlEncode(password)}">
        <input type="hidden" name="onward" value="${TextUtils.htmlEncode(path)}">
        </form><script>document.forms[0].submit()</script>
    """.trimIndent()
    loadDataWithBaseURL(access.address + "/", page, "text/html", "utf-8", null)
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
 * @param onPage Called with the address of each page that is shown, except the answer to a sign-in.
 * @param onSignedOut Called with the path and query of a page that `calu web` answered with its sign-in page.
 * @param onChoose Called when a page asks for files, with the callback for the chosen ones and
 *   the intent that lets the user choose. It returns whether the question was asked.
 */
@SuppressLint("SetJavaScriptEnabled")
private fun webView(
    context: Context,
    address: String,
    identity: WebIdentity,
    onPage: (String) -> Unit,
    onSignedOut: (String) -> Unit,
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

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            // Status 401: the sign-in page in place of the page. The answer to a refused password is that of a POST.
            if (response.statusCode == 401 && request.isForMainFrame && request.method == "GET") {
                val url = request.url
                onSignedOut(url.encodedPath.orEmpty() + url.encodedQuery?.let { "?$it" }.orEmpty())
            }
        }

        private var signingIn = false

        override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
            val before = signingIn
            signingIn = url == address + LOGIN_PATH
            if (before && !signingIn) view.clearHistory()
            if (url.startsWith("$address/") && url != address + LOGIN_PATH) onPage(url)
        }
    }
}
