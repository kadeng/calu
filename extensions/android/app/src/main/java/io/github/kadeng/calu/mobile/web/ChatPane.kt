package io.github.kadeng.calu.mobile.web

import io.github.kadeng.calu.mobile.herd.SessionInfo
import java.io.IOException
import java.net.URLEncoder

/** The page of the chat pane (`calu.web.pane.PANE_PATH`). It needs no login and holds no data. */
private const val PANE_PATH = "/pane"

/** The most bytes that are read of a status line. */
private const val STATUS_LIMIT = 256

/**
 * The path of the chat pane of `calu web` for a session of the app's server, as the link "chat" in the
 * web interface's session list has it.
 *
 * @param session The session as the list names it; its directory is where the pane works.
 * @param id The id of the session to attach. It differs from that of [session] after the server
 *   continued the conversation in a new one.
 */
fun chatPanePath(session: SessionInfo, id: String): String {
    val directory = URLEncoder.encode(session.where.substringAfter(':'), "UTF-8")
    return "$PANE_PATH#dir=$directory&session=$id"
}

/**
 * Ask `calu web` for the page of the chat pane. It blocks until there is an answer or none can come.
 *
 * @param dial Opens a connection to `calu web`.
 * @return True if it answers with that page; false if nothing listens, the SSH key may open no
 *   connection there, or what answers has no such page.
 */
fun servesChatPane(dial: () -> Tunnel): Boolean = try {
    dial().use { tunnel ->
        tunnel.output.write("GET $PANE_PATH HTTP/1.1\r\nHost: $WEB_HOST\r\nConnection: close\r\n\r\n".toByteArray())
        tunnel.output.flush()
        val line = StringBuilder()
        while (line.length < STATUS_LIMIT) {
            val byte = tunnel.input.read()
            if (byte < 0 || byte == '\n'.code) break
            line.append(byte.toChar())
        }
        Regex("HTTP/1\\.[01] 200\\b.*").matches(line.trim())
    }
} catch (_: IOException) {
    false
}
