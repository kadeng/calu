package io.github.kadeng.calu.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Badge
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.HISTORY_FIRST
import io.github.kadeng.calu.mobile.app.HISTORY_MOST
import io.github.kadeng.calu.mobile.app.HistoryState
import io.github.kadeng.calu.mobile.herd.AgentChoice
import io.github.kadeng.calu.mobile.herd.SessionInfo
import kotlinx.coroutines.delay

/**
 * The sessions of every host, and a button for a new one on a server that can start it.
 *
 *     a session that runs on the app's server        tap -> the chat with it
 *     one that has ended, or whose process is gone   tap -> its recorded turns, with "Continue",
 *                                                    which continues the conversation in a chat
 *     a session of another host                      tap -> its recorded turns, nothing more
 *
 * @param state The app's state.
 * @param now Milliseconds since the epoch, for the ages.
 * @param onShowEnded Chooses whether the sessions that ended last are listed.
 * @param onOpen Opens the history of a session, asking for that many turns.
 * @param onClose Closes the history.
 * @param onChat Opens the chat with a session.
 * @param agentsIn Asks the server what a new session in a directory can run on; empty if there is
 *   nothing to choose from.
 * @param onStart Asks the server for a new session and opens the chat with it: the
 *   directory, the first message, which may be blank, and the chosen agent, or null for the default.
 */
@Composable
fun SessionsScreen(
    state: AppState,
    now: Long,
    onShowEnded: (Boolean) -> Unit,
    onOpen: (SessionInfo, Int) -> Unit,
    onClose: () -> Unit,
    onChat: (SessionInfo) -> Unit,
    agentsIn: suspend (String) -> List<AgentChoice>,
    onStart: (String, String, AgentChoice?) -> Unit,
) {
    val history = state.history
    if (history != null) {
        BackHandler(onBack = onClose)
        HistoryView(
            history,
            onBack = onClose,
            onMore = { onOpen(history.session, HISTORY_MOST) },
            // A session of another host cannot be continued through this server.
            onContinue = if (isOnServer(history.session, state.host)) {
                {
                    onClose()
                    onChat(history.session)
                }
            } else {
                null
            },
        )
        return
    }
    var asking by rememberSaveable { mutableStateOf(false) }
    if (asking) {
        NewSessionDialog(
            state.sessions,
            state.host,
            agentsIn,
            onStart = { directory, message, agent ->
                asking = false
                onStart(directory, message, agent)
            },
            onDismiss = { asking = false },
        )
    }
    Column(Modifier.fillMaxSize()) {
        // Only on a server whose calu starts a session where the app says.
        if (state.canStart) {
            Button(
                onClick = { asking = true },
                modifier = Modifier.fillMaxWidth().padding(start = 12.dp, end = 12.dp, top = 8.dp).testTag(Tags.NEW_SESSION),
            ) { Text("New session") }
        }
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
                        .clickable {
                            if (opensChat(session, state.host)) onChat(session) else onOpen(session, HISTORY_FIRST)
                        }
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

/** How long the directory has to stay unchanged before the dialog asks for its agents, in milliseconds. */
private const val TYPING_PAUSE_MS = 300L

/**
 * The dialog asks for the directory on the server where the agent works, for the coding agent with
 * its model, and for a first message. The directories of the server's listed sessions are
 * offered as chips; a tap on one fills the field. The dialog says so if a listed session runs in
 * the chosen directory, because the server ends that one by default.
 *
 *     the directory changes ──► pause ──► agentsIn(directory) ──► two or more: chips, the default chosen
 *                                                             └─► none or one: nothing to choose
 *
 * "Start" needs a directory, and waits until the agents for it are known, so that nobody gets the
 * default without having seen the choice. A chosen agent stays chosen if another directory offers it too.
 *
 * @param sessions The listed sessions.
 * @param host The name of the app's server in that list; "" if it is not known.
 * @param agentsIn As for [SessionsScreen].
 * @param onStart Takes the directory, the first message, which may be blank, and the chosen
 *   agent; null if there was nothing to choose from.
 * @param onDismiss Closes the dialog without a start.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun NewSessionDialog(
    sessions: List<SessionInfo>,
    host: String,
    agentsIn: suspend (String) -> List<AgentChoice>,
    onStart: (String, String, AgentChoice?) -> Unit,
    onDismiss: () -> Unit,
) {
    var directory by rememberSaveable { mutableStateOf("") }
    var message by rememberSaveable { mutableStateOf("") }
    var chosenKey by rememberSaveable { mutableStateOf("") }
    // The directory whose agents are known, and these agents.
    var offered by remember { mutableStateOf<Pair<String, List<AgentChoice>>?>(null) }
    LaunchedEffect(directory) {
        if (directory.isBlank()) return@LaunchedEffect
        delay(TYPING_PAUSE_MS)
        offered = directory to agentsIn(directory)
    }
    val agents = offered?.second.orEmpty().takeIf { it.size > 1 && directory.isNotBlank() }.orEmpty()
    val agent = agents.firstOrNull { it.key == chosenKey } ?: agents.firstOrNull()
    val known = knownDirectories(sessions, host)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("New session") },
        text = {
            // It scrolls: with the keyboard open the fields do not all fit a small screen.
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "The agent works in a directory on the server. It has to exist there, and the calu " +
                        "server has to serve it.",
                    style = MaterialTheme.typography.bodyMedium,
                )
                OutlinedTextField(
                    directory, { directory = it },
                    label = { Text("Directory") },
                    placeholder = { Text("~/work/project") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().testTag(Tags.NEW_DIRECTORY),
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    for (path in known) {
                        AssistChip(
                            onClick = { directory = path },
                            label = { Text(directoryLabel(path)) },
                            modifier = Modifier.testTag(Tags.directory(path)),
                        )
                    }
                }
                if (sessionRunsIn(sessions, host, directory)) {
                    Text(
                        "A session runs in this directory. By default the server ends it when a new " +
                            "one starts there.",
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.testTag(Tags.DIRECTORY_TAKEN),
                    )
                }
                if (agents.isNotEmpty()) {
                    Text("Agent and model", style = MaterialTheme.typography.labelLarge)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        for (choice in agents) {
                            FilterChip(
                                selected = choice == agent,
                                onClick = { chosenKey = choice.key },
                                label = { Text(agentLabel(choice)) },
                                modifier = Modifier.testTag(Tags.agent(choice.key)),
                            )
                        }
                    }
                }
                OutlinedTextField(
                    message, { message = it },
                    label = { Text("First message (optional)") },
                    maxLines = 5,
                    modifier = Modifier.fillMaxWidth().testTag(Tags.NEW_MESSAGE),
                )
            }
        },
        confirmButton = {
            TextButton(
                onClick = { onStart(directory, message, agent) },
                enabled = directory.isNotBlank() && offered?.first == directory,
                modifier = Modifier.testTag(Tags.CONFIRM),
            ) { Text("Start") }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, modifier = Modifier.testTag(Tags.CANCEL)) { Text("Cancel") }
        },
    )
}

/**
 * The status line of a session in the list: its coding agent if the server says it, its state, when
 * it started or ended, and a hint if its process seems gone.
 *
 * @param now Milliseconds since the epoch.
 */
fun sessionStatus(session: SessionInfo, now: Long): String {
    val agent = if (session.agent.isEmpty()) "" else "${session.agent} · "
    val ended = session.endedAt
    val time = if (ended != null) "ended ${age(ended, now)}" else "started ${age(session.startedAt, now)}"
    val gone = if (session.stale && ended == null) " · its process seems gone" else ""
    return "$agent${session.state} · $time$gone"
}

/**
 * The recorded turns of one session, oldest first, each as Markdown.
 *
 * @param history The session and its turns; null turns show a progress ring.
 * @param onBack Returns to the list.
 * @param onMore Asks for the most turns the server gives.
 * @param onContinue Opens the chat with the session, which asks the server to continue the
 *   conversation as a new session. Null shows no such button.
 */
@Composable
private fun HistoryView(history: HistoryState, onBack: () -> Unit, onMore: () -> Unit, onContinue: (() -> Unit)?) {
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
            if (onContinue != null) {
                TextButton(onClick = onContinue, modifier = Modifier.testTag(Tags.CONTINUE_CHAT)) { Text("Continue") }
            }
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
