package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.chat.RowModel
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.app.Drafts
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.chat.FileDiff
import io.github.kadeng.calu.mobile.chat.TranscriptRow
import io.github.kadeng.calu.state.AssistantItem
import io.github.kadeng.calu.state.CheckerItem
import io.github.kadeng.calu.state.DividerItem
import io.github.kadeng.calu.state.EscalationItem
import io.github.kadeng.calu.state.LaunchItem
import io.github.kadeng.calu.state.NoticeItem
import io.github.kadeng.calu.state.RelayItem
import io.github.kadeng.calu.state.ThinkingItem
import io.github.kadeng.calu.state.ToolItem
import io.github.kadeng.calu.state.TurnItem
import io.github.kadeng.calu.state.UserItem
import io.github.kadeng.calu.state.UserSource

/**
 * What the transcript's entries can ask for.
 *
 * @property onDecide Allow or deny a waiting step: the escalation's key, the decision, the note.
 * @property drafts Keeps what is typed on the cards until it is sent.
 * @property onAnswer Answer Claude's questions: the escalation's key and the answer.
 * @property onOpenAgent Show the transcript of a subagent: its id.
 */
class EntryActions(
    val drafts: Drafts,
    val onDecide: (String, Boolean, String) -> Unit,
    val onAnswer: (String, String) -> Unit,
    val onOpenAgent: (String) -> Unit,
)

/**
 * One entry of the transcript.
 *
 *     the user's message      a bubble on the right
 *     Claude's text           Markdown over the full width
 *     thinking                one dim line that opens
 *     a tool call             one line (tool, what it does, the decision) that opens; an edit
 *                             shows its diff below, the start of a subagent a line that
 *                             leads to the subagent's transcript
 *     a checker's remark      a tinted note
 *     a step that waits       a card with Deny and Allow, or the questions Claude asked
 *     the end of a turn       a thin line
 *
 * @param entry The entry.
 * @param diffs The diffs of the entry's tool call; empty for every other entry.
 * @param canDecide False while the session cannot take a decision (not attached).
 * @param ended True if the session has ended.
 * @param actions What the entry can ask for.
 * @param waitingInSubagent For the call that started a subagent whose transcript the chat
 *   holds: how many steps wait for the user there. Null for every other entry.
 */
@Composable
fun TranscriptEntry(
    entry: TranscriptRow,
    diffs: List<FileDiff>,
    canDecide: Boolean,
    ended: Boolean,
    actions: EntryActions,
    waitingInSubagent: Int? = null,
) {
    val row = entry.row
    val dim = MaterialTheme.colorScheme.onSurfaceVariant
    when (val item = entry.item) {
        is UserItem -> UserMessage(item, row)
        is AssistantItem -> SelectionContainer {
            Markdown(
                row.text,
                Modifier.fillMaxWidth().testTag(Tags.ASSISTANT),
                body = MaterialTheme.typography.bodyLarge,
            )
        }
        is ThinkingItem -> Opening(item.id, row.detail) {
            Text(
                if (row.streaming) "Thinking…" else "Thought",
                color = dim,
                fontStyle = FontStyle.Italic,
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        is ToolItem -> ToolCall(
            item.id,
            row,
            diffs,
            // The call that started a subagent leads to that subagent's own transcript.
            onOpenAgent = entry.tool?.takeIf { waitingInSubagent != null }?.let { { actions.onOpenAgent(it.toolUseId) } },
            waiting = waitingInSubagent ?: 0,
        )
        is CheckerItem -> Note(row.title, row.text, row.chip, row.chipKind)
        is EscalationItem -> row.escalation?.let {
            EscalationCard(it, canDecide, ended, actions.drafts, actions.onDecide, actions.onAnswer)
        }
        is TurnItem -> Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HorizontalDivider(Modifier.weight(1f))
            Text(
                row.text,
                color = if (item.isError) MaterialTheme.colorScheme.error else dim,
                style = MaterialTheme.typography.labelSmall,
            )
            HorizontalDivider(Modifier.weight(1f))
        }
        // The first entry of a subagent's own transcript: what it was asked to do.
        is LaunchItem -> Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f))
                .padding(10.dp)
                .testTag(Tags.SUBAGENT_TASK),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(row.title, style = MaterialTheme.typography.labelLarge)
            Text(row.text, style = MaterialTheme.typography.bodyMedium)
            SelectionContainer { Text(row.detail, color = dim, style = MaterialTheme.typography.bodySmall) }
        }
        is NoticeItem -> Text(
            if (item.resolved) "${row.text} (resolved)" else row.text,
            color = when {
                item.resolved -> dim
                item.level == "error" -> MaterialTheme.colorScheme.error
                item.level == "warning" -> chatColors().warning
                else -> dim
            },
            style = MaterialTheme.typography.bodySmall,
        )
        is RelayItem, is DividerItem -> Text(
            row.text,
            color = dim,
            textAlign = TextAlign.Center,
            style = MaterialTheme.typography.labelSmall,
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

/** A message that entered the conversation as user input: the user's own in a bubble on the right, others dim on the left. */
@Composable
private fun UserMessage(item: UserItem, row: RowModel) {
    val own = item.source == UserSource.USER
    Column(Modifier.fillMaxWidth(), horizontalAlignment = if (own) Alignment.End else Alignment.Start) {
        if (!own) Text(row.title, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.labelSmall)
        SelectionContainer {
            Text(
                row.text,
                style = MaterialTheme.typography.bodyLarge,
                color = if (own) MaterialTheme.colorScheme.onSecondaryContainer else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier
                    .widthIn(max = 320.dp)
                    .clip(RoundedCornerShape(20.dp))
                    .background(
                        if (own) MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.surfaceVariant,
                    )
                    .padding(horizontal = 14.dp, vertical = 10.dp)
                    .testTag(Tags.USER_MESSAGE),
            )
        }
    }
}

/**
 * A message the session holds for Claude and has not handed over yet: the bubble of a user
 * message, dim, with a line that says so.
 */
@Composable
fun QueuedMessage(text: String) {
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.End) {
        Text(
            text,
            style = MaterialTheme.typography.bodyLarge,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier
                .widthIn(max = 320.dp)
                .clip(RoundedCornerShape(20.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.6f))
                .padding(horizontal = 14.dp, vertical = 10.dp)
                .testTag(Tags.QUEUED_MESSAGE),
        )
        Text("Waits for Claude", color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.labelSmall)
    }
}

/**
 * A tool call: one line with the tool's name, what the call does and the checkers' decision.
 * A tap opens the command, the checker's words and the output; a call without any such detail,
 * such as the read of a file, does not open. The honesty checker's status of the changed files
 * and the diffs of an edit are shown below the line without a tap.
 *
 * @param onOpenAgent For the call that started a subagent: shows that subagent's transcript.
 *   Null for every other call.
 * @param waiting How many steps wait for the user in that subagent's transcript; the line
 *   that leads there says so.
 */
@Composable
private fun ToolCall(id: Int, row: RowModel, diffs: List<FileDiff>, onOpenAgent: (() -> Unit)?, waiting: Int) {
    Column(Modifier.fillMaxWidth().testTag(Tags.TOOL), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Opening(id, row.detail) {
            Text(row.title, fontWeight = FontWeight.SemiBold, style = MaterialTheme.typography.bodyMedium)
            val what = listOf(row.linkText, row.text).filter { it.isNotEmpty() }.joinToString(" · ")
            Text(
                what,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                fontFamily = if (row.linkText.isEmpty()) FontFamily.Monospace else null,
                style = MaterialTheme.typography.bodySmall,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (diffs.size == 1) Text(diffSummary(diffs[0]), style = MaterialTheme.typography.labelSmall)
            if (row.failed) Chip("FAILED", "error")
            if (row.chip.isNotEmpty()) Chip(row.chip, row.chipKind)
        }
        if (onOpenAgent != null) {
            Text(
                when (waiting) {
                    0 -> "Show what the subagent does"
                    1 -> "A step of the subagent waits for you"
                    else -> "$waiting steps of the subagent wait for you"
                },
                color = if (waiting > 0) chatColors().warning else MaterialTheme.colorScheme.primary,
                style = MaterialTheme.typography.labelLarge,
                modifier = Modifier
                    .clip(RoundedCornerShape(8.dp))
                    .clickable(onClick = onOpenAgent)
                    .padding(vertical = 6.dp)
                    .testTag(Tags.SUBAGENT),
            )
        }
        for (line in row.honesty) {
            Text(
                neutraliseBidi(line.text),
                color = if (line.level == "error") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall,
            )
        }
        for (diff in diffs) {
            if (diffs.size > 1) {
                Text("${neutraliseBidi(diff.path)} · ${diffSummary(diff)}", style = MaterialTheme.typography.labelSmall)
            }
            DiffView(diff, "$id:${diff.path}")
        }
    }
}

/**
 * A line that opens on a tap and shows [detail] below it, as plain monospace text that wraps.
 * Without a detail the line does not open and shows no chevron.
 *
 * @param id Tells the lines of a transcript apart, for the remembered open state.
 * @param line The line's content, in a row.
 */
@Composable
internal fun Opening(id: Int, detail: String, line: @Composable RowScope.() -> Unit) {
    var open by rememberSaveable(id) { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth()) {
        Row(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(8.dp))
                .clickable(enabled = detail.isNotEmpty()) { open = !open }
                .padding(vertical = 4.dp)
                .testTag(Tags.OPENING),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            line()
            if (detail.isNotEmpty()) {
                Icon(
                    painterResource(R.drawable.ic_expand),
                    contentDescription = if (open) "Close" else "Open",
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(18.dp).rotate(if (open) 180f else 0f),
                )
            }
        }
        if (open) {
            SelectionContainer {
                Text(
                    detail,
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant)
                        .padding(10.dp)
                        .testTag(Tags.DETAIL),
                )
            }
        }
    }
}

/** A checker's remark about a step: who said it, the decision and the words. */
@Composable
private fun Note(title: String, text: String, chip: String, chipKind: String) {
    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f))
            .padding(10.dp)
            .testTag(Tags.CHECKER_NOTE),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = MaterialTheme.typography.labelLarge)
            if (chip.isNotEmpty()) Chip(chip, chipKind)
        }
        SelectionContainer { Text(text, style = MaterialTheme.typography.bodyMedium) }
    }
}

/**
 * A decision in small capitals: green for an approval, red for a refusal or a failure, amber
 * for a step that was passed to a person, grey for anything else.
 *
 * @param kind "ok", "error", "warning" or "".
 */
@Composable
fun Chip(text: String, kind: String) {
    val color = when (kind) {
        "ok" -> chatColors().ok
        "error" -> MaterialTheme.colorScheme.error
        "warning" -> chatColors().warning
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    Box(Modifier.clip(RoundedCornerShape(6.dp)).background(color.copy(alpha = 0.14f)).padding(horizontal = 6.dp, vertical = 2.dp)) {
        Text(text, color = color, style = MaterialTheme.typography.labelSmall, maxLines = 1)
    }
}
