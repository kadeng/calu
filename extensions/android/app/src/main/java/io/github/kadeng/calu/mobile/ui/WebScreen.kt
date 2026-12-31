package io.github.kadeng.calu.mobile.ui

import android.annotation.SuppressLint
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.net.http.SslError
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.TextUtils
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.webkit.ClientCertRequest
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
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
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.viewinterop.AndroidView
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.PaneState
import io.github.kadeng.calu.mobile.app.WebAccess
import io.github.kadeng.calu.mobile.herd.SessionInfo
import io.github.kadeng.calu.mobile.web.WebIdentity

/** Where the sign-in page of `calu web` sends its form (`calu.web.app.LOGIN_PATH`). */
private const val LOGIN_PATH = "/_login"

/** A screen of fewer dp in height, such as a phone in landscape, has no room for the bar above an open keyboard. */
private const val LOW_SCREEN_DP = 480

private const val EMPTY_PAGE = "about:blank"

/** The icon every web view asks a server for. */
private const val ICON_PATH = "/favicon.ico"

/** The least time between two sign-ins the app makes by itself, in milliseconds. */
private const val SIGN_IN_AGAIN_MS = 10_000L

/** The name under which the chat pane finds [ChatPaneBridge] (`caluApp` in `extensions/vscode/pane/androidApp.ts`). */
private const val PANE_BRIDGE = "caluApp"

/**
 * The object the chat pane tells what it does. The web view calls its methods on a thread of its own.
 *
 * @param state Holds what the pane saved last.
 * @param onAttached Called on the main thread with the id and the directory of each session the pane
 *   has attached.
 */
class ChatPaneBridge(private val state: PaneState, private val onAttached: (String, String) -> Unit) {
    private val main = Handler(Looper.getMainLooper())

    /** The pane has attached the session with this id, which works in this directory. */
    @JavascriptInterface
    fun attached(session: String, directory: String) {
        main.post { onAttached(session, directory) }
    }

    /** Keep the pane's state, as JSON. */
    @JavascriptInterface
    fun keep(state: String) {
        this.state.json = state
    }

    /** The state kept last, or "". */
    @JavascriptInterface
    fun kept(): String = state.json
}

/**
 * What [WebScreen] needs to be the chat with a session.
 *
 * @property session The session, whose name and place the bar shows.
 * @property bridge The object the pane reports to.
 * @property messages Shows the app's one-off messages.
 * @property onChanges Opens the review of the session's changes; null if it cannot be opened now,
 *   and then the bar has no button for it.
 * @property onOwnChat Called when the user has left the pane for the app's own chat.
 */
class PaneChat(
    val session: SessionInfo,
    val bridge: ChatPaneBridge,
    val messages: SnackbarHostState,
    val onChanges: (() -> Unit)?,
    val onOwnChat: () -> Unit,
)

/**
 * The server's web interface in a web view, under a bar with "Back to the app" and "Reload". With [chat]
 * it is the chat pane of a session, and the bar belongs to that chat:
 *
 *     ┌──────────────────────────────┐
 *     │ ←  project      Changes   ⋮  │  the session, where it runs, the way to the review, and a
 *     ├──────────────────────────────┤  menu with "Reload" and "App's own chat"
 *     │ the chat pane of calu web    │
 *     └──────────────────────────────┘
 *
 * Android's back goes back in the pages, and from the first page to where the user came from. The
 * page that follows a sign-in is a first page: a web view cannot show the answer to a form again. A
 * page with unsaved text asks before it is left, also when the whole screen is.
 *
 * Each opening clears the cookies and the storage of the app's web views and signs in anew
 * ([openPage]). They are cleared, too, when the user leaves the screen. If the app closes the screen
 * itself, as after a disconnect, they stay until the next opening. A `calu web` that was started again knows no
 * sign-in any more. As soon as it says so, the screen signs in with the password of [access] in a second
 * web view, which is not shown. All web views of the app share the cookies and the storage, so the page
 * on screen goes on with what was typed in it. Without a password the sign-in is the user's.
 *
 * @param access The proxy's address and certificate, the first page and the password.
 * @param notices The lines above the page: about a lost connection, and about steps that wait.
 * @param chat Set while this is the chat pane of a session. The page gets [PaneChat.bridge] when the
 *   screen opens; another bridge in a later [PaneChat] has no effect.
 * @param onClose Called when the user leaves the web interface.
 */
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun WebScreen(access: WebAccess, onClose: () -> Unit, chat: PaneChat? = null, notices: @Composable () -> Unit = {}) {
    val address = access.address
    // The page is loaded again if Android made the activity anew all the same (see MainActivity).
    var page by rememberSaveable(address) { mutableStateOf<String?>(null) }
    var view by remember { mutableStateOf<WebView?>(null) }
    var answer by remember { mutableStateOf<ValueCallback<Array<Uri>>?>(null) }
    val chooser = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        answer?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data))
        answer = null
    }
    // An empty page is opened to leave: the page on screen can ask first, and stays if the user says so.
    // It holds what to call once the page is left.
    var leaving by remember { mutableStateOf<(() -> Unit)?>(null) }
    val leaveFor: (() -> Unit) -> Unit = { next ->
        if (page == null) {
            // Nothing was typed yet, and the first page may just be on its way over an empty one.
            signOut {}
            next()
        } else {
            leaving = next
            view?.loadUrl(EMPTY_PAGE)
        }
    }
    val leave = { leaveFor(onClose) }
    var signIn by remember { mutableStateOf<WebView?>(null) }
    var signedInAt by remember { mutableLongStateOf(-SIGN_IN_AGAIN_MS) }

    /**
     * Sign in again, and load the shown page again if [reload] is true. Nothing happens without a
     * password, while the last sign-in goes on or after it was refused, and within
     * [SIGN_IN_AGAIN_MS] after the last one, so that a login that does not hold is not asked for in a loop.
     * A sign-in that `calu web` did not answer is given up, and the next call begins another one.
     */
    fun signInAgain(context: Context, reload: Boolean) {
        val now = SystemClock.elapsedRealtime()
        // Before the first page the first sign-in is still on its way.
        if (page == null || access.password == null || signIn != null || now - signedInAt < SIGN_IN_AGAIN_MS) return
        signedInAt = now
        val giveUp = {
            // Not from within its own callback.
            signIn?.let { it.post { it.destroy() } }
            signIn = null
        }
        val hidden = webView(
            context, address, access.identity,
            onPage = {
                giveUp()
                if (reload) view?.reload()
            },
            onFailed = giveUp,
        )
        signIn = hidden
        hidden.openPage(access, "/")
    }
    BackHandler { view?.takeIf { it.canGoBack() }?.goBack() ?: leave() }
    Scaffold(
        modifier = Modifier.testTag(Tags.WEB),
        // In landscape the keyboard leaves so little room that the page gets all of it.
        topBar = {
            if (!WindowInsets.isImeVisible || LocalConfiguration.current.screenHeightDp >= LOW_SCREEN_DP) TopAppBar(
                navigationIcon = {
                    IconButton(onClick = leave, modifier = Modifier.testTag(Tags.BACK)) {
                        Icon(painterResource(R.drawable.ic_back), contentDescription = "Back to the app")
                    }
                },
                title = { if (chat == null) Text("Web interface") else SessionHeading(chat.session) },
                actions = {
                    if (chat == null) {
                        TextButton(onClick = { view?.reload() }) { Text("Reload") }
                    } else {
                        PaneActions(chat.onChanges, onReload = { view?.reload() }, onOwnChat = { leaveFor(chat.onOwnChat) })
                    }
                },
            )
        },
        snackbarHost = { chat?.let { SnackbarHost(it.messages) } },
    ) { inner ->
        Column(Modifier.fillMaxSize().padding(inner).consumeWindowInsets(inner).imePadding()) {
            notices()
            AndroidView(
                factory = { context ->
                    webView(
                        context, address, access.identity,
                        onPage = {
                            if (it != EMPTY_PAGE) {
                                page = it
                            } else {
                                leaving?.let { next ->
                                    signOut {}
                                    next()
                                }
                            }
                        },
                        onSignedOut = { signInAgain(context, reload = it) },
                    ) { callback, intent ->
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
                        // Before the first page: a page only sees what was added before it was loaded.
                        chat?.let { pane -> it.addJavascriptInterface(pane.bridge, PANE_BRIDGE) }
                        val shown = page
                        if (shown != null) {
                            it.loadUrl(shown)
                        } else {
                            it.clearCache(true)
                            // Not before the old sign-in is gone. The screen may have been left meanwhile.
                            signOut { if (view === it) it.openPage(access, access.path) }
                        }
                    }
                },
                onRelease = {
                    view = null
                    it.destroy()
                    signIn?.destroy()
                    signIn = null
                },
                modifier = Modifier.fillMaxSize().testTag(Tags.WEB_VIEW),
            )
        }
    }
}

/** The name of a session above the place where it runs, for the bar of a chat. */
@Composable
fun SessionHeading(session: SessionInfo) = Column {
    Text(
        sessionTitle(session),
        style = MaterialTheme.typography.titleMedium,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
    Text(
        session.where,
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        maxLines = 1,
        overflow = TextOverflow.StartEllipsis,
    )
}

/** The buttons at the end of the bar of the chat pane: "Changes", unless [onChanges] is null, and the menu. */
@Composable
private fun PaneActions(onChanges: (() -> Unit)?, onReload: () -> Unit, onOwnChat: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    if (onChanges != null) {
        TextButton(onClick = onChanges, modifier = Modifier.testTag(Tags.OPEN_REVIEW)) { Text("Changes") }
    }
    Box {
        IconButton(onClick = { open = true }, modifier = Modifier.testTag(Tags.PANE_MENU)) {
            Icon(painterResource(R.drawable.ic_more), contentDescription = "More")
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            DropdownMenuItem(
                text = { Text("Reload") },
                onClick = {
                    open = false
                    onReload()
                },
            )
            DropdownMenuItem(
                text = { Text("App's own chat") },
                onClick = {
                    open = false
                    onOwnChat()
                },
                modifier = Modifier.testTag(Tags.OWN_CHAT),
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
 * [WebView.postUrl] says `Origin: null`. The app's page has the origin of
 * [WebAccess.address] and counts as a part of the sign-in.
 */
private fun WebView.openPage(access: WebAccess, path: String) {
    val password = access.password ?: return loadUrl(access.address + path)
    val page = """
        <!doctype html><meta name="viewport" content="width=device-width"><title>calu web</title>
        <style>:root { color-scheme: light dark }</style>
        <form method="post" action="$LOGIN_PATH">
        <input type="hidden" name="password" value="${TextUtils.htmlEncode(password)}">
        <input type="hidden" name="onward" value="${TextUtils.htmlEncode(path)}">
        </form><script>document.forms[0].submit()</script>
    """.trimIndent()
    loadDataWithBaseURL(access.address + LOGIN_PATH, page, "text/html", "utf-8", null)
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
 * @param onPage Called with the address of each page of [address] that is shown, except the answer to a
 *   sign-in, and with [EMPTY_PAGE].
 * @param onSignedOut Called when `calu web` answers a page or a request of a page with "not signed in":
 *   true if its sign-in page stands in place of the page.
 * @param onFailed Called when a page could not be loaded: nothing answered, or the server reports an error of its own.
 * @param onChoose Called when a page asks for files, with the callback for the chosen ones and
 *   the intent that lets the user choose. It returns whether the question was asked.
 */
@SuppressLint("SetJavaScriptEnabled")
private fun webView(
    context: Context,
    address: String,
    identity: WebIdentity,
    onPage: (String) -> Unit,
    onSignedOut: (Boolean) -> Unit = {},
    onFailed: () -> Unit = {},
    onChoose: (ValueCallback<Array<Uri>>, Intent) -> Boolean = { _, _ -> false },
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
            // The answer to a refused password is that of a POST, and the user sees it. The icon is asked for
            // by the web view and not by the page; its answer can come after the sign-in it was too early for.
            if (response.statusCode == 401 && request.method == "GET" && request.url.path != ICON_PATH) {
                onSignedOut(request.isForMainFrame)
            }
            if (response.statusCode >= 500 && request.isForMainFrame) onFailed()
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) onFailed()
        }

        private var signingIn = false

        override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
            val before = signingIn
            signingIn = url == address + LOGIN_PATH
            if (before && !signingIn) view.clearHistory()
            if (url == EMPTY_PAGE || (url.startsWith("$address/") && !signingIn)) onPage(url)
        }
    }
}
