package io.github.kadeng.calu.mobile

import android.graphics.Rect
import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.WebAccess
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.MemorySettings
import io.github.kadeng.calu.mobile.testing.FakeConnector
import io.github.kadeng.calu.mobile.testing.FakeHerd
import io.github.kadeng.calu.mobile.testing.FakeVault
import io.github.kadeng.calu.mobile.testing.FakeWeb
import io.github.kadeng.calu.mobile.testing.RecordingNotifier
import io.github.kadeng.calu.mobile.testing.session
import io.github.kadeng.calu.mobile.ui.CaluScreen
import io.github.kadeng.calu.mobile.ui.Tags
import io.github.kadeng.calu.mobile.ui.WebScreen
import io.github.kadeng.calu.mobile.web.LocalWebProxy
import io.github.kadeng.calu.mobile.web.keystoreWebIdentity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.net.URLDecoder
import java.security.KeyStore

private const val ALIAS = "calu-test-web"
private const val OTHER_ALIAS = "calu-test-web-other"

/**
 * The page measures an element half as high as the screen and reports whether it is taller than 100 pixels.
 * It stores a key and a cookie as a sign-in to `calu web` does, then sends a message on a WebSocket. It
 * reports the echo, with the key that was stored before, and the code the socket closed with. Each
 * report is a POST request.
 */
private val PAGE = """
    <!doctype html><title>fake</title><div id="tall" style="height: 50vh"></div><script>
    fetch("/tall", { method: "POST", body: document.getElementById("tall").offsetHeight > 100 });
    const said = localStorage.getItem("calu-key");
    localStorage.setItem("calu-key", "k1");
    document.cookie = "calu=c1; SameSite=Strict";
    const socket = new WebSocket("wss://" + location.host + "/ws", ["calu", "calu.key.k1"]);
    socket.onopen = () => socket.send("hello");
    socket.onmessage = (event) => fetch("/result", { method: "POST", body: said + " " + event.data });
    socket.onclose = (event) => fetch("/closed", { method: "POST", body: "code " + event.code });
    </script>
""".trimIndent()

/** The app's web view against its proxy, with the key in the Android Keystore and a scripted `calu web` behind it. */
@RunWith(AndroidJUnit4::class)
class WebInterfaceTest {
    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()

    /** Delete the tests' keys from the phone's key store. */
    @After
    fun removeTheTestKeys() {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        for (alias in listOf(ALIAS, OTHER_ALIAS)) if (store.containsAlias(alias)) store.deleteEntry(alias)
    }

    @Test
    fun aPageItsRequestsAndItsWebSocketGoThroughTheProxy() {
        val identity = keystoreWebIdentity(ALIAS)
        FakeWeb(PAGE).use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                var closed = 0
                compose.setContent { WebScreen(WebAccess(proxy.address, identity), onClose = { closed += 1 }) }
                val host = proxy.address.removePrefix("https://")

                val page = web.await("GET / ")
                assertEquals(host, page.headers["host"])
                assertNull(page.headers["cookie"])

                assertEquals("vh is a part of the screen's height", "true", web.await("POST /tall ").body)

                val socket = web.await("GET /ws ")
                assertEquals("http://$host", socket.headers["origin"])
                assertEquals("calu, calu.key.k1", socket.headers["sec-websocket-protocol"])
                assertTrue("calu=c1" in socket.headers["cookie"].orEmpty())

                val result = web.await("POST /result ")
                // "null": the storage was empty when the page was opened.
                assertEquals("null hello", result.body)
                assertEquals("http://$host", result.headers["origin"])

                compose.onNodeWithTag(Tags.BACK).performClick()
                compose.waitUntil(10_000) { closed == 1 }
            }
        }
    }

    @Test
    fun eachOpeningStartsSignedOut() {
        val identity = keystoreWebIdentity(ALIAS)
        FakeWeb(PAGE).use { web ->
            LocalWebProxy(identity, web::dial).use { first ->
                LocalWebProxy(identity, web::dial).use { second ->
                    var address by mutableStateOf<String?>(first.address)
                    // Gone without `onClose`, as after a disconnect: only the next opening can sign out.
                    compose.setContent { address?.let { key(it) { WebScreen(WebAccess(it, identity), onClose = {}) } } }
                    assertNull(web.await("GET / ").headers["cookie"])
                    web.await("POST /result ")
                    compose.runOnUiThread { address = null }
                    compose.waitForIdle()
                    web.requests.clear()

                    compose.runOnUiThread { address = second.address }
                    compose.waitForIdle()
                    assertNull("the cookie of the first opening is gone", web.await("GET / ").headers["cookie"])
                    assertEquals("null hello", web.await("POST /result ").body)
                }
            }
        }
    }

    @Test
    fun theWebViewSendsNothingToAProxyWithAnotherCertificate() {
        val identity = keystoreWebIdentity(ALIAS)
        val other = keystoreWebIdentity(OTHER_ALIAS)
        FakeWeb(PAGE).use { web ->
            LocalWebProxy(other, web::dial).use { proxy ->
                compose.setContent { WebScreen(WebAccess(proxy.address, identity), onClose = {}) }
                compose.waitForIdle()
                Thread.sleep(3_000)
                assertNull(web.requests.poll())
            }
        }
    }

    /** The password is sent as the sign-in page's form sends it, also to its `Origin` check. */
    @Test
    fun aKnownPasswordSignsInAndNamesThePageToGoOnTo() {
        val identity = keystoreWebIdentity(ALIAS)
        FakeWeb().use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                val access = WebAccess(proxy.address, identity, "/pane#dir=%2Fa+b&session=a", "p&\"ss'=<wörd> +%")
                compose.setContent { WebScreen(access, onClose = {}) }
                val signIn = web.await("POST /_login ")
                assertEquals(
                    "password=p%26%22ss%27%3D%3Cw%C3%B6rd%3E+%2B%25&onward=%2Fpane%23dir%3D%252Fa%2Bb%26session%3Da",
                    signIn.body,
                )
                assertEquals("application/x-www-form-urlencoded", signIn.headers["content-type"])
                assertEquals("http://" + proxy.address.removePrefix("https://"), signIn.headers["origin"])
            }
        }
    }

    @Test
    fun theSettingsOpenTheWebInterfaceAndBackReturnsToThem() {
        FakeWeb("<!doctype html><title>fake</title><p>hello</p>").use { web ->
            val herd = FakeHerd()
            val ports = mutableListOf<Int>()
            herd.web = { port ->
                synchronized(ports) { ports += port }
                web.dial()
            }
            val settings = MemorySettings(ConnectionSettings("buildbox", 22, "kai", webPort = 9001))
            settings.trustHostKey("buildbox", 22, "SHA256:serverkey")
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
            val controller = Controller(
                settings, FakeVault(), FakeConnector("SHA256:serverkey", herd), RecordingNotifier(), scope,
                webIdentity = { keystoreWebIdentity(ALIAS) },
            )
            compose.setContent { CaluScreen(controller) }
            compose.runOnUiThread { controller.connect() }
            compose.waitUntil(10_000) { controller.state.value.link is Link.Online }
            compose.onNodeWithTag(Tags.TAB_SETTINGS).performClick()
            compose.onNodeWithTag(Tags.OPEN_WEB).performScrollTo().performClick()
            compose.waitUntil(10_000) { controller.state.value.web != null }
            compose.onNodeWithTag(Tags.WEB).assertIsDisplayed()
            web.await("GET / ")
            assertEquals(setOf(9001), synchronized(ports) { ports.toSet() })

            compose.runOnUiThread { compose.activity.onBackPressedDispatcher.onBackPressed() }
            compose.waitUntil(10_000) { controller.state.value.web == null }
            compose.onNodeWithTag(Tags.OPEN_WEB).performScrollTo().assertIsDisplayed()
            compose.runOnUiThread { scope.cancel() }
        }
    }

    /**
     * A stand-in for `calu web` with a login: each page but the sign-in needs [signedIn], which the
     * password "secret" sets, unless [forgetful] is true.
     */
    private class LoginWeb(private val forgetful: Boolean = false) {
        @Volatile
        var signedIn = false

        /** Whether a sign-in gets an error of the server, as the app's proxy gives it without a connection. */
        @Volatile
        var failing = false

        val web = FakeWeb { request ->
            val sent = request.body.split("&").associate { it.substringBefore("=") to URLDecoder.decode(it.substringAfter("="), "UTF-8") }
            val path = request.line.split(" ")[1]
            if (path == "/_login" && failing) {
                "502 Bad Gateway" to "no connection"
            } else if (path == "/_login" && sent["password"] == "secret") {
                signedIn = !forgetful
                "200 OK" to "<!doctype html><script>location.replace('${sent["onward"]}')</script>"
            } else if (path == "/_login" || !signedIn) {
                val onward = sent["onward"] ?: path
                "401 Unauthorized" to "<!doctype html><title>sign in</title><form method=post action=/_login>" +
                    "<input name=onward value='$onward'><input name=password id=password></form>"
            } else {
                "200 OK" to "<!doctype html><title>page</title><a href='/rules' style='display: block; height: 100vh'>$path</a>"
            }
        }
    }

    /** Wait until the page at [path] is shown and loaded, and is not the sign-in page. */
    private fun awaitPage(path: String) =
        compose.waitForPage("document.title === 'page' && location.pathname === '$path' && document.readyState === 'complete'")

    /** Go to [path] as a link does: a page that leads on before it is loaded has no place in the history. */
    private fun follow(path: String) {
        inPage("setTimeout(() => { location.href = '$path' }, 100)")
    }

    @Test
    fun aRestartedServerIsSignedInToAgainOnThePageThatWasAskedFor() {
        val identity = keystoreWebIdentity(ALIAS)
        val server = LoginWeb()
        server.web.use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                var closed = 0
                compose.setContent { WebScreen(WebAccess(proxy.address, identity, password = "secret"), onClose = { closed += 1 }) }
                awaitPage("/")
                // `calu web` was started again and knows no login.
                server.signedIn = false
                web.requests.clear()
                follow("/rules?of=a%20b")
                awaitPage("/rules")
                assertEquals(1, web.requests.count { it.line.startsWith("POST /_login ") })

                // Back does not lead into the sign-in.
                pressBack()
                compose.waitUntil(10_000) { closed == 1 }
            }
        }
    }

    /**
     * The server forgets its sign-ins, and the next request of the page is answered with 401. The app
     * signs in again, a second request succeeds, and the text typed in the page is still there. The
     * test makes both requests; a page of `calu web` makes such requests by itself every few seconds.
     */
    @Test
    fun aRestartedServerIsSignedInToAgainBelowAPageThatKeepsItsText() {
        val identity = keystoreWebIdentity(ALIAS)
        val server = LoginWeb()
        server.web.use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                compose.setContent { WebScreen(WebAccess(proxy.address, identity, password = "secret"), onClose = {}) }
                awaitPage("/")
                inPage("document.body.innerHTML = '<textarea id=text>half a rule</textarea>'; 1")
                server.signedIn = false
                inPage("window.asked = 0; fetch('/api').then((answer) => { asked = answer.status }); 1")
                compose.waitForPage("window.asked === 401")
                compose.waitUntil(10_000) { server.signedIn }
                inPage("fetch('/api').then((answer) => { asked = answer.status }); 1")
                compose.waitForPage("window.asked === 200")
                assertEquals("\"half a rule\"", inPage("document.getElementById('text').value"))
            }
        }
    }

    @Test
    fun aSignInThatFailedForLackOfAConnectionIsTriedAgainLater() {
        val identity = keystoreWebIdentity(ALIAS)
        val server = LoginWeb()
        server.web.use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                compose.setContent { WebScreen(WebAccess(proxy.address, identity, password = "secret"), onClose = {}) }
                awaitPage("/")
                server.signedIn = false
                server.failing = true
                web.requests.clear()
                val ask = "setInterval(() => fetch('/api').then((answer) => { asked = answer.status }), 500); 1"
                inPage("window.asked = 0; $ask")
                compose.waitUntil(10_000) { web.requests.any { it.line.startsWith("POST /_login ") } }
                Thread.sleep(1_000)
                assertEquals("not in a loop", 1, web.requests.count { it.line.startsWith("POST /_login ") })

                server.failing = false
                compose.waitUntil(20_000) { server.signedIn }
                compose.waitForPage("window.asked === 200")
            }
        }
    }

    @Test
    fun aPageWithUnsavedTextAsksBeforeTheScreenIsLeft() {
        val identity = keystoreWebIdentity(ALIAS)
        val page = "<!doctype html><title>page</title><textarea id=text style='width: 100%; height: 100vh'></textarea><script>" +
            "addEventListener('beforeunload', (event) => { if (text.value) { event.preventDefault(); event.returnValue = '' } })</script>"
        FakeWeb(page).use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                var closed = 0
                compose.setContent { WebScreen(WebAccess(proxy.address, identity), onClose = { closed += 1 }) }
                awaitPage("/")
                // Tapped, because a page that nobody touched may not ask.
                val middle = compose.onNodeWithTag(Tags.WEB_VIEW).fetchSemanticsNode().boundsInWindow.center
                compose.waitUntil(10_000) {
                    // Until the web view has drawn the page it passes no tap on.
                    tap(middle.x.toInt(), middle.y.toInt())
                    Thread.sleep(500)
                    inPage("document.activeElement === text") == "true"
                }
                inPage("text.value = 'half a rule'")
                compose.onNodeWithTag(Tags.BACK).performClick()
                tapInDialog("Stay on this Page")
                assertEquals(0, closed)
                assertEquals("\"half a rule\"", inPage("text.value"))

                pressBack()
                tapInDialog("Leave this Page")
                compose.waitUntil(10_000) { closed == 1 }
            }
        }
    }

    /** Tap the screen as a finger does; the web view tells such a tap from one that a view hands it. */
    private fun tap(x: Int, y: Int) =
        InstrumentationRegistry.getInstrumentation().uiAutomation.executeShellCommand("input tap $x $y").close()

    /** Tap the button that says [text] in the web view's own dialog, once it is there. */
    private fun tapInDialog(text: String) {
        val automation = InstrumentationRegistry.getInstrumentation().uiAutomation
        fun button() = automation.rootInActiveWindow?.findAccessibilityNodeInfosByText(text)?.firstOrNull()
        compose.waitUntil(10_000) { button() != null }
        val at = Rect().also { button()!!.getBoundsInScreen(it) }
        tap(at.centerX(), at.centerY())
        compose.waitUntil(10_000) { button() == null }
    }

    @Test
    fun aLoginThatDoesNotHoldEndsAtTheSignInPage() {
        val identity = keystoreWebIdentity(ALIAS)
        LoginWeb(forgetful = true).web.use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                compose.setContent { WebScreen(WebAccess(proxy.address, identity, password = "secret"), onClose = {}) }
                web.await("POST /_login ")
                Thread.sleep(2_000)
                assertEquals(emptyList<String>(), web.requests.map { it.line }.filter { it.startsWith("POST") })
                compose.waitForPage("document.title === 'sign in'")
            }
        }
    }

    @Test
    fun backNeverLeadsToTheAnswerOfTheSignInForm() {
        val identity = keystoreWebIdentity(ALIAS)
        LoginWeb().web.use { web ->
            LocalWebProxy(identity, web::dial).use { proxy ->
                var closed = 0
                compose.setContent { WebScreen(WebAccess(proxy.address, identity), onClose = { closed += 1 }) }
                for (typed in listOf("guess", "secret")) {
                    compose.waitForPage("!!document.getElementById('password') && location.pathname === '${if (typed == "guess") "/" else "/_login"}'")
                    inPage("document.getElementById('password').value = '$typed'; setTimeout(() => document.forms[0].submit(), 100)")
                }
                awaitPage("/")
                // Tapped, because a web view goes back over pages that nobody touched.
                compose.onNodeWithTag(Tags.WEB_VIEW).performClick()
                awaitPage("/rules")
                pressBack()
                awaitPage("/")
                assertEquals(0, closed)
                pressBack()
                compose.waitUntil(10_000) { closed == 1 }
            }
        }
    }

    /**
     * A chat opens as the chat pane. The review of the changes lies over it and leaves its page as it
     * was. The app's bar follows the session the pane attaches. The next pane gets the state that the
     * last one saved. This server has no password, so no sign-in comes before the page.
     */
    @Test
    fun aChatIsItsPaneWithTheChangesOverItAndTheAppsOwnChatBelow() {
        FakeWeb("<!doctype html><title>fake</title><script>const kept = caluApp.kept()</script>").use { web ->
            val herd = FakeHerd().apply {
                allSessions += listOf(session("a", name = "First"), session("b", name = "Second"))
                this.web = { web.dial() }
            }
            val settings = MemorySettings(ConnectionSettings("buildbox", 22, "kai"))
            settings.trustHostKey("buildbox", 22, "SHA256:serverkey")
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
            val controller = Controller(
                settings, FakeVault(), FakeConnector("SHA256:serverkey", herd), RecordingNotifier(), scope,
                webIdentity = { keystoreWebIdentity(ALIAS) },
            )
            fun state() = controller.state.value
            compose.setContent { CaluScreen(controller) }
            compose.runOnUiThread { controller.connect() }
            compose.waitUntil(10_000) { state().link is Link.Online }
            compose.runOnUiThread { controller.openChat(session("a", name = "First")) }
            compose.waitUntil(10_000) { state().web != null }
            compose.onNodeWithText("First").assertIsDisplayed()
            compose.waitForPage("new URLSearchParams(location.hash.slice(1)).get('session') === 'a' && kept === ''")

            inPage("window.typed = 'half a thought'")
            compose.onNodeWithTag(Tags.OPEN_REVIEW).performClick()
            compose.onNodeWithTag(Tags.REVIEW).assertIsDisplayed()
            pressBack()
            compose.waitUntil(10_000) { state().review == null }
            assertEquals("the page was loaded anew", "\"half a thought\"", inPage("window.typed"))

            inPage("caluApp.attached('b', '/home/kai/project')")
            compose.waitUntil(10_000) { state().chat?.session?.id == "b" }
            compose.onNodeWithText("Second").assertIsDisplayed()
            assertEquals("the page was loaded anew", "\"half a thought\"", inPage("window.typed"))

            inPage("caluApp.keep('{\"draft\":1}')")
            compose.onNodeWithTag(Tags.PANE_MENU).performClick()
            compose.onNodeWithTag(Tags.OWN_CHAT).performClick()
            compose.waitUntil(10_000) { state().web == null }
            compose.onNodeWithTag(Tags.CHAT_INPUT).assertIsDisplayed()
            compose.onNodeWithTag(Tags.OPEN_PANE).performClick()
            compose.waitUntil(10_000) { state().web != null }
            compose.waitForPage("new URLSearchParams(location.hash.slice(1)).get('session') === 'b' && kept === '{\"draft\":1}'")

            // Back leaves the chat, not only its pane.
            pressBack()
            compose.waitUntil(10_000) { state().chat == null }
            assertNull(state().web)
            compose.onNodeWithTag(Tags.TAB_SESSIONS).assertIsDisplayed()
            compose.runOnUiThread { scope.cancel() }
        }
    }

    /** `calu web` starts to answer only after the chat was opened, so the user opens the pane. */
    @Test
    fun theAppsOwnChatHasItsUnsentTextAgainAfterThePane() {
        FakeWeb().use { web ->
            val herd = FakeHerd().apply { allSessions += session("a") }
            val settings = MemorySettings(ConnectionSettings("buildbox", 22, "kai"))
            settings.trustHostKey("buildbox", 22, "SHA256:serverkey")
            val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
            val controller = Controller(
                settings, FakeVault(), FakeConnector("SHA256:serverkey", herd), RecordingNotifier(), scope,
                webIdentity = { keystoreWebIdentity(ALIAS) },
            )
            compose.setContent { CaluScreen(controller) }
            compose.runOnUiThread { controller.connect() }
            compose.waitUntil(10_000) { controller.state.value.link is Link.Online }
            compose.runOnUiThread { controller.openChat(session("a")) }
            compose.type(compose.onNodeWithTag(Tags.CHAT_INPUT), "half a thought")
            herd.web = { web.dial() }
            compose.onNodeWithTag(Tags.OPEN_PANE).performClick()
            compose.waitUntil(10_000) { controller.state.value.web != null }
            compose.onNodeWithTag(Tags.WEB).assertIsDisplayed()
            // What follows the "#" stays in the web view.
            web.await("GET /pane ")
            compose.waitForPage("new URLSearchParams(location.hash.slice(1)).get('session') === 'a'")

            compose.onNodeWithTag(Tags.PANE_MENU).performClick()
            compose.onNodeWithTag(Tags.OWN_CHAT).performClick()
            compose.waitUntil(10_000) { controller.state.value.web == null }
            compose.onNodeWithTag(Tags.CHAT_INPUT).assertTextContains("half a thought")

            compose.runOnUiThread { scope.cancel() }
        }
    }
}
