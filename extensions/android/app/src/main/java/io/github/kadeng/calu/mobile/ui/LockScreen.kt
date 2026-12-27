package io.github.kadeng.calu.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.lock.LockState
import io.github.kadeng.calu.mobile.lock.LockWhen

/**
 * What the app shows while it is locked: that it is, why the last check failed, and "Unlock".
 *
 * @param failure What Android said about the last check; "" for nothing.
 * @param onUnlock Asks for Android's check.
 * @param onBack Leaves the app.
 */
@Composable
fun LockScreen(failure: String, onUnlock: () -> Unit, onBack: () -> Unit) {
    BackHandler(onBack = onBack)
    CaluTheme {
        Surface(Modifier.fillMaxSize()) {
            Column(
                Modifier.safeDrawingPadding().verticalScroll(rememberScrollState()).padding(24.dp).testTag(Tags.LOCK_SCREEN),
                verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("calu is locked", style = MaterialTheme.typography.headlineSmall)
                if (failure.isNotEmpty()) {
                    Text(failure, color = MaterialTheme.colorScheme.error, textAlign = TextAlign.Center)
                }
                Button(onClick = onUnlock, modifier = Modifier.testTag(Tags.UNLOCK)) { Text("Unlock") }
            }
        }
    }
}

/** What the settings say about each choice: its name and what it means. */
private val LOCK_CHOICES = mapOf(
    LockWhen.EVERY_TIME to ("Every time it is opened" to "Also when you come back from another app or from the lock screen."),
    LockWhen.ONCE to (
        "Once after it starts" to
            "The app keeps running in the background, so this can be days."
        ),
    LockWhen.NEVER to ("Never" to "Whoever holds the unlocked phone can use the app."),
)

/**
 * The part of the settings with the lock of the app.
 *
 * @param lock The present choice, and whether the phone has a screen lock.
 * @param onChoose Takes another choice.
 * @param onSetUp Opens Android's page for setting up a screen lock.
 */
@Composable
fun LockCard(lock: LockState, onChoose: (LockWhen) -> Unit, onSetUp: () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Unlock the app", style = MaterialTheme.typography.titleSmall)
            Text(
                "With what unlocks this phone: fingerprint, face, PIN, pattern or password.",
                style = MaterialTheme.typography.bodySmall,
            )
            if (!lock.canAsk) {
                Text(
                    "This has no effect now: the phone has no screen lock, so Android has nothing to ask for.",
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.testTag(Tags.NO_SCREEN_LOCK),
                )
                OutlinedButton(onClick = onSetUp) { Text("Set up a screen lock") }
            }
            Column(Modifier.selectableGroup()) {
                for ((choice, texts) in LOCK_CHOICES) {
                    Row(
                        Modifier
                            .fillMaxWidth()
                            .selectable(lock.choice == choice, role = Role.RadioButton) { onChoose(choice) }
                            .padding(vertical = 6.dp)
                            .testTag(Tags.lockWhen(choice.name)),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        RadioButton(lock.choice == choice, onClick = null)
                        Column {
                            Text(texts.first, style = MaterialTheme.typography.bodyMedium)
                            Text(texts.second, style = MaterialTheme.typography.bodySmall)
                        }
                    }
                }
            }
        }
    }
}
