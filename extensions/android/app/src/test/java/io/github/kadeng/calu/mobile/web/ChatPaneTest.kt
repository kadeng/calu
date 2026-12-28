package io.github.kadeng.calu.mobile.web

import io.github.kadeng.calu.mobile.testing.FakeWeb
import io.github.kadeng.calu.mobile.testing.session
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException

class ChatPaneTest {
    @Test
    fun theChatPaneIsOpenedWithTheSessionsDirectoryAndTheIdItHasNow() {
        val session = session("a", where = "buildbox:/home/kai/api")
        assertEquals("/pane#dir=%2Fhome%2Fkai%2Fapi&session=a", chatPanePath(session, "a"))
        // Continued by the server: the entry keeps the old id, the pane needs the new one.
        assertEquals("/pane#dir=%2Fhome%2Fkai%2Fapi&session=b", chatPanePath(session, "b"))
        // What would end the parameter, or the host's part, stays in the directory.
        val odd = session("a", where = "buildbox:/srv/a b+&#:ä")
        assertEquals("/pane#dir=%2Fsrv%2Fa+b%2B%26%23%3A%C3%A4&session=a", chatPanePath(odd, "a"))
        // A session started here, on a server that does not say its name.
        assertEquals("/pane#dir=%7E%2Fapi&session=a", chatPanePath(session("", where = "~/api"), "a"))
    }

    @Test
    fun onlyAnAnswerWithThePageCountsAsAChatPane() {
        FakeWeb().use { web ->
            assertTrue(servesChatPane(web::dial))
            assertEquals(WEB_HOST, web.await("GET /pane ").headers["host"])
        }
        // An older `calu web` has no such page, and a stopped one no port.
        FakeWeb(reply = { "404 Not Found" to "200 OK" }).use { assertFalse(servesChatPane(it::dial)) }
        assertFalse(servesChatPane { throw IOException("connection refused") })
        // Another service on that port.
        for (greeting in listOf("SSH-2.0-OpenSSH_9.6\r\n", "", "HTTP/1.1 2000 No\r\n", "x".repeat(100_000))) {
            assertFalse(greeting.take(20), servesChatPane { tunnel(greeting) })
        }
    }

    /** A connection to a server that says [greeting] and closes. */
    private fun tunnel(greeting: String) = object : Tunnel {
        override val input = ByteArrayInputStream(greeting.toByteArray())
        override val output = ByteArrayOutputStream()
        override fun close() = Unit
    }
}
