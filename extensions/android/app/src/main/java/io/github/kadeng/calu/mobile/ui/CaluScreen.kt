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
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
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
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.app.OpenStep
import io.github.kadeng.calu.mobile.app.Tab
import io.github.kadeng.calu.mobile.chat.ChatPhase
import io.github.kadeng.calu.mobile.chat.sessionId
import kotlinx.coroutines.delay

/** How the bar at the lower edge shows a tab. */
private enum class TabButton(val tab: Tab, val label: String, val icon: Int, val tag: String) {
    WAITING(Tab.WAITING, "Waiting", R.drawable.ic_tab_waiting, Tags.TAB_WAITING),
    SESSIONS(Tab.SESSIONS, "Sessions", R.drawable.ic_tab_sessions, Tags.TAB_SESSIONS),
    TERMINAL(Tab.TERMINAL, "Terminal", R.drawable.ic_tab_terminal, Tags.TAB_TERMINAL),
    SETTINGS(Tab.SETTINGS, "Settings", R.drawable.ic_tab_settings, Tags.TAB_SETTINGS),
}

/**
 * The whole app: the connection screen until the first connection is online, then the four
 * tabs, the chat with a session while one is open, the review of its changes, the server's web
 * interface, or the view of one step. The chat is the chat pane of `calu web` or the app's own chat.
 * After a failure that needs the user, the connection screen comes back. Above all of them, the questions of the connection (host
 * key, password).
 *
 * @param controller The app's state and actions.
 * @param notificationsAllowed False if Android does not let the app post notifications.
 * @param onAllowNotifications Asks Android for that permission, or opens the app's notification
 *   settings where Android has no such permission (Android 12).
 * @param lock Draws the card of the settings with the lock of the app.
 */
@Composable
fun CaluScreen(
    controller: Controller,
    notificationsAllowed: Boolean = true,
    onAllowNotifications: () -> Unit = {},
    lock: @Composable () -> Unit = {},
) {
    val state by controller.state.collectAsStateWithLifecycle()
    CaluTheme {
        val chat = state.chat
        val review = state.review
        val web = state.web
        val step = state.step
        // What is covered by another screen has its place again after it.
        val covered = rememberSaveableStateHolder()
        val inChat = chat?.session?.id
        DisposableEffect(inChat) { onDispose { inChat?.let(covered::removeState) } }
        val reviewed = inChat?.takeIf { review != null }?.let { "review $it" }
        DisposableEffect(reviewed) { onDispose { reviewed?.let(covered::removeState) } }
        val messages = messagesOf(state, controller)
        val offline = @Composable { if (state.link !is Link.Online) OfflineLine(state.link, controller) }
        val notices = @Composable {
            offline()
            WaitingLine(state.waiting.size) { controller.openStep(state.waiting.first().id) }
        }
        val stepView = @Composable { open: OpenStep ->
            StepScreen(
                open,
                tickingNow(),
                canDecide = state.link is Link.Online && !state.busy,
                controller.drafts,
                messages,
                onBack = controller::closeStep,
                offline,
            ) { decision, note -> controller.resolve(open.escalation.id, decision, note) }
        }
        val reviewView = @Composable {
            if (chat != null && review != null) {
                controller.review?.let {
                    covered.SaveableStateProvider("review ${chat.session.id}") {
                        ReviewScreen(review, tickingNow(), messages, it, controller::closeReview, notices)
                    }
                }
            }
        }
        when {
            !state.loaded -> Box(Modifier.fillMaxSize()) {
                ConnectScreen(state, controller)
                SnackbarHost(messages, Modifier.align(Alignment.BottomCenter).safeDrawingPadding())
            }
            // The web view stays below a step and the review: it would lose its page and what was typed there.
            web != null -> Box {
                if (chat == null) {
                    WebScreen(web, controller::closeWeb, notices = notices)
                } else {
                    // The review needs the attached session: it reads that session's directory.
                    val canOpen = state.canReview && chat.phase == ChatPhase.Attached
                    val bridge = remember(web) { ChatPaneBridge(controller.drafts.pane, controller::paneAttached) }
                    WebScreen(
                        web,
                        onClose = controller::closeChat,
                        chat = PaneChat(
                            chat.session,
                            bridge,
                            messages,
                            onChanges = if (canOpen) controller::openReview else null,
                            onOwnChat = controller::closePane,
                        ),
                    ) {
                        offline()
                        // The pane shows the steps of its own session.
                        val others = state.waiting.filter { it.sessionId != chat.sessionId }
                        WaitingLine(others.size) { controller.openStep(others.first().id) }
                    }
                }
                if (step != null) stepView(step) else reviewView()
            }
            step != null -> stepView(step)
            chat != null && review != null -> reviewView()
            chat != null -> covered.SaveableStateProvider(chat.session.id) {
                ChatScreen(chat, state.link, messages, controller, state.canReview)
            }
            else -> covered.SaveableStateProvider("tabs") {
                MainScreen(state, controller, messages, notificationsAllowed, onAllowNotifications, lock)
            }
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
 * The four tabs with their bar, the line about a connection that is not online, and the one-off
 * messages.
 *
 * @param messages Shows the app's one-off messages.
 */
@Composable
private fun MainScreen(
    state: AppState,
    controller: Controller,
    messages: SnackbarHostState,
    notificationsAllowed: Boolean,
    onAllowNotifications: () -> Unit,
    lock: @Composable () -> Unit,
) {
    val now = tickingNow()
    Scaffold(
        snackbarHost = { SnackbarHost(messages) },
        bottomBar = {
            NavigationBar {
                for (entry in TabButton.entries) {
                    NavigationBarItem(
                        selected = state.tab == entry.tab,
                        onClick = { controller.showTab(entry.tab) },
                        label = {
                            // A screen reader skips the badge on the icon, so the label says the number.
                            val count = if (entry == TabButton.WAITING) state.waiting.size else 0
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
                                    if (entry == TabButton.WAITING && state.waiting.isNotEmpty()) {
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
            when (state.tab) {
                Tab.WAITING -> WaitingScreen(state, now, controller::openStep)
                Tab.SESSIONS -> SessionsScreen(
                    state,
                    now,
                    onShowEnded = controller::setShowEnded,
                    onOpen = controller::openHistory,
                    onClose = controller::closeHistory,
                    onChat = controller::openChat,
                    agentsIn = controller::agentsIn,
                    onStart = controller::startChat,
                )
                Tab.TERMINAL -> TerminalTab(controller.terminal, controller.settings, state.link is Link.Online) {
                    controller.showTab(Tab.WAITING)
                }
                Tab.SETTINGS -> SettingsScreen(state, controller, now, notificationsAllowed, onAllowNotifications, lock)
            }
        }
    }
}

/**
 * The line at the top of the review and the web interface that says how many steps wait, with
 * a button that shows the oldest. It is empty while none waits.
 *
 * @param count How many steps wait.
 * @param onShow Opens the oldest of them.
 */
@Composable
private fun WaitingLine(count: Int, onShow: () -> Unit) {
    if (count == 0) return
    Row(
        Modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.tertiaryContainer)
            .padding(start = 12.dp)
            .testTag(Tags.WAITING_LINE),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            if (count == 1) "1 step waits for you." else "$count steps wait for you.",
            color = MaterialTheme.colorScheme.onTertiaryContainer,
            style = MaterialTheme.typography.bodySmall,
            modifier = Modifier.weight(1f),
        )
        TextButton(onClick = onShow, modifier = Modifier.testTag(Tags.SHOW_WAITING)) { Text("Show") }
    }
}

/**
 * The line at the top of the tabs, the chat, the review and a step while the connection is not online:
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
 * asks for it. The keyboard is open from the start, and its done key does the same as Unlock.
 */
@Composable
private fun PasswordQuestion(link: Link.Password, controller: Controller) {
    // Not saved with the screen's state: the password is kept nowhere but in this field.
    val password = remember { TextFieldState() }
    var remember by rememberSaveable { mutableStateOf(false) }
    val field = remember { FocusRequester() }
    val submit = {
        controller.submitPassword(password.text.toString(), remember)
        password.clearText()
    }
    AlertDialog(
        onDismissRequest = {},
        title = { Text("calu password") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("The server needs your calu user password to open its database login.")
                // Here and not above: the field is there only once the dialog has its window.
                LaunchedEffect(Unit) { field.requestFocus() }
                OutlinedSecureTextField(
                    state = password,
                    label = { Text("Password") },
                    isError = link.wrong,
                    supportingText = { if (link.wrong) Text("The server did not accept this password.") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Done),
                    onKeyboardAction = { if (password.text.isNotEmpty()) submit() },
                    modifier = Modifier.fillMaxWidth().focusRequester(field).testTag(Tags.PASSWORD),
                )
                Row(
                    Modifier
                        .fillMaxWidth()
                        .toggleable(remember, role = Role.Checkbox) { remember = it }
                        .padding(vertical = 12.dp)
                        .testTag(Tags.REMEMBER),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Checkbox(remember, onCheckedChange = null)
                    Text("Remember on this phone (stored encrypted)")
                }
            }
        },
        confirmButton = {
            TextButton(
                onClick = submit,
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
