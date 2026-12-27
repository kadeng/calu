package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.data.MUTED_FOREVER

private const val HOUR_MS = 3_600_000L

/** The page of the web interface with the command checker's instructions; its bar leads to the other checkers. */
private const val CHECKER_INSTRUCTIONS = "/settings#checker-command"

/**
 * The settings: the mute of the notifications, the connection with "Disconnect", the
 * remembered password, the way to the server's web interface and the app's key.
 *
 * @param state The app's state.
 * @param controller Applies the changes.
 * @param now Milliseconds since the epoch.
 * @param notificationsAllowed False if Android does not let the app post notifications.
 * @param onAllowNotifications Asks Android for that permission, or opens the app's notification
 *   settings where Android has no such permission (Android 12).
 * @param lock Draws the card with the lock of the app ([LockCard]).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SettingsScreen(
    state: AppState,
    controller: Controller,
    now: Long,
    notificationsAllowed: Boolean,
    onAllowNotifications: () -> Unit,
    lock: @Composable () -> Unit,
) {
    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Notifications", style = MaterialTheme.typography.titleSmall)
                Text(
                    "The app notifies you about a step that waits for your decision while it is connected.",
                    style = MaterialTheme.typography.bodySmall,
                )
                Text(
                    muteText(state.muteUntil, now),
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.testTag(Tags.MUTE_STATE),
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { controller.mute(now + HOUR_MS) },
                        modifier = Modifier.testTag(Tags.MUTE_HOUR),
                    ) {
                        Text("Mute 1 h")
                    }
                    OutlinedButton(onClick = { controller.mute(now + 8 * HOUR_MS) }) { Text("Mute 8 h") }
                    OutlinedButton(
                        onClick = { controller.mute(MUTED_FOREVER) },
                        modifier = Modifier.testTag(Tags.MUTE_FOREVER),
                    ) { Text("Mute") }
                    OutlinedButton(
                        onClick = { controller.mute(0) },
                        enabled = state.muteUntil > now,
                        modifier = Modifier.testTag(Tags.UNMUTE),
                    ) { Text("Unmute") }
                }
                if (!notificationsAllowed) {
                    Text(
                        "Android does not let this app show notifications yet.",
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    OutlinedButton(onClick = onAllowNotifications) { Text("Allow notifications") }
                }
            }
        }
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                val server = controller.settings.connection
                Text("Connection", style = MaterialTheme.typography.titleSmall)
                Text("${server.user}@${server.host}:${server.port}", style = MaterialTheme.typography.bodyMedium)
                (state.link as? Link.Online)?.let {
                    Text("calu ${it.version} on the server", style = MaterialTheme.typography.bodySmall)
                }
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = controller::disconnect, modifier = Modifier.testTag(Tags.DISCONNECT)) {
                        Text("Disconnect")
                    }
                    if (state.passwordRemembered) {
                        OutlinedButton(onClick = controller::forgetPassword) { Text("Forget the password") }
                    }
                }
            }
        }
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Web interface", style = MaterialTheme.typography.titleSmall)
                Text(
                    "All pages of calu web on the server, for what this app does not have: the settings, " +
                        "the rules, the checkers' instructions, the full history.",
                    style = MaterialTheme.typography.bodySmall,
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { controller.openWeb() },
                        enabled = state.link is Link.Online,
                        modifier = Modifier.testTag(Tags.OPEN_WEB),
                    ) { Text("Open") }
                    OutlinedButton(
                        onClick = { controller.openWeb(CHECKER_INSTRUCTIONS) },
                        enabled = state.link is Link.Online,
                        modifier = Modifier.testTag(Tags.OPEN_INSTRUCTIONS),
                    ) { Text("Checker instructions") }
                }
            }
        }
        lock()
        KeyCard(state, controller::regenerateKey)
    }
}
