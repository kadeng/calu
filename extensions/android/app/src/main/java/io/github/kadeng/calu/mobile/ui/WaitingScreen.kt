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
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.mobile.herd.Escalation

/**
 * The steps that wait for a decision: the list, and the decision view of the one that was
 * tapped. The view closes when its step stops waiting, also after a decision made here: until
 * then it stays with the note, because the decision may not have reached the server.
 *
 * @param state The app's state.
 * @param now Milliseconds since the epoch, for the ages.
 * @param onResolve Decides a step: its id, the decision and the note.
 */
@Composable
fun WaitingScreen(state: AppState, now: Long, onResolve: (Int, Decision, String) -> Unit) {
    var selected by rememberSaveable { mutableStateOf<Int?>(null) }
    val open = state.waiting.firstOrNull { it.id == selected }
    // A step that no longer waits is forgotten, so that its view stays closed.
    LaunchedEffect(open == null) { if (open == null) selected = null }
    if (open != null) {
        BackHandler { selected = null }
        DecisionView(open, now, state.link is Link.Online && !state.busy, onBack = { selected = null }) { decision, note ->
            onResolve(open.id, decision, note)
        }
        return
    }
    if (state.waiting.isEmpty()) {
        Box(Modifier.fillMaxSize().testTag(Tags.WAITING_LIST), contentAlignment = Alignment.Center) {
            Text("Nothing waits for you.", style = MaterialTheme.typography.bodyLarge)
        }
        return
    }
    LazyColumn(
        Modifier.fillMaxSize().testTag(Tags.WAITING_LIST),
        contentPadding = PaddingValues(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        items(state.waiting, key = { it.id }) { escalation ->
            Card(
                Modifier
                    .fillMaxWidth()
                    .clickable { selected = escalation.id }
                    .testTag(Tags.escalation(escalation.id)),
            ) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            escalation.where,
                            style = MaterialTheme.typography.labelMedium,
                            maxLines = 1,
                            overflow = TextOverflow.StartEllipsis,
                            modifier = Modifier.weight(1f),
                        )
                        Text(age(escalation.createdAt, now), style = MaterialTheme.typography.labelMedium)
                    }
                    Text(
                        escalation.about,
                        fontFamily = FontFamily.Monospace,
                        style = MaterialTheme.typography.bodyMedium,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        escalation.reason,
                        style = MaterialTheme.typography.bodySmall,
                        maxLines = 3,
                        overflow = TextOverflow.Ellipsis,
                    )
                    if (escalation.unanswerable) {
                        Text(
                            "The session is gone.",
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.labelMedium,
                        )
                    }
                }
            }
        }
    }
}

/**
 * One step with everything calu recorded about it, a note, and the decision: "Deny" and
 * "Allow", or "Dismiss" alone for a step whose session is gone.
 *
 * @param escalation The step.
 * @param now Milliseconds since the epoch.
 * @param canDecide False disables the decision buttons: a request runs, or the app is not connected.
 * @param onBack Returns to the list.
 * @param onDecide Takes the decision and the note.
 */
@Composable
private fun DecisionView(
    escalation: Escalation,
    now: Long,
    canDecide: Boolean,
    onBack: () -> Unit,
    onDecide: (Decision, String) -> Unit,
) {
    var note by rememberSaveable(escalation.id) { mutableStateOf("") }
    Column(Modifier.fillMaxSize().imePadding()) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = onBack, modifier = Modifier.testTag(Tags.BACK)) { Text("‹ Back") }
            Text(
                "${escalation.where} · ${age(escalation.createdAt, now)}",
                style = MaterialTheme.typography.labelMedium,
                maxLines = 1,
                overflow = TextOverflow.StartEllipsis,
                modifier = Modifier.weight(1f).padding(end = 12.dp),
            )
        }
        Column(
            Modifier
                .weight(1f)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text("Why calu asks", style = MaterialTheme.typography.titleSmall)
            SelectionContainer { Text(escalation.reason, style = MaterialTheme.typography.bodyMedium) }
            Text("The step", style = MaterialTheme.typography.titleSmall)
            SelectionContainer {
                Markdown(escalation.rendered.ifBlank { escalation.about }, Modifier.testTag(Tags.STEP))
            }
        }
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (escalation.unanswerable) {
                Text(
                    "The session of this step is gone, so a decision reaches nobody. " +
                        "Dismiss it to take it off the list.",
                    style = MaterialTheme.typography.bodySmall,
                )
                OutlinedButton(
                    onClick = { onDecide(Decision.CANCEL, note) },
                    enabled = canDecide,
                    modifier = Modifier.fillMaxWidth().testTag(Tags.DISMISS),
                ) { Text("Dismiss") }
            } else {
                OutlinedTextField(
                    note, { note = it },
                    label = { Text("Note for Claude (optional)") },
                    maxLines = 4,
                    modifier = Modifier.fillMaxWidth().testTag(Tags.NOTE),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    OutlinedButton(
                        onClick = { onDecide(Decision.DENY, note) },
                        enabled = canDecide,
                        modifier = Modifier.weight(1f).testTag(Tags.DENY),
                    ) { Text("Deny") }
                    Button(
                        onClick = { onDecide(Decision.ALLOW, note) },
                        enabled = canDecide,
                        modifier = Modifier.weight(1f).testTag(Tags.ALLOW),
                    ) { Text("Allow") }
                }
            }
        }
    }
}
