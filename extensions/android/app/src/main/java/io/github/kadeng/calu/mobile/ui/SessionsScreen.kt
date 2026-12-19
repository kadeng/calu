package io.github.kadeng.calu.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Badge
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.HISTORY_FIRST
import io.github.kadeng.calu.mobile.app.HISTORY_MOST
import io.github.kadeng.calu.mobile.app.HistoryState
import io.github.kadeng.calu.mobile.herd.SessionInfo

/**
 * The sessions of every host. A tap on one that runs opens the chat with it. A tap on one
 * that has ended shows its recorded turns, with a button that continues the conversation in
 * a chat.
 *
 * @param state The app's state.
 * @param now Milliseconds since the epoch, for the ages.
 * @param onShowEnded Chooses whether the sessions that ended last are listed.
 * @param onOpen Opens the history of a session, asking for that many turns.
 * @param onClose Closes the history.
 * @param onChat Opens the chat with a session.
 */
@Composable
fun SessionsScreen(
    state: AppState,
    now: Long,
    onShowEnded: (Boolean) -> Unit,
    onOpen: (SessionInfo, Int) -> Unit,
    onClose: () -> Unit,
    onChat: (SessionInfo) -> Unit,
) {
    val history = state.history
    if (history != null) {
        BackHandler(onBack = onClose)
        HistoryView(
            history,
            onBack = onClose,
            onMore = { onOpen(history.session, HISTORY_MOST) },
            onContinue = {
                onClose()
                onChat(history.session)
            },
        )
        return
    }
    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("Also the sessions that ended last", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
            Switch(state.showEnded, onShowEnded, Modifier.testTag(Tags.SHOW_ENDED))
        }
        if (state.sessions.isEmpty()) {
            Box(Modifier.fillMaxSize().testTag(Tags.SESSION_LIST), contentAlignment = Alignment.Center) {
                Text("No session runs.", style = MaterialTheme.typography.bodyLarge)
            }
            return
        }
        LazyColumn(
            Modifier.fillMaxSize().testTag(Tags.SESSION_LIST),
            contentPadding = PaddingValues(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(state.sessions, key = { it.id }) { session ->
                Card(
                    Modifier
                        .fillMaxWidth()
                        .clickable { if (session.endedAt == null) onChat(session) else onOpen(session, HISTORY_FIRST) }
                        .testTag(Tags.session(session.id)),
                ) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text(
                                sessionTitle(session),
                                style = MaterialTheme.typography.titleSmall,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            if (session.openEscalations > 0) Badge { Text(session.openEscalations.toString()) }
                        }
                        Text(
                            session.where,
                            style = MaterialTheme.typography.bodySmall,
                            maxLines = 1,
                            overflow = TextOverflow.StartEllipsis,
                        )
                        Text(sessionStatus(session, now), style = MaterialTheme.typography.labelMedium)
                    }
                }
            }
        }
    }
}

/**
 * The status line of a session in the list: its state, when it started or ended, and a hint
 * if its process seems gone.
 *
 * @param now Milliseconds since the epoch.
 */
fun sessionStatus(session: SessionInfo, now: Long): String {
    val ended = session.endedAt
    val time = if (ended != null) "ended ${age(ended, now)}" else "started ${age(session.startedAt, now)}"
    val gone = if (session.stale && ended == null) " · its process seems gone" else ""
    return "${session.state} · $time$gone"
}

/**
 * The recorded turns of one session, oldest first, each as Markdown.
 *
 * @param history The session and its turns; null turns show a progress ring.
 * @param onBack Returns to the list.
 * @param onMore Asks for the most turns the server gives.
 * @param onContinue Opens the chat with the session, which asks the server to continue the
 *   conversation as a new session.
 */
@Composable
private fun HistoryView(history: HistoryState, onBack: () -> Unit, onMore: () -> Unit, onContinue: () -> Unit) {
    val turns = history.turns
    Column(Modifier.fillMaxSize()) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = onBack, modifier = Modifier.testTag(Tags.BACK)) { Text("‹ Back") }
            Text(
                sessionTitle(history.session),
                style = MaterialTheme.typography.titleSmall,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).padding(end = 12.dp),
            )
            TextButton(onClick = onContinue, modifier = Modifier.testTag(Tags.CONTINUE_CHAT)) { Text("Continue") }
        }
        if (turns == null) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
            return
        }
        if (turns.isEmpty()) {
            Box(Modifier.fillMaxSize().testTag(Tags.HISTORY), contentAlignment = Alignment.Center) {
                Text("Nothing is recorded for this session yet.", style = MaterialTheme.typography.bodyLarge)
            }
            return
        }
        SelectionContainer {
            LazyColumn(
                Modifier.fillMaxSize().testTag(Tags.HISTORY),
                contentPadding = PaddingValues(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (history.total > turns.size) {
                    item(key = "more") {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text(
                                "The newest ${turns.size} of ${history.total} turns.",
                                style = MaterialTheme.typography.labelMedium,
                            )
                            if (history.limit < HISTORY_MOST) {
                                OutlinedButton(onClick = onMore, modifier = Modifier.testTag(Tags.MORE_HISTORY)) {
                                    Text("Show up to $HISTORY_MOST")
                                }
                            }
                        }
                    }
                }
                // A turn's text begins with its own heading ("## Turn 4"), so none is added here.
                items(turns, key = { it.index }) { turn ->
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Markdown(turn.markdown)
                        HorizontalDivider()
                    }
                }
            }
        }
    }
}
