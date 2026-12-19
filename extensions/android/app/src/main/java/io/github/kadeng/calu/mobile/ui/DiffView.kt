package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.chat.FileDiff
import io.github.kadeng.calu.mobile.chat.LineKind

/** How many lines of a diff the chat shows before the user asks for all of them. */
const val DIFF_PREVIEW_LINES = 12

/** The colours the chat uses beyond the theme's: decisions and the lines of a diff. */
data class ChatColors(
    val ok: Color,
    val warning: Color,
    val addedLine: Color,
    val removedLine: Color,
)

/** [ChatColors] for the light or the dark theme, as the system is set. */
@Composable
fun chatColors(): ChatColors = if (isSystemInDarkTheme()) {
    ChatColors(ok = Color(0xFF7BD88F), warning = Color(0xFFE3B341), addedLine = Color(0xFF1B3A26), removedLine = Color(0xFF4A2224))
} else {
    ChatColors(ok = Color(0xFF1E7B34), warning = Color(0xFF8A5D00), addedLine = Color(0xFFE2F5E6), removedLine = Color(0xFFFCE4E1))
}

/**
 * What the header of a diff says about its size.
 *
 * @return e.g. "+3 −1", "+12" for a diff that only adds, "new file +12" for a created file,
 *   "no change" for a diff without changed lines.
 */
fun diffSummary(diff: FileDiff): String {
    val counts = listOfNotNull(
        diff.added.takeIf { it > 0 }?.let { "+$it" },
        diff.removed.takeIf { it > 0 }?.let { "−$it" },
    ).joinToString(" ")
    return when {
        counts.isEmpty() -> "no change"
        diff.created -> "new file $counts"
        else -> counts
    }
}

/**
 * The lines of a diff in the order the chat lists them, with a null between two hunks.
 *
 * @param limit The most lines to return, the separators not counted; null for all.
 */
fun diffRows(diff: FileDiff, limit: Int? = null): List<DiffLine?> {
    val rows = mutableListOf<DiffLine?>()
    var lines = 0
    for ((index, hunk) in diff.hunks.withIndex()) {
        if (limit != null && lines >= limit) break
        if (index > 0) rows.add(null)
        val room = if (limit == null) hunk.size else minOf(hunk.size, limit - lines)
        rows.addAll(hunk.take(room))
        lines += room
    }
    return rows
}

/**
 * The diff of one file inside the transcript: its changed lines with their numbers, added
 * lines on green, removed ones on red. A long diff shows its first [DIFF_PREVIEW_LINES] lines
 * and a line to tap for the rest. Lines are not wrapped; the diff scrolls sideways. A diff
 * without a changed line shows nothing.
 *
 * A character that changes the direction of writing is shown as a sign, so that no line is
 * drawn in another order than the file holds it.
 *
 * @param diff The diff.
 * @param id Tells the diffs of a transcript apart, for the remembered "show all".
 */
@Composable
fun DiffView(diff: FileDiff, id: String, modifier: Modifier = Modifier) {
    if (diff.hunks.isEmpty()) return
    val total = diff.hunks.sumOf { it.size }
    var all by rememberSaveable(id) { mutableStateOf(false) }
    val rows = remember(diff, all) { diffRows(diff, if (all) null else DIFF_PREVIEW_LINES) }
    val colors = chatColors()
    val dim = MaterialTheme.colorScheme.onSurfaceVariant
    // The numbers are right-aligned in a column as wide as the largest of them.
    val digits = rows.maxOfOrNull { (it?.newNumber ?: it?.oldNumber ?: 0).toString().length } ?: 1
    Column(
        modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f))
            .testTag(Tags.DIFF),
    ) {
        Column(Modifier.horizontalScroll(rememberScrollState()).width(IntrinsicSize.Max)) {
            for (line in rows) {
                if (line == null) {
                    Text("⋯", color = dim, style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(horizontal = 8.dp))
                    continue
                }
                val ground = when (line.kind) {
                    LineKind.ADDED -> colors.addedLine
                    LineKind.REMOVED -> colors.removedLine
                    LineKind.SAME -> Color.Transparent
                }
                val sign = when (line.kind) {
                    LineKind.ADDED -> "+"
                    LineKind.REMOVED -> "−"
                    LineKind.SAME -> " "
                }
                val number = (line.newNumber ?: line.oldNumber)?.toString().orEmpty().padStart(digits)
                Text(
                    buildAnnotatedString {
                        withStyle(SpanStyle(color = dim)) { append("$number $sign ") }
                        append(neutraliseBidi(line.text))
                    },
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                    softWrap = false,
                    modifier = Modifier.fillMaxWidth().background(ground).padding(horizontal = 6.dp),
                )
            }
        }
        val hidden = total - rows.count { it != null }
        val more = when {
            hidden > 0 -> "Show all $total lines"
            diff.cut -> "The diff is longer; the app keeps its first $total lines."
            else -> null
        }
        if (more != null) {
            Text(
                more,
                color = if (hidden > 0) MaterialTheme.colorScheme.primary else dim,
                style = MaterialTheme.typography.labelMedium,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable(enabled = hidden > 0) { all = true }
                    .padding(horizontal = 10.dp, vertical = 8.dp)
                    .testTag(Tags.DIFF_MORE),
            )
        }
    }
}
