package io.github.kadeng.calu.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import io.github.kadeng.calu.logic.neutraliseBidi
import io.github.kadeng.calu.mobile.R
import io.github.kadeng.calu.mobile.app.Link
import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.chat.LineKind
import io.github.kadeng.calu.mobile.review.Change
import io.github.kadeng.calu.mobile.review.CommentDraft
import io.github.kadeng.calu.mobile.review.CommitInfo
import io.github.kadeng.calu.mobile.review.CommitLog
import io.github.kadeng.calu.mobile.review.ReviewFile
import io.github.kadeng.calu.mobile.review.ReviewSession
import io.github.kadeng.calu.mobile.review.ReviewState
import io.github.kadeng.calu.mobile.review.SentComment
import java.time.Instant

/** One row of a change on screen. The change is one list, so that a long one scrolls smoothly. */
sealed interface ReviewRow {
    /** The file the row belongs to. */
    val file: ReviewFile

    /** The head of a file: its path, what happened to it, and how many lines changed. */
    data class Head(override val file: ReviewFile) : ReviewRow

    /** The place between two hunks, where unchanged lines are left out. */
    data class Gap(override val file: ReviewFile) : ReviewRow

    /** A line of the diff, which can be tapped. */
    data class Line(override val file: ReviewFile, val line: DiffLine) : ReviewRow

    /** A comment the user sent on the line above it. */
    data class Comment(override val file: ReviewFile, val text: String) : ReviewRow

    /**
     * What the diff does not show, e.g. that the file is binary. With [canLoad], a tap loads more
     * lines, up to the bridge's limit for one file; a diff that is still cut then keeps this row.
     */
    data class Note(override val file: ReviewFile, val text: String, val canLoad: Boolean) : ReviewRow
}

/**
 * The rows of a change: its files one below the other, each with its whole diff.
 *
 * @param change The change.
 * @param comments The comments sent about it; each stands below its line.
 */
fun reviewRows(change: Change, comments: List<SentComment>): List<ReviewRow> = buildList {
    val sent = comments.groupBy { it.path to it.line }
    for (file in change.files) {
        add(ReviewRow.Head(file))
        for ((index, hunk) in file.diff.hunks.withIndex()) {
            if (index > 0) add(ReviewRow.Gap(file))
            for (line in hunk) {
                add(ReviewRow.Line(file, line))
                sent[file.path to line]?.forEach { add(ReviewRow.Comment(file, it.text)) }
            }
        }
        val note = when {
            file.tooLarge -> "This file is too large to show."
            file.binary -> "This file is not a text."
            file.diff.cut -> "Show the rest of this file"
            file.diff.hunks.isEmpty() -> "No line changed."
            else -> null
        }
        if (note != null) add(ReviewRow.Note(file, note, canLoad = file.diff.cut))
    }
}

/**
 * What the title of a change says about its size, e.g. "3 files +12 −4". The files include those
 * the bridge left out ([Change.leftOut]); the lines are those of the listed files only.
 */
fun changeSummary(change: Change): String {
    val files = change.files.size + change.leftOut
    val added = change.files.sumOf { it.diff.added }
    val removed = change.files.sumOf { it.diff.removed }
    return listOfNotNull(
        if (files == 1) "1 file" else "$files files",
        "+$added".takeIf { added > 0 },
        "−$removed".takeIf { removed > 0 },
    ).joinToString(" ")
}

/** What the head of a file says besides its path, e.g. "new +12" or "renamed from a.py +1 −1". */
fun fileSummary(file: ReviewFile): String = listOfNotNull(
    when (file.status) {
        "added" -> "new"
        "deleted" -> "deleted"
        "renamed" -> "renamed from ${file.oldPath.orEmpty()}"
        "type" -> "another kind of file"
        else -> null
    },
    "+${file.diff.added}".takeIf { file.diff.added > 0 },
    "−${file.diff.removed}".takeIf { file.diff.removed > 0 },
).joinToString(" ")

/** Where a line is, for the title of its comment, e.g. "app/jobs.py, line 12" or "…, removed line 7". */
fun lineLabel(file: ReviewFile, line: DiffLine): String =
    if (line.newNumber != null) "${file.path}, line ${line.newNumber}" else "${file.oldPath ?: file.path}, removed line ${line.oldNumber}"

/**
 * The review of the changes in the chat's project, over the whole screen.
 *
 *     ┌──────────────────────────────┐    ┌──────────────────────────────┐
 *     │ ←  Changes            Reload │    │ ←  Count the jobs     Reload │
 *     │    main                      │    │    2 files +12 −4            │
 *     ├──────────────────────────────┤    ├──────────────────────────────┤
 *     │ Uncommitted changes          │ ─► │ app/jobs.py            +8 −4 │  every file, one
 *     │ 3 files                      │    │ 12   def run():              │  below the other
 *     │ Count the jobs               │    │ 13 −     return 1            │
 *     │ 1a2b3c4 · Ada · 3 h ago      │    │ 13 +     return 2            │  a tap on a line
 *     │ …                            │    │      You: Why 2?             │  writes a comment
 *     └──────────────────────────────┘    └──────────────────────────────┘
 *
 * A comment goes into the chat with the agent. Back returns to the list, and from there to the chat.
 *
 * @param state The review's state.
 * @param now Milliseconds since the epoch, for the commits' ages.
 * @param link The connection to the server; when it is not online, a line at the top says so.
 * @param messages Shows the app's one-off messages.
 * @param review The review's actions.
 * @param onClose Returns to the chat.
 * @param offline Draws the line about a connection that is not online.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ReviewScreen(
    state: ReviewState,
    now: Long,
    link: Link,
    messages: SnackbarHostState,
    review: ReviewSession,
    onClose: () -> Unit,
    offline: @Composable () -> Unit,
) {
    val shown = state.shown
    val back = { if (shown != null) review.closeChange() else onClose() }
    BackHandler(onBack = back)
    Scaffold(
        modifier = Modifier.testTag(Tags.REVIEW),
        topBar = {
            TopAppBar(
                navigationIcon = {
                    IconButton(onClick = back, modifier = Modifier.testTag(Tags.BACK)) {
                        Icon(painterResource(R.drawable.ic_back), contentDescription = "Back")
                    }
                },
                title = {
                    val subtitle = if (shown != null) shown.change?.let(::changeSummary) else state.log?.let(::branchLabel)
                    Column {
                        Text(
                            if (shown == null) "Changes" else neutraliseBidi(shown.commit?.subject ?: "Uncommitted changes"),
                            style = MaterialTheme.typography.titleMedium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            subtitle.orEmpty(),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                },
                actions = {
                    TextButton(
                        onClick = { if (shown != null) review.reloadChange() else review.reload() },
                        modifier = Modifier.testTag(Tags.REVIEW_RELOAD),
                    ) { Text("Reload") }
                },
            )
        },
        snackbarHost = { SnackbarHost(messages) },
    ) { inner ->
        Column(Modifier.fillMaxSize().padding(inner)) {
            if (link !is Link.Online) offline()
            val failure = if (shown != null) shown.failure else state.failure
            if (failure != null) {
                Text(
                    neutraliseBidi(failure),
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.padding(16.dp).testTag(Tags.REVIEW_FAILURE),
                )
            }
            val change = shown?.change
            when {
                change != null -> Diffs(change, shown.comments, review)
                shown != null && failure == null -> Reading()
                shown == null && state.log != null -> Commits(state.log, state.loading, now, review)
                shown == null && failure == null -> Reading()
            }
        }
    }
    shown?.draft?.let { CommentDialog(it, review) }
}

/** The branch the project is on, for the title of the list. */
private fun branchLabel(log: CommitLog): String = neutraliseBidi(log.branch ?: "no branch")

/** A turning circle while something is read. */
@Composable
private fun Reading() {
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
}

/** The uncommitted changes and the commits, newest first. A tap opens one. */
@Composable
private fun Commits(log: CommitLog, loading: Boolean, now: Long, review: ReviewSession) {
    LazyColumn(Modifier.fillMaxSize().testTag(Tags.COMMITS)) {
        item(key = "uncommitted") {
            val files = log.uncommitted
            CommitRow(
                title = "Uncommitted changes",
                detail = if (files == 0) "none" else if (files == 1) "1 file" else "$files files",
                tag = Tags.UNCOMMITTED,
                onClick = { review.show(null) }.takeIf { files > 0 },
            )
        }
        items(log.commits, key = CommitInfo::id) { commit ->
            CommitRow(
                title = neutraliseBidi(commit.subject.ifBlank { "(no subject)" }),
                detail = neutraliseBidi("${commit.id.take(7)} · ${commit.author} · ${age(Instant.ofEpochSecond(commit.time).toString(), now)}"),
                tag = Tags.commit(commit.id),
                onClick = { review.show(commit) },
            )
        }
        if (log.more) {
            item(key = "more") {
                TextButton(
                    onClick = review::more,
                    enabled = !loading,
                    modifier = Modifier.fillMaxWidth().testTag(Tags.MORE_COMMITS),
                ) { Text("Show older commits") }
            }
        }
    }
}

/** One entry of the list; without [onClick] it is dimmed and cannot be opened. */
@Composable
private fun CommitRow(title: String, detail: String, tag: String, onClick: (() -> Unit)?) {
    Column(
        Modifier
            .fillMaxWidth()
            .clickable(enabled = onClick != null) { onClick?.invoke() }
            .padding(horizontal = 16.dp, vertical = 10.dp)
            .testTag(tag),
    ) {
        val dim = MaterialTheme.colorScheme.onSurfaceVariant
        Text(title, style = MaterialTheme.typography.bodyLarge, color = if (onClick == null) dim else Color.Unspecified, maxLines = 2, overflow = TextOverflow.Ellipsis)
        Text(detail, style = MaterialTheme.typography.bodySmall, color = dim, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
    HorizontalDivider()
}

/**
 * The diffs of all files of a change, one below the other: added lines on green, removed ones on
 * red. The head of a file stays at the top while its lines are on screen. Lines are not wrapped;
 * all of them scroll sideways together, and the heads and comments stay where they are.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun Diffs(change: Change, comments: List<SentComment>, review: ReviewSession) {
    val rows = remember(change, comments) { reviewRows(change, comments) }
    val style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace)
    val lines = remember(rows) { rows.filterIsInstance<ReviewRow.Line>().map { it.line } }
    val digits = remember(lines) { (lines.maxOfOrNull { it.newNumber ?: it.oldNumber ?: 0 } ?: 0).toString().length }
    val longest = remember(lines) { lines.maxOfOrNull { columns(it.text) } ?: 0 }
    val cell = with(LocalDensity.current) { rememberTextMeasurer().measure("0".repeat(100), style).size.width.toDp() } / 100
    val sideways = rememberScrollState()
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val screen = maxWidth
        val width = maxOf(screen, cell * (digits + 3 + longest + 1) + LINE_PADDING * 2)
        // What stays in place while the lines scroll sideways.
        val fixed = Modifier.offset { IntOffset(sideways.value, 0) }.width(screen)
        LazyColumn(Modifier.horizontalScroll(sideways).width(width).testTag(Tags.REVIEW_DIFFS)) {
            for ((at, row) in rows.withIndex()) {
                when (row) {
                    is ReviewRow.Head -> stickyHeader(key = at) { FileHead(row.file, fixed) }
                    is ReviewRow.Gap -> item(key = at) {
                        Text("⋯", color = MaterialTheme.colorScheme.onSurfaceVariant, style = style, modifier = fixed.padding(horizontal = LINE_PADDING))
                    }
                    is ReviewRow.Line -> item(key = at) { Line(row.line, digits, style) { review.write(row.file, row.line) } }
                    is ReviewRow.Comment -> item(key = at) {
                        Text(
                            "You: ${neutraliseBidi(row.text)}",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSecondaryContainer,
                            modifier = fixed
                                .background(MaterialTheme.colorScheme.secondaryContainer)
                                .padding(horizontal = 16.dp, vertical = 6.dp)
                                .testTag(Tags.SENT_COMMENT),
                        )
                    }
                    is ReviewRow.Note -> item(key = at) {
                        if (row.canLoad) {
                            TextButton(onClick = { review.whole(row.file) }, modifier = fixed.testTag(Tags.WHOLE_FILE)) { Text(row.text) }
                        } else {
                            Text(
                                row.text,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = fixed.padding(horizontal = 16.dp, vertical = 8.dp),
                            )
                        }
                    }
                }
            }
            if (change.files.isEmpty() || change.leftOut > 0) {
                item(key = "end") {
                    Text(
                        if (change.files.isEmpty()) "Nothing changed." else "${change.leftOut} more files are not shown.",
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = fixed.padding(16.dp),
                    )
                }
            }
        }
    }
}

/** The space beside the lines of a diff. */
private val LINE_PADDING = 6.dp

/**
 * How many columns a line of a diff takes at most, as [Line] draws it: a character that turns
 * the writing around is drawn as a sign of several characters, and a tab and a character
 * outside ASCII may be wide.
 */
internal fun columns(text: String): Int = neutraliseBidi(text).sumOf { if (it == '\t') 8 else if (it.code < 128) 1 else 2 }

/** The head of a file: its path and what happened to it. */
@Composable
private fun FileHead(file: ReviewFile, modifier: Modifier) {
    Column(
        modifier
            .background(MaterialTheme.colorScheme.surfaceContainerHigh)
            .padding(horizontal = 12.dp, vertical = 6.dp)
            .testTag(Tags.REVIEW_FILE),
    ) {
        Text(
            neutraliseBidi(file.path),
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.StartEllipsis,
        )
        Text(
            neutraliseBidi(fileSummary(file)),
            style = MaterialTheme.typography.labelSmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

/** One line of a diff; a tap begins a comment on it. */
@Composable
private fun Line(line: DiffLine, digits: Int, style: TextStyle, onClick: () -> Unit) {
    val colors = chatColors()
    val dim = MaterialTheme.colorScheme.onSurfaceVariant
    val (ground, sign) = when (line.kind) {
        LineKind.ADDED -> colors.addedLine to "+"
        LineKind.REMOVED -> colors.removedLine to "−"
        LineKind.SAME -> Color.Transparent to " "
    }
    Row(
        Modifier
            .fillMaxWidth()
            .background(ground)
            .clickable(onClickLabel = "Comment on this line", onClick = onClick)
            // High enough to hit one line with a finger.
            .heightIn(min = 24.dp)
            .padding(horizontal = LINE_PADDING)
            .testTag(Tags.REVIEW_LINE),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            buildAnnotatedString {
                val number = (line.newNumber ?: line.oldNumber)?.toString().orEmpty().padStart(digits)
                withStyle(SpanStyle(color = dim)) { append("$number $sign ") }
                append(neutraliseBidi(line.text))
            },
            style = style,
            softWrap = false,
            maxLines = 1,
        )
    }
}

/**
 * The dialog that takes the comment on a line. After "Send to the chat" it stays open until the
 * comment has arrived in the session, so a failure loses no text. "Cancel" closes it at any time
 * and drops the text; a comment that is already on its way is sent all the same. Back or a tap
 * outside closes it only while the field is blank.
 */
@Composable
private fun CommentDialog(draft: CommentDraft, review: ReviewSession) {
    var text by rememberSaveable(draft.file.path, draft.line.toString()) { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = { if (text.isBlank()) review.discard() },
        title = { Text(neutraliseBidi(lineLabel(draft.file, draft.line)), style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    neutraliseBidi(draft.line.text.trim()),
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                )
                OutlinedTextField(
                    text,
                    { text = it },
                    label = { Text("Comment for the agent") },
                    enabled = !draft.sending,
                    isError = draft.failure != null,
                    supportingText = { draft.failure?.let { Text(neutraliseBidi(it)) } },
                    minLines = 2,
                    maxLines = 6,
                    modifier = Modifier.fillMaxWidth().testTag(Tags.COMMENT_TEXT),
                )
            }
        },
        confirmButton = {
            TextButton(
                onClick = { review.send(text) },
                enabled = text.isNotBlank() && !draft.sending,
                modifier = Modifier.testTag(Tags.CONFIRM),
            ) { Text(if (draft.sending) "Sending…" else "Send to the chat") }
        },
        dismissButton = {
            TextButton(onClick = review::discard, modifier = Modifier.testTag(Tags.CANCEL)) { Text("Cancel") }
        },
    )
}
