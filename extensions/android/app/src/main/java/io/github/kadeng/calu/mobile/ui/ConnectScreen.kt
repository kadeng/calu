package io.github.kadeng.calu.mobile.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Controller
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.data.ConnectionSettings
import io.github.kadeng.calu.mobile.data.WEB_PORT

/**
 * Put a line on the system clipboard as plain text, labelled "calu public key". The app passes
 * its public key line.
 *
 * @param context The context whose clipboard service is used.
 * @param line The text to copy.
 */
fun copyKey(context: Context, line: String) {
    context.getSystemService(ClipboardManager::class.java)
        .setPrimaryClip(ClipData.newPlainText("calu public key", line))
}

/**
 * The card with the app's public key: the line for `authorized_keys`, its fingerprint,
 * "Copy" and "New key". "New key" asks before it replaces the key.
 *
 * @param state Holds the key line and its fingerprint.
 * @param onRegenerate Replaces the key.
 */
@Composable
fun KeyCard(state: AppState, onRegenerate: () -> Unit) {
    val context = LocalContext.current
    var asking by rememberSaveable { mutableStateOf(false) }
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("This app's SSH key", style = MaterialTheme.typography.titleSmall)
            Text(
                "Add this line to ~/.ssh/authorized_keys of your user on the server. " +
                    "The private key stays in this phone's key store and cannot be exported.",
                style = MaterialTheme.typography.bodySmall,
            )
            SelectionContainer {
                Text(
                    state.publicKey.ifEmpty { "…" },
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.testTag(Tags.PUBLIC_KEY),
                )
            }
            Text(state.keyFingerprint, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.labelSmall)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = { copyKey(context, state.publicKey) },
                    enabled = state.publicKey.isNotEmpty(),
                    modifier = Modifier.testTag(Tags.COPY_KEY),
                ) { Text("Copy") }
                OutlinedButton(onClick = { asking = true }, modifier = Modifier.testTag(Tags.REGENERATE_KEY)) {
                    Text("New key")
                }
            }
        }
    }
    if (asking) {
        AlertDialog(
            onDismissRequest = { asking = false },
            title = { Text("Create a new key?") },
            text = {
                Text(
                    "The present key is deleted and the connection ends. The app can log in again " +
                        "after you added the new public key on the server; remove the old line there.",
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        asking = false
                        onRegenerate()
                    },
                    modifier = Modifier.testTag(Tags.CONFIRM),
                ) { Text("New key") }
            },
            dismissButton = {
                TextButton(onClick = { asking = false }, modifier = Modifier.testTag(Tags.CANCEL)) { Text("Cancel") }
            },
        )
    }
}

/**
 * The first screen: the server to connect to, the state of the connection and the app's key.
 *
 * @param state The app's state.
 * @param controller Connects, and stores the server.
 */
@Composable
fun ConnectScreen(state: AppState, controller: Controller) {
    val saved = controller.settings.connection
    var host by rememberSaveable { mutableStateOf(saved.host) }
    var port by rememberSaveable { mutableStateOf(saved.port.toString()) }
    var user by rememberSaveable { mutableStateOf(saved.user) }
    var command by rememberSaveable { mutableStateOf(saved.command) }
    var webPort by rememberSaveable { mutableStateOf(saved.webPort.toString()) }
    val entered = ConnectionSettings(
        host = host.trim(),
        port = port.toIntOrNull() ?: 0,
        user = user.trim(),
        command = command.trim().ifEmpty { "calu" },
        webPort = if (webPort.isEmpty()) WEB_PORT else webPort.toIntOrNull() ?: 0,
    )
    val connecting = state.link is Link.Connecting
    val plain = KeyboardOptions(capitalization = KeyboardCapitalization.None, autoCorrectEnabled = false)

    Surface(Modifier.fillMaxSize()) {
        Column(
            Modifier
                .safeDrawingPadding()
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text("calu", style = MaterialTheme.typography.headlineMedium)
            Text(
                "Connect to a server that runs calu. The app logs in through SSH with its own key " +
                    "and talks to calu there.",
                style = MaterialTheme.typography.bodyMedium,
            )
            OutlinedTextField(
                host, { host = it },
                label = { Text("Server") }, singleLine = true, keyboardOptions = plain,
                modifier = Modifier.fillMaxWidth().testTag(Tags.HOST),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    user, { user = it },
                    label = { Text("User") }, singleLine = true, keyboardOptions = plain,
                    modifier = Modifier.weight(2f).testTag(Tags.USER),
                )
                OutlinedTextField(
                    port, { port = it.filter(Char::isDigit).take(5) },
                    label = { Text("Port") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.weight(1f).testTag(Tags.PORT),
                )
            }
            OutlinedTextField(
                command, { command = it },
                label = { Text("calu command on the server") }, singleLine = true, keyboardOptions = plain,
                modifier = Modifier.fillMaxWidth().testTag(Tags.COMMAND),
            )
            OutlinedTextField(
                webPort, { webPort = it.filter(Char::isDigit).take(5) },
                label = { Text("Port of its web interface") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth().testTag(Tags.WEB_PORT),
            )
            Button(
                onClick = {
                    controller.settings.connection = entered
                    controller.connect()
                },
                enabled = entered.complete && !connecting,
                modifier = Modifier.fillMaxWidth().testTag(Tags.CONNECT),
            ) { Text(if (connecting) "Connecting…" else "Connect") }
            if (connecting) LinearProgressIndicator(Modifier.fillMaxWidth())
            (state.link as? Link.Failed)?.let { failed ->
                Text(
                    failed.message,
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.testTag(Tags.LINK_STATUS),
                )
            }
            KeyCard(state, controller::regenerateKey)
        }
    }
}
