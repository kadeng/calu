package io.github.kadeng.calu.mobile

import androidx.activity.ComponentActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertTextContains
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createAndroidComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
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
import java.security.KeyStore

private const val ALIAS = "calu-test-web"
private const val OTHER_ALIAS = "calu-test-web-other"

/** The page measures an element half as high as the screen. It signs in as `calu web` does, then sends a form's POST and a message on a WebSocket, and reports the echo. */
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
                compose.waitForIdle()
                assertEquals(1, closed)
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
                val access = WebAccess(proxy.address, identity, "/sessions/a/live", "p&\"ss'=<wörd> +%")
                compose.setContent { WebScreen(access, onClose = {}) }
                val signIn = web.await("POST /_login ")
                assertEquals("password=p%26%22ss%27%3D%3Cw%C3%B6rd%3E+%2B%25&onward=%2Fsessions%2Fa%2Flive", signIn.body)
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

    /** The server asked for no password, so the page is opened directly. */
    @Test
    fun aChatOpensItsLiveViewAndHasItsUnsentTextAgainAfterwards() {
        FakeWeb().use { web ->
            val herd = FakeHerd().apply { allSessions += session("a"); this.web = { web.dial() } }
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
            compose.onNodeWithTag(Tags.CHAT_INPUT).performTextInput("half a thought")
            compose.onNodeWithTag(Tags.OPEN_LIVE).performClick()
            compose.waitUntil(10_000) { controller.state.value.web != null }
            compose.onNodeWithTag(Tags.WEB).assertIsDisplayed()
            web.await("GET /sessions/a/live ")

            compose.runOnUiThread { compose.activity.onBackPressedDispatcher.onBackPressed() }
            compose.waitUntil(10_000) { controller.state.value.web == null }
            compose.onNodeWithTag(Tags.CHAT_INPUT).assertTextContains("half a thought")

            // The text goes with the chat, as before.
            compose.runOnUiThread { controller.closeChat() }
            compose.waitForIdle()
            compose.runOnUiThread { controller.openChat(session("a")) }
            compose.onNodeWithTag(Tags.CHAT_INPUT).assert(!hasText("half a thought"))
            compose.runOnUiThread { scope.cancel() }
        }
    }
}
