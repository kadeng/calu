package io.github.kadeng.calu.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.AppState
import io.github.kadeng.calu.mobile.app.Drafts
import io.github.kadeng.calu.mobile.app.OpenStep
import io.github.kadeng.calu.mobile.herd.Decision
import io.github.kadeng.calu.logic.neutraliseBidi

/**
 * The list of the steps that wait for a decision. A tap opens the view of one ([StepScreen]).
 *
 * @param state The app's state.
 * @param now Milliseconds since the epoch, for the ages.
 * @param onOpen Opens the step with that id.
 */
@Composable
fun WaitingScreen(state: AppState, now: Long, onOpen: (Int) -> Unit) {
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
                    .clickable { onOpen(escalation.id) }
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
 * One step over the whole screen, with everything calu recorded about it, a note, and the
 * decision: "Deny" and "Allow", or "Dismiss" alone for a step whose session is gone. A
 * question of Claude has its options and "Answer" instead, as its card in the chat. Everything
 * scrolls together, so that the step can be read while the note is written.
 *
 * If the step stops waiting without a decision made here, a line says so and the buttons are
 * disabled. The view and what was typed stay until the user leaves.
 *
 * @param step The step.
 * @param now Milliseconds since the epoch.
 * @param canDecide False disables the decision buttons: a request runs, or the app is not connected.
 * @param drafts Keeps what is typed until it is sent.
 * @param messages Shows the app's one-off messages.
 * @param onBack Closes the view.
 * @param offline Draws the line about a connection that is not online; nothing while it is.
 * @param onDecide Takes the decision and the note, or the answer to Claude's questions.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun StepScreen(
    step: OpenStep,
    now: Long,
    canDecide: Boolean,
    drafts: Drafts,
    messages: SnackbarHostState,
    onBack: () -> Unit,
    offline: @Composable () -> Unit,
    onDecide: (Decision, String) -> Unit,
) {
    val escalation = step.escalation
    val enabled = canDecide && !step.gone
    BackHandler(onBack = onBack)
    Scaffold(
        modifier = Modifier.testTag(Tags.STEP_VIEW),
        snackbarHost = { SnackbarHost(messages) },
    ) { inner ->
        // Consumed, so that the keyboard's inset is not added to that of the bar it covers.
        Column(Modifier.fillMaxSize().padding(inner).consumeWindowInsets(inner).imePadding()) {
            offline()
            if (step.gone) {
                Text(
                    "This step no longer waits: it was decided elsewhere, or its session has ended.",
                    color = MaterialTheme.colorScheme.onErrorContainer,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MaterialTheme.colorScheme.errorContainer)
                        .padding(12.dp)
                        .testTag(Tags.STEP_GONE),
                )
            }
            Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
                // It scrolls too: above a keyboard in landscape there is room for the note and the buttons only.
                TopAppBar(
                    windowInsets = WindowInsets(),
                    navigationIcon = {
                        IconButton(onClick = onBack, modifier = Modifier.testTag(Tags.BACK)) {
                            Icon(painterResource(R.drawable.ic_back), contentDescription = "Back")
                        }
                    },
                    title = {
                        Column {
                            Text(
                                if (escalation.questions.isEmpty()) "Step" else "Question",
                                style = MaterialTheme.typography.titleMedium,
                            )
                            Text(
                                "${escalation.where} · ${age(escalation.createdAt, now)}",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.StartEllipsis,
                            )
                        }
                    },
                )
                Content(step, enabled, drafts, onDecide)
            }
        }
    }
}

/** What [StepScreen] shows below its title: the step or Claude's questions, and what the user does about them. */
@Composable
private fun Content(step: OpenStep, enabled: Boolean, drafts: Drafts, onDecide: (Decision, String) -> Unit) {
    val escalation = step.escalation
    val id = escalation.id.toString()
    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        if (escalation.questions.isEmpty()) {
            Text("Why calu asks", style = MaterialTheme.typography.titleSmall)
            SelectionContainer { Text(escalation.reason, style = MaterialTheme.typography.bodyMedium) }
            Text("The step", style = MaterialTheme.typography.titleSmall)
            SelectionContainer {
                Markdown(escalation.rendered.ifBlank { escalation.about }, Modifier.testTag(Tags.STEP))
            }
        } else {
            Text("Claude asks", style = MaterialTheme.typography.titleSmall)
        }
        if (escalation.unanswerable) {
            for (question in escalation.questions) {
                SelectionContainer { Text(neutraliseBidi(question.question), style = MaterialTheme.typography.bodyMedium) }
            }
            Text(
                "The session of this step is gone, so a decision reaches nobody. " +
                    "Dismiss it to take it off the list.",
                style = MaterialTheme.typography.bodySmall,
            )
            OutlinedButton(
                onClick = { onDecide(Decision.CANCEL, "") },
                enabled = enabled,
                modifier = Modifier.fillMaxWidth().testTag(Tags.DISMISS),
            ) { Text("Dismiss") }
        } else if (escalation.questions.isEmpty()) {
            NoteAndDecision(id, enabled, drafts) { allow, note ->
                onDecide(if (allow) Decision.ALLOW else Decision.DENY, note)
            }
        } else {
            Questions(id, escalation.questions, enabled, drafts) { onDecide(Decision.ANSWER, it) }
        }
    }
}
