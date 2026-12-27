package io.github.kadeng.calu.mobile.ui

import android.content.ClipboardManager
import android.os.Build
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.foundation.LocalIndication
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imeAnimationTarget
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import io.github.kadeng.calu.mobile.data.SettingsStore
import io.github.kadeng.calu.mobile.data.TERMINAL_TEXT_SIZES
import io.github.kadeng.calu.mobile.terminal.ShellPhase
import io.github.kadeng.calu.mobile.terminal.TerminalKey
import io.github.kadeng.calu.mobile.terminal.TerminalSession
import kotlinx.coroutines.delay

/** How long a key is held before it repeats, and the time between two repetitions. */
private const val REPEAT_AFTER_MS = 400L
private const val REPEAT_EVERY_MS = 50L

/** The test tags of the Terminal tab's parts. */
object TerminalTags {
    const val DISPLAY = "terminal-display"
    const val STATUS = "terminal-status"
    const val NEW_SHELL = "terminal-new-shell"
    const val KEYS = "terminal-keys"

    /** The tag of the key labelled [label] above the soft keyboard. */
    fun key(label: String) = "terminal-key-$label"
}

/**
 * The Terminal tab: the login shell of the SSH user on the server. The first time it is opened on a
 * connection, the shell starts. It goes on while another screen is shown.
 *
 * Android's Back leaves the tab and sends nothing to the shell. Android takes no picture of the tab for
 * the list of recent apps, because it would store that.
 *
 * @param terminal The shell.
 * @param settings Keeps the size of the text.
 * @param online Whether the app is connected, so that a shell can start.
 * @param onBack Shows the first tab.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun TerminalTab(terminal: TerminalSession, settings: SettingsStore, online: Boolean, onBack: () -> Unit) {
    val state by terminal.state.collectAsStateWithLifecycle()
    var textSize by remember { mutableIntStateOf(settings.terminalTextSize) }
    val context = LocalContext.current
    val paste = {
        val copied = context.getSystemService(ClipboardManager::class.java).primaryClip
        if (copied != null && copied.itemCount > 0) terminal.paste(copied.getItemAt(0).coerceToText(context).toString())
    }
    BackHandler(onBack = onBack)
    LaunchedEffect(online) { if (online) terminal.open() }
    NoPictureInRecents()

    val phase = state.phase
    val typing = phase == ShellPhase.Starting || phase == ShellPhase.Running
    // The final place of the soft keyboard and not its way there: each step would be a new size for the program.
    Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.imeAnimationTarget)) {
        Box(Modifier.weight(1f).padding(horizontal = 4.dp)) {
            state.display?.Content(textSize, terminal.keys, typing, paste, Modifier.testTag(TerminalTags.DISPLAY))
        }
        when {
            phase == ShellPhase.Restricted -> RestrictedKey()
            typing -> KeyRow(terminal, paste) { change ->
                textSize = (textSize + change).coerceIn(TERMINAL_TEXT_SIZES)
                settings.terminalTextSize = textSize
            }
            else -> {
                val reason = (phase as? ShellPhase.Ended)?.reason ?: "The shell starts when the app is connected."
                NoShell(reason, online, terminal::start)
            }
        }
    }
    state.pasteAsked?.let { PasteQuestion(it, terminal::answerPaste) }
}

/** Keep Android from storing a picture of the app for the list of recent apps while this is shown; Android 12 cannot do that. */
@Composable
private fun NoPictureInRecents() {
    val activity = LocalActivity.current
    DisposableEffect(activity) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) activity?.setRecentsScreenshotEnabled(false)
        onDispose {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) activity?.setRecentsScreenshotEnabled(true)
        }
    }
}

/**
 * The line below the last screen that says why there is no shell.
 *
 * @param online Whether a new shell can start.
 * @param onStart Starts one.
 */
@Composable
private fun NoShell(reason: String, online: Boolean, onStart: () -> Unit) {
    Surface(color = MaterialTheme.colorScheme.secondaryContainer) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(reason, Modifier.weight(1f).testTag(TerminalTags.STATUS), style = MaterialTheme.typography.bodyMedium)
            Button(onStart, Modifier.testTag(TerminalTags.NEW_SHELL), enabled = online) { Text("New shell") }
        }
    }
}

/** What the tab says when the server gives the app's key no terminal: why, and how to change it. */
@Composable
private fun RestrictedKey() {
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("No terminal for this key", style = MaterialTheme.typography.titleMedium)
        Text(
            "The server restricts this app's key to calu. Its line in ~/.ssh/authorized_keys begins with " +
                "restrict or command=\"… calu ide\". This is the safer choice, and the rest of the app works with it.",
            Modifier.testTag(TerminalTags.STATUS),
        )
        Text(
            "For a terminal, replace that line on the server by the one this app shows under Settings, which has " +
                "nothing before ecdsa-sha2-nistp256. Then disconnect in Settings and connect again.",
        )
        Text(
            "Whoever holds the unlocked phone then has a full shell as your user on the server, outside calu's checks.",
        )
    }
}

/** The question before a text of several lines is pasted into a program that takes each line as typed. */
@Composable
private fun PasteQuestion(text: String, onAnswer: (Boolean) -> Unit) {
    val lines = text.trimEnd().lines().size
    AlertDialog(
        onDismissRequest = { onAnswer(false) },
        title = { Text(if (lines == 1) "Paste a line with its line break?" else "Paste $lines lines?") },
        text = { Text("The program in the terminal takes them as typed: a shell runs each line at once.") },
        confirmButton = {
            TextButton({ onAnswer(true) }, Modifier.testTag(Tags.CONFIRM)) { Text("Paste") }
        },
        dismissButton = {
            TextButton({ onAnswer(false) }, Modifier.testTag(Tags.CANCEL)) { Text("Cancel") }
        },
    )
}

/**
 * The row of keys that a phone's keyboard lacks, and the buttons for the clipboard and the size of the text.
 * It scrolls sideways where it does not fit.
 *
 * @param onTextSize Makes the text larger (1) or smaller (-1).
 */
@Composable
private fun KeyRow(terminal: TerminalSession, onPaste: () -> Unit, onTextSize: (Int) -> Unit) {
    val held by terminal.keys.held.collectAsStateWithLifecycle()
    Surface(color = MaterialTheme.colorScheme.surfaceContainerHigh) {
        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).testTag(TerminalTags.KEYS)) {
            KeyButton("Esc", "Escape") { terminal.press(TerminalKey.ESCAPE) }
            KeyButton("Tab", repeats = true) { terminal.press(TerminalKey.TAB) }
            KeyButton("Ctrl", "Control", held = held.ctrl, onPress = terminal.keys::toggleCtrl)
            KeyButton("Alt", held = held.alt, onPress = terminal.keys::toggleAlt)
            KeyButton("←", "Left", repeats = true) { terminal.press(TerminalKey.LEFT) }
            KeyButton("↑", "Up", repeats = true) { terminal.press(TerminalKey.UP) }
            KeyButton("↓", "Down", repeats = true) { terminal.press(TerminalKey.DOWN) }
            KeyButton("→", "Right", repeats = true) { terminal.press(TerminalKey.RIGHT) }
            KeyButton("Paste", onPress = onPaste)
            KeyButton("|", "Pipe") { terminal.type('|') }
            KeyButton("/", "Slash") { terminal.type('/') }
            KeyButton("-", "Minus") { terminal.type('-') }
            KeyButton("~", "Tilde") { terminal.type('~') }
            KeyButton("Home") { terminal.press(TerminalKey.HOME) }
            KeyButton("End") { terminal.press(TerminalKey.END) }
            KeyButton("PgUp", "Page up", repeats = true) { terminal.press(TerminalKey.PAGE_UP) }
            KeyButton("PgDn", "Page down", repeats = true) { terminal.press(TerminalKey.PAGE_DOWN) }
            KeyButton("A−", "Smaller text", repeats = true) { onTextSize(-1) }
            KeyButton("A+", "Larger text", repeats = true) { onTextSize(1) }
        }
    }
}

/**
 * One key of the row. It never takes the focus, so that the terminal keeps the keyboard.
 *
 * @param label What is written on it.
 * @param spoken What a screen reader says for it.
 * @param held For a key that stays held: whether it is; null for every other key.
 * @param repeats Whether the key is pressed again and again while the finger stays on it.
 */
@Composable
private fun KeyButton(
    label: String,
    spoken: String = label,
    held: Boolean? = null,
    repeats: Boolean = false,
    onPress: () -> Unit,
) {
    val touch = remember { MutableInteractionSource() }
    val pressed by touch.collectIsPressedAsState()
    val press by rememberUpdatedState(onPress)
    // The finger's release is a click, too. After repetitions it types nothing more.
    var repeated by remember { mutableStateOf(false) }
    LaunchedEffect(pressed) {
        if (!pressed) repeated = false
        if (!repeats || !pressed) return@LaunchedEffect
        delay(REPEAT_AFTER_MS)
        repeated = true
        while (true) {
            press()
            delay(REPEAT_EVERY_MS)
        }
    }
    Surface(
        color = if (held == true) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceContainerHigh,
        modifier = Modifier
            .focusProperties { canFocus = false }
            .clickable(touch, LocalIndication.current, role = Role.Button) { if (!repeated) press() }
            .semantics {
                contentDescription = spoken
                if (held != null) selected = held
            }
            .testTag(TerminalTags.key(label)),
    ) {
        Box(Modifier.widthIn(min = 48.dp).heightIn(min = 48.dp).padding(horizontal = 6.dp), Alignment.Center) {
            Text(label, maxLines = 1, style = MaterialTheme.typography.labelLarge)
        }
    }
}
