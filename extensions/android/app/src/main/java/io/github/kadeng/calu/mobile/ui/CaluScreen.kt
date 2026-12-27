package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.text.TextAutoSize
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.foundation.text.input.clearText
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Icon
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedSecureTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import kotlinx.coroutines.delay

/** The four parts of the app once it is connected. */
private enum class Tab(val label: String, val icon: Int, val tag: String) {
    WAITING("Waiting", R.drawable.ic_tab_waiting, Tags.TAB_WAITING),
    SESSIONS("Sessions", R.drawable.ic_tab_sessions, Tags.TAB_SESSIONS),
    TERMINAL("Terminal", R.drawable.ic_tab_terminal, Tags.TAB_TERMINAL),
    SETTINGS("Settings", R.drawable.ic_tab_settings, Tags.TAB_SETTINGS),
}

/**
 * The whole app: the connection screen until the first connection is online, then the three
 * tabs, the chat with a session while one is open, or the server's web interface. After a failure that needs the user,
 * the connection screen comes back. Above all of them, the questions of the connection (host
 * key, password).
 *
 * @param controller The app's state and actions.
 * @param notificationsAllowed False if Android does not let the app post notifications.
 * @param onAllowNotifications Asks Android for that permission, or opens the app's notification
 *   settings where Android has no such permission (Android 12).
 */
@Composable
fun CaluScreen(controller: Controller, notificationsAllowed: Boolean = true, onAllowNotifications: () -> Unit = {}) {
    val state by controller.state.collectAsStateWithLifecycle()
    CaluTheme {
        val chat = state.chat
        val review = state.review
        val web = state.web
        // The chosen tab is kept here, so that it is the same again after a chat was closed.
        var tab by rememberSaveable { mutableStateOf(Tab.WAITING) }
        // The review and the web interface cover the chat. Its unsent text and its place are there again after them.
        val covered = rememberSaveableStateHolder()
        val inChat = chat?.session?.id
        DisposableEffect(inChat) { onDispose { inChat?.let(covered::removeState) } }
        val messages = messagesOf(state, controller)
        when {
            !state.loaded -> Box(Modifier.fillMaxSize()) {
                ConnectScreen(state, controller)
                SnackbarHost(messages, Modifier.align(Alignment.BottomCenter).safeDrawingPadding())
            }
            web != null -> WebScreen(web, controller::closeWeb) {
                if (state.link !is Link.Online) OfflineLine(state.link, controller)
            }
            chat != null && review != null -> controller.review?.let {
                ReviewScreen(review, tickingNow(), state.link, messages, it, controller::closeReview) {
                    OfflineLine(state.link, controller)
                }
            }
            chat != null -> covered.SaveableStateProvider(chat.session.id) {
                ChatScreen(chat, state.link, messages, controller, state.canReview)
            }
            else -> MainScreen(state, controller, tab, { tab = it }, messages, notificationsAllowed, onAllowNotifications)
        }
        LinkQuestions(state.link, controller)
    }
}

/**
 * The place that shows the app's one-off messages. Each message of the state is shown for a
 * few seconds and then taken from the state (`controller.dismissMessage`). A newer message
 * replaces the one on screen.
 */
@Composable
private fun messagesOf(state: AppState, controller: Controller): SnackbarHostState {
    val messages = remember { SnackbarHostState() }
    LaunchedEffect(state.message) {
        state.message?.let {
            // In this order: the message is the effect's key, so taking it away ends the snackbar.
            messages.showSnackbar(neutraliseBidi(it))
            controller.dismissMessage()
        }
    }
    return messages
}

/**
 * What a screen reader says for a tab.
 *
 * @param label The tab's label.
 * @param waiting How many steps wait, for the tab that lists them; 0 for the other tabs.
 * @return The label, followed by the number of steps if any wait.
 */
fun tabDescription(label: String, waiting: Int): String = when (waiting) {
    0 -> label
    1 -> "$label, 1 step"
    else -> "$label, $waiting steps"
}

/** The current time in milliseconds since the epoch, read again every 30 seconds. */
@Composable
private fun tickingNow(): Long {
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(30_000)
            now = System.currentTimeMillis()
        }
    }
    return now
}

/**
 * The three tabs with their bar, the line about a connection that is not online, and the one-off
 * messages. Opening the Waiting or Sessions tab while online asks the server for fresh data
 * (`controller.refresh`).
 *
 * @param tab The tab that is shown.
 * @param onTab Takes the tab the user chose.
 * @param messages Shows the app's one-off messages.
 */
@Composable
private fun MainScreen(
    state: AppState,
    controller: Controller,
    tab: Tab,
    onTab: (Tab) -> Unit,
    messages: SnackbarHostState,
    notificationsAllowed: Boolean,
    onAllowNotifications: () -> Unit,
) {
    val now = tickingNow()
    Scaffold(
        snackbarHost = { SnackbarHost(messages) },
        bottomBar = {
            NavigationBar {
                for (entry in Tab.entries) {
                    NavigationBarItem(
                        selected = tab == entry,
                        onClick = {
                            onTab(entry)
                            val lists = entry == Tab.WAITING || entry == Tab.SESSIONS
                            if (lists && state.link is Link.Online) controller.refresh()
                        },
                        label = {
                            // A screen reader skips the badge on the icon, so the label says the number.
                            val count = if (entry == Tab.WAITING) state.waiting.size else 0
                            val spoken = tabDescription(entry.label, count)
                            // With a large font of the system a label is made smaller, not broken into two lines.
                            val size = LocalTextStyle.current.fontSize
                            Text(
                                entry.label,
                                Modifier.semantics { contentDescription = spoken },
                                maxLines = 1,
                                autoSize = TextAutoSize.StepBased(minFontSize = size * 0.4f, maxFontSize = size),
                            )
                        },
                        icon = {
                            BadgedBox(
                                badge = {
                                    if (entry == Tab.WAITING && state.waiting.isNotEmpty()) {
                                        Badge { Text(state.waiting.size.toString()) }
                                    }
                                },
                            ) { Icon(painterResource(entry.icon), contentDescription = null) }
                        },
                        modifier = Modifier.testTag(entry.tag),
                    )
                }
            }
        },
    ) { inner ->
        Column(Modifier.fillMaxSize().padding(inner).consumeWindowInsets(inner)) {
            if (state.link !is Link.Online) OfflineLine(state.link, controller)
            when (tab) {
                Tab.WAITING -> WaitingScreen(state, now, controller::resolve)
                Tab.SESSIONS -> SessionsScreen(
                    state,
                    now,
                    onShowEnded = controller::setShowEnded,
                    onOpen = controller::openHistory,
                    onClose = controller::closeHistory,
                    onChat = controller::openChat,
                    onStart = controller::startChat,
                )
                Tab.TERMINAL ->
                    TerminalTab(controller.terminal, controller.settings, state.link is Link.Online) { onTab(Tab.WAITING) }
                Tab.SETTINGS -> SettingsScreen(state, controller, now, notificationsAllowed, onAllowNotifications)
            }
        }
    }
}

/**
 * The line at the top of the tabs, the chat and the review while the connection is not online:
 * its state, and a "Connect now" button that connects again. The button is disabled while a
 * connection is being opened.
 */
@Composable
internal fun OfflineLine(link: Link, controller: Controller) {
    val text = when (link) {
        is Link.Failed -> if (link.retrying) "Connection lost, trying again. ${link.message}" else link.message
        Link.Connecting -> "Connecting…"
        is Link.Password -> "The server needs the calu password."
        is Link.HostKey -> "The server's host key has to be confirmed."
        else -> "Not connected."
    }
    Row(
        Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.errorContainer)
            .padding(start = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text,
            color = MaterialTheme.colorScheme.onErrorContainer,
            style = MaterialTheme.typography.bodySmall,
            maxLines = 3,
            modifier = Modifier.weight(1f).testTag(Tags.LINK_STATUS),
        )
        TextButton(onClick = controller::connect, enabled = link !is Link.Connecting) { Text("Connect now") }
    }
}

/**
 * The two questions a connection can ask: whether to trust the host key the server showed,
 * and the calu user password.
 */
@Composable
private fun LinkQuestions(link: Link, controller: Controller) {
    when (link) {
        is Link.HostKey -> AlertDialog(
            onDismissRequest = {},
            title = { Text(if (link.previous == null) "Trust this server?" else "The server's key changed") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        if (link.previous == null) {
                            "The app connects to this server for the first time. Compare the fingerprint of " +
                                "its host key with the one the server's administrator gave you."
                        } else {
                            "The server shows another host key than the one you accepted before. That happens " +
                                "after a reinstall of the server, and also when somebody intercepts the " +
                                "connection. Accept it only if you know why it changed."
                        },
                    )
                    SelectionContainer {
                        Text(
                            link.fingerprint,
                            fontFamily = FontFamily.Monospace,
                            modifier = Modifier.testTag(Tags.FINGERPRINT),
                        )
                    }
                    link.previous?.let { Text("Before: $it", style = MaterialTheme.typography.bodySmall) }
                }
            },
            confirmButton = {
                TextButton(onClick = controller::trustHostKey, modifier = Modifier.testTag(Tags.CONFIRM)) {
                    Text("Trust")
                }
            },
            dismissButton = {
                TextButton(onClick = controller::disconnect, modifier = Modifier.testTag(Tags.CANCEL)) {
                    Text("Cancel")
                }
            },
        )
        is Link.Password -> PasswordQuestion(link, controller)
        else -> Unit
    }
}

/**
 * The dialog that asks for the calu user password, with "Remember on this phone". Unlock
 * sends the password on the open connection. Without one, the controller connects again and
 * the typed password is dropped, so the person has to enter it again after that connection
 * asks for it.
 */
@Composable
private fun PasswordQuestion(link: Link.Password, controller: Controller) {
    // Not saved with the screen's state: the password is kept nowhere but in this field.
    val password = remember { TextFieldState() }
    var remember by rememberSaveable { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = {},
        title = { Text("calu password") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("The server needs your calu user password to open its database login.")
                OutlinedSecureTextField(
                    state = password,
                    label = { Text("Password") },
                    isError = link.wrong,
                    supportingText = { if (link.wrong) Text("The server did not accept this password.") },
                    modifier = Modifier.fillMaxWidth().testTag(Tags.PASSWORD),
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(remember, { remember = it }, Modifier.testTag(Tags.REMEMBER))
                    Text("Remember on this phone (stored encrypted)")
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = {
                    controller.submitPassword(password.text.toString(), remember)
                    password.clearText()
                },
                enabled = password.text.isNotEmpty(),
                modifier = Modifier.testTag(Tags.CONFIRM),
            ) { Text("Unlock") }
        },
        dismissButton = {
            TextButton(onClick = controller::disconnect, modifier = Modifier.testTag(Tags.CANCEL)) {
                Text("Cancel")
            }
        },
    )
}
