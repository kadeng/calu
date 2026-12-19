package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.isImeVisible
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedCard
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.state.AnswerChoice
import io.github.kadeng.calu.state.EscalationStatus
import io.github.kadeng.calu.state.EscalationView
import io.github.kadeng.calu.state.QuestionView
import io.github.kadeng.calu.state.formatAnswer

/**
 * What a closed escalation says in one line.
 *
 * @return e.g. "You allowed this step.", "Denied: use the staging database", "Answered: Blue".
 */
fun closedText(escalation: EscalationView): String {
    val note = escalation.note?.takeIf { it.isNotBlank() }
    return when (escalation.status) {
        EscalationStatus.ALLOW -> "Allowed" + (note?.let { ": $it" } ?: ".")
        EscalationStatus.DENY -> "Denied" + (note?.let { ": $it" } ?: ".")
        EscalationStatus.ANSWERED -> "Answered: ${escalation.answer.orEmpty()}"
        else -> "This step no longer waits."
    }
}

/**
 * A step that waits for the user, inside the transcript.
 *
 * While it is open the card shows why calu asks and the step as calu rendered it, a note
 * field, and Deny and Allow. For questions Claude asked, it shows each question with its
 * options and a field for another answer, and "Answer". Once the escalation is closed the
 * card is one line that says how.
 *
 * Neither field decides on the keyboard's enter key: only a tap on a button does.
 *
 * @param escalation The escalation.
 * @param canDecide False disables the buttons: the session cannot take a decision now.
 * @param onDecide Takes the key, the decision and the note.
 * @param onAnswer Takes the key and the answer to Claude's questions.
 */
@Composable
fun EscalationCard(
    escalation: EscalationView,
    canDecide: Boolean,
    onDecide: (String, Boolean, String) -> Unit,
    onAnswer: (String, String) -> Unit,
) {
    if (escalation.status != EscalationStatus.OPEN) {
        Text(
            neutraliseBidi(closedText(escalation)),
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodySmall,
            modifier = Modifier.testTag(Tags.ESCALATION_CLOSED),
        )
        return
    }
    val sending = escalation.pending == true
    OutlinedCard(
        Modifier.fillMaxWidth().testTag(Tags.ESCALATION_CARD),
        border = BorderStroke(1.5.dp, chatColors().warning),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(
                if (escalation.questions.isEmpty()) "Waits for your decision" else "Claude asks",
                style = MaterialTheme.typography.titleSmall,
            )
            if (escalation.questions.isEmpty()) {
                SelectionContainer { Text(neutraliseBidi(escalation.reason), style = MaterialTheme.typography.bodyMedium) }
                SelectionContainer {
                    Markdown(neutraliseBidi(escalation.rendered.ifBlank { escalation.toolName }), Modifier.testTag(Tags.STEP))
                }
                Decision(escalation.key, canDecide && !sending, onDecide)
            } else {
                Questions(escalation, canDecide && !sending, onAnswer)
            }
            if (sending) Text("Sending…", style = MaterialTheme.typography.labelMedium)
        }
    }
}

/**
 * The note field with Deny and Allow below it. While the note is written, the list keeps the
 * buttons on screen above the keyboard, so that the decision needs no scrolling.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Decision(key: String, enabled: Boolean, onDecide: (String, Boolean, String) -> Unit) {
    var note by rememberSaveable(key) { mutableStateOf("") }
    var writing by remember { mutableStateOf(false) }
    val whole = remember { BringIntoViewRequester() }
    // The keyboard takes its room after the field has the focus, and the note grows by lines.
    val keyboard = WindowInsets.isImeVisible
    LaunchedEffect(writing, keyboard, note.lines().size) {
        if (writing) whole.bringIntoView()
    }
    Column(Modifier.bringIntoViewRequester(whole), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        OutlinedTextField(
            note, { note = it },
            label = { Text("Note for Claude (optional)") },
            maxLines = 4,
            modifier = Modifier.fillMaxWidth().onFocusChanged { writing = it.isFocused }.testTag(Tags.NOTE),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            OutlinedButton(
                onClick = { onDecide(key, false, note) },
                enabled = enabled,
                modifier = Modifier.weight(1f).testTag(Tags.DENY),
            ) { Text("Deny") }
            Button(
                onClick = { onDecide(key, true, note) },
                enabled = enabled,
                modifier = Modifier.weight(1f).testTag(Tags.ALLOW),
            ) { Text("Allow") }
        }
    }
}

/**
 * Claude's questions: per question its options as chips (one or several can be chosen, as the
 * question says) and a field for another answer. "Answer" sends what was chosen and written
 * for all questions; it is disabled while nothing is.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun Questions(escalation: EscalationView, enabled: Boolean, onAnswer: (String, String) -> Unit) {
    val questions = escalation.questions
    val chosen = remember(escalation.key) { List(questions.size) { mutableStateListOf<String>() } }
    val written = remember(escalation.key) { List(questions.size) { mutableStateOf("") } }
    for ((index, question) in questions.withIndex()) {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(neutraliseBidi(question.question), style = MaterialTheme.typography.bodyMedium)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                for (option in question.options) {
                    FilterChip(
                        selected = option.label in chosen[index],
                        onClick = { choose(question, chosen[index], option.label) },
                        label = { Text(neutraliseBidi(option.label)) },
                        modifier = Modifier.testTag(Tags.option(option.label)),
                    )
                }
            }
            for (option in question.options.filter { it.label in chosen[index] && it.description.isNotBlank() }) {
                Text(
                    neutraliseBidi(option.description),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            OutlinedTextField(
                written[index].value, { written[index].value = it },
                label = { Text("Another answer") },
                maxLines = 4,
                modifier = Modifier.fillMaxWidth().testTag(Tags.ANSWER_TEXT),
            )
        }
    }
    val answer = formatAnswer(questions, questions.indices.map { AnswerChoice(chosen[it].toList(), written[it].value) })
    Button(
        onClick = { onAnswer(escalation.key, answer) },
        enabled = enabled && answer.isNotEmpty(),
        modifier = Modifier.fillMaxWidth().testTag(Tags.ANSWER),
    ) { Text("Answer") }
}

/** Take a tap on an option: toggle it, and for a question with one answer drop the others. */
private fun choose(question: QuestionView, chosen: MutableList<String>, label: String) {
    if (label in chosen) {
        chosen.remove(label)
        return
    }
    if (!question.multiSelect) chosen.clear()
    chosen.add(label)
}
