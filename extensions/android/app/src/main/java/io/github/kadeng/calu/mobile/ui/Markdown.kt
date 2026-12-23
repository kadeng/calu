package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp

/** One block of a Markdown text, as far as the app tells blocks apart. */
sealed interface Block {
    /** A heading of [level] 1 to 6. */
    data class Heading(val level: Int, val text: String) : Block

    /** A fenced code block, without its fences. */
    data class Code(val text: String) : Block

    /**
     * One item of a list.
     *
     * @property marker What stands before it: "•" for a bullet, or the number with its dot.
     * @property depth 0 for an item at the left edge, 1 for one nested in it, and so on.
     * @property text The item's text; its further lines are joined to the first.
     */
    data class ListItem(val marker: String, val depth: Int, val text: String) : Block

    /** A quoted run of lines, without their `>`. */
    data class Quote(val text: String) : Block

    /** A table, as the lines it was written in. */
    data class Table(val text: String) : Block

    /** A horizontal rule. */
    data object Rule : Block

    /** Any other run of lines up to an empty line. */
    data class Paragraph(val text: String) : Block
}

/**
 * A piece of a paragraph and how it is set.
 *
 * @property link The address a link points to; null for text that is no link. The app shows
 *   a link's text underlined with the address after it, and opens nothing.
 */
data class Span(
    val text: String,
    val bold: Boolean = false,
    val code: Boolean = false,
    val italic: Boolean = false,
    val link: String? = null,
)

private val FENCE = Regex("^\\s*(`{3,}(?!.*`)|~{3,})")
private val DASHES = Regex(":?-+:?")
private val HEADING = Regex("^(#{1,6})\\s+(.*)$")
private val ITEM = Regex("^(\\s*)([-*+]|\\d{1,9}[.)])\\s+(.*)$")
private val RULE = Regex("^\\s*([-*_])(\\s*\\1){2,}\\s*$")
private val QUOTE = Regex("^\\s*>\\s?(.*)$")

/**
 * Split a Markdown text into headings, fenced code blocks, list items, quotes, tables, rules
 * and paragraphs.
 *
 * - A fence is a line that starts, after any spaces, with three or more backticks or tildes.
 *   A line of backticks with another backtick after them is no fence: it is code inside a
 *   line. The block ends at a line that holds only that character, at least as many times as
 *   the fence, after any spaces; or at the end of the text.
 * - A list item starts with `-`, `*`, `+` or a number with `.` or `)`, and a space. Two spaces
 *   of indentation are one level of depth. An indented line after an item continues it.
 * - A table is a run of lines that start with `|`, whose second line is the line of dashes
 *   (`|---|:--|`) with as many cells as the first. Without that line they are a paragraph,
 *   shown as written.
 * - A rule is a line of three or more `-`, `*` or `_`.
 *
 * @param markdown The text.
 * @return Its blocks in order; empty lines between them are dropped.
 */
fun blocks(markdown: String): List<Block> {
    val out = mutableListOf<Block>()
    val paragraph = mutableListOf<String>()

    fun flush() {
        if (paragraph.isNotEmpty()) out.add(Block.Paragraph(paragraph.joinToString("\n")))
        paragraph.clear()
    }

    val lines = markdown.lines()
    var at = 0
    while (at < lines.size) {
        val line = lines[at]
        val fence = FENCE.find(line)?.groupValues?.get(1)
        val heading = HEADING.find(line)
        val item = ITEM.find(line)
        val last = out.lastOrNull()
        when {
            fence != null -> {
                flush()
                val body = mutableListOf<String>()
                at += 1
                while (at < lines.size && !closes(lines[at], fence)) body.add(lines[at++])
                out.add(Block.Code(body.joinToString("\n")))
            }
            heading != null -> {
                flush()
                out.add(Block.Heading(heading.groupValues[1].length, heading.groupValues[2].trim()))
            }
            RULE.matches(line) -> {
                flush()
                out.add(Block.Rule)
            }
            item != null -> {
                flush()
                val (indent, mark, text) = item.destructured
                val marker = if (mark.first().isDigit()) mark.dropLast(1) + "." else "•"
                out.add(Block.ListItem(marker, indent.length / 2, text))
            }
            line.trimStart().startsWith("|") && lines.getOrNull(at + 1)?.let { isDashesFor(line, it) } == true -> {
                flush()
                val rows = mutableListOf<String>()
                while (at < lines.size && lines[at].trimStart().startsWith("|")) rows.add(lines[at++].trim())
                out.add(Block.Table(rows.joinToString("\n")))
                at -= 1
            }
            QUOTE.matches(line) -> {
                flush()
                val rows = mutableListOf<String>()
                while (at < lines.size) {
                    val quoted = QUOTE.find(lines[at]) ?: break
                    rows.add(quoted.groupValues[1])
                    at += 1
                }
                out.add(Block.Quote(rows.joinToString("\n")))
                at -= 1
            }
            line.isBlank() -> flush()
            // An indented line directly after a list item belongs to that item.
            last is Block.ListItem && paragraph.isEmpty() && line.startsWith(" ") && lines[at - 1].isNotBlank() ->
                out[out.lastIndex] = last.copy(text = last.text + " " + line.trim())
            else -> paragraph.add(line)
        }
        at += 1
    }
    flush()
    return out
}

/** The cells of one line of a table: the text between its `|`, trimmed. */
private fun cells(line: String): List<String> =
    line.trim().removePrefix("|").removeSuffix("|").split("|").map(String::trim)

/**
 * Whether [line] is the line of dashes of the table that [header] begins: it starts with `|`,
 * every cell is dashes, with or without colons, and it has as many cells as the header.
 */
private fun isDashesFor(header: String, line: String): Boolean {
    val dashes = cells(line)
    return line.trimStart().startsWith("|") && dashes.all(DASHES::matches) && dashes.size == cells(header).size
}

/** Whether [line] closes a code block opened by [fence]. */
private fun closes(line: String, fence: String): Boolean {
    val trimmed = line.trim()
    return trimmed.length >= fence.length && trimmed.all { it == fence[0] }
}

/**
 * Split a paragraph into plain pieces and `code`, **bold**, *italic* and [linked](address)
 * ones. A mark without its closing partner stays in the text as written.
 *
 * Italic text is marked by one `*` or `_` on each side. The opening mark stands before a
 * character that is no space, and the closing mark after one. A `_` counts only at the edge
 * of a word, so the underscores of a name like `snake_case_name` mark nothing. A closing mark
 * belongs to the nearest open one before it: in `*args and *all*` only `all` is italic. A `**`
 * and the marks inside `code` and links do not open or end italic text.
 *
 * @param text One paragraph.
 * @return The pieces in order; their texts joined give [text] without the marks and without
 *   the addresses of the links.
 */
fun spans(text: String): List<Span> {
    val out = mutableListOf<Span>()
    val plain = StringBuilder()
    val italics = italics(text)

    fun flush() {
        if (plain.isNotEmpty()) out.add(Span(plain.toString()))
        plain.clear()
    }

    var at = 0
    while (at < text.length) {
        val link = if (text[at] == '[') linkAt(text, at) else null
        if (link != null) {
            flush()
            out.add(link.first)
            at = link.second
            continue
        }
        val mark = when {
            text.startsWith("**", at) -> "**"
            text[at] == '`' -> "`"
            text[at] == '*' || text[at] == '_' -> text[at].toString()
            else -> null
        }
        val end = when (mark) {
            null -> -1
            "`", "**" -> closing(text, at, mark)
            else -> italics[at] ?: -1
        }
        if (mark == null || end < 0) {
            plain.append(text[at])
            at += 1
            continue
        }
        flush()
        val inner = text.substring(at + mark.length, end)
        out.add(
            when (mark) {
                "`" -> Span(inner, code = true)
                "**" -> Span(inner, bold = true)
                else -> Span(inner, italic = true)
            },
        )
        at = end + mark.length
    }
    flush()
    return out
}

/**
 * Find the closing partner of the mark of `code` or bold text that opens at [open].
 *
 * @return Where the closing mark begins; -1 if there is none or nothing stands between the two.
 */
private fun closing(text: String, open: Int, mark: String): Int {
    val start = open + mark.length
    val end = text.indexOf(mark, start)
    return if (end > start) end else -1
}

/**
 * Pair the marks of italic text by the rules of [spans]. A closing mark belongs to the nearest
 * open one before it, so a mark that nothing closes takes no partner from a later piece.
 *
 * @return For each opening mark that has a partner, its index and that of the closing mark.
 */
private fun italics(text: String): Map<Int, Int> {
    val pairs = mutableMapOf<Int, Int>()
    val open = mapOf('*' to ArrayDeque<Int>(), '_' to ArrayDeque())
    var at = 0
    while (at < text.length) {
        val codeEnd = if (text[at] == '`') closing(text, at, "`") else -1
        val link = if (text[at] == '[') linkAt(text, at) else null
        when {
            codeEnd >= 0 -> at = codeEnd + 1
            link != null -> at = link.second
            text.startsWith("**", at) -> at += 2
            else -> {
                val waiting = open[text[at]]
                if (waiting != null) {
                    if (waiting.isNotEmpty() && canClose(text, at)) {
                        pairs[waiting.removeLast()] = at
                    } else if (canOpen(text, at)) {
                        waiting.addLast(at)
                    }
                }
                at += 1
            }
        }
    }
    return pairs
}

/** Whether the `*` or `_` at [at] can open italic text: no space and no second such mark follows. */
private fun canOpen(text: String, at: Int): Boolean {
    val next = text.getOrNull(at + 1) ?: return false
    return !next.isWhitespace() && next != text[at] && !(text[at] == '_' && inWord(text, at - 1))
}

/** Whether the `*` or `_` at [at] can close italic text: it stands after a character that is no space. */
private fun canClose(text: String, at: Int): Boolean =
    at > 0 && !text[at - 1].isWhitespace() && !(text[at] == '_' && inWord(text, at + 1))

/** Whether a letter or a digit stands at [at]; false outside [text]. */
private fun inWord(text: String, at: Int): Boolean = text.getOrNull(at)?.isLetterOrDigit() == true

/**
 * Read a link `[text](address)` that begins at [open].
 *
 * @return The link's piece and the index after its `)`; null if no complete link begins there
 *   or its text is empty.
 */
private fun linkAt(text: String, open: Int): Pair<Span, Int>? {
    val close = text.indexOf(']', open + 1)
    if (close < 0 || close == open + 1 || text.getOrNull(close + 1) != '(') return null
    val end = text.indexOf(')', close + 2)
    if (end < 0) return null
    val label = text.substring(open + 1, close)
    if ('\n' in label) return null
    return Span(label, link = text.substring(close + 2, end).trim()) to end + 1
}

/**
 * A paragraph's pieces as styled text; [codeBackground] is put behind `code`. A link's text
 * is underlined, and its address follows in parentheses unless the text is the address: the
 * app opens no link, so the address is shown and not hidden behind the text.
 */
internal fun styled(text: String, codeBackground: Color, linkColor: Color): AnnotatedString = buildAnnotatedString {
    for (span in spans(text)) {
        val style = when {
            span.code -> SpanStyle(fontFamily = FontFamily.Monospace, background = codeBackground)
            span.bold -> SpanStyle(fontWeight = FontWeight.Bold)
            span.italic -> SpanStyle(fontStyle = FontStyle.Italic)
            span.link != null -> SpanStyle(color = linkColor, textDecoration = TextDecoration.Underline)
            else -> SpanStyle()
        }
        withStyle(style) { append(span.text) }
        if (!span.link.isNullOrEmpty() && span.link != span.text) append(" (${span.link})")
    }
}

/**
 * Show a Markdown text: headings, code blocks (monospace, scrolling sideways), tables, lists,
 * quotes, rules, and paragraphs with `code`, **bold**, *italic* and links. A link is
 * underlined, followed by its address, and opens nothing.
 *
 * @param markdown The text.
 * @param modifier For the column of blocks.
 * @param body The style of paragraphs, list items, quotes and the cells of tables.
 */
@Composable
fun Markdown(markdown: String, modifier: Modifier = Modifier, body: TextStyle = MaterialTheme.typography.bodyMedium) {
    val parsed = remember(markdown) { blocks(markdown) }
    val codeBackground = MaterialTheme.colorScheme.surfaceVariant
    val linkColor = MaterialTheme.colorScheme.primary
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        for (block in parsed) {
            // A text that streams in is parsed with every piece that arrives; the blocks that
            // did not change keep their styled text.
            val text = remember(block, codeBackground, linkColor) {
                when (block) {
                    is Block.Heading -> styled(block.text, codeBackground, linkColor)
                    is Block.ListItem -> styled(block.text, codeBackground, linkColor)
                    is Block.Quote -> styled(block.text, codeBackground, linkColor)
                    is Block.Paragraph -> styled(block.text, codeBackground, linkColor)
                    is Block.Code, is Block.Table, Block.Rule -> AnnotatedString("")
                }
            }
            when (block) {
                is Block.Heading -> Text(
                    text,
                    style = when (block.level) {
                        1 -> MaterialTheme.typography.titleLarge
                        2 -> MaterialTheme.typography.titleMedium
                        else -> MaterialTheme.typography.titleSmall
                    },
                )
                is Block.Code -> Preformatted(block.text)
                is Block.Table -> Table(block.text, body) { styled(it, codeBackground, linkColor) }
                is Block.ListItem -> Row(Modifier.padding(start = (block.depth * 16).dp)) {
                    // As wide as the marker needs: "100." is wider than a bullet.
                    Text(block.marker, style = body, modifier = Modifier.widthIn(min = 22.dp).padding(end = 4.dp))
                    Text(text, style = body)
                }
                is Block.Quote -> Row {
                    Text("▎", style = body, color = MaterialTheme.colorScheme.outline)
                    Text(text, style = body, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Block.Rule -> HorizontalDivider()
                is Block.Paragraph -> Text(text, style = body)
            }
        }
    }
}

/**
 * The cells of a table, row by row.
 *
 * @param text The table as it was written: one line per row, cells between `|`; its second
 *   line is the line of dashes.
 * @return The trimmed cells of each row, the header first. The line of dashes is left out; a
 *   later row of dashes is a row like any other. A `|` inside a cell is not recognised as text.
 */
fun tableRows(text: String): List<List<String>> = text.lines().filterIndexed { index, _ -> index != 1 }.map(::cells)

/**
 * A table: one column per cell position, as wide as its widest cell, the first row in bold on
 * a tinted ground. Cells are not wrapped; a table wider than the screen scrolls sideways.
 *
 * @param text The table as it was written.
 * @param body The style of a cell.
 * @param styled Turns a cell's text into styled text.
 */
@Composable
private fun Table(text: String, body: TextStyle, styled: (String) -> AnnotatedString) {
    val rows = remember(text) { tableRows(text) }
    val columns = rows.maxOfOrNull { it.size } ?: return
    val shape = RoundedCornerShape(8.dp)
    Row(
        Modifier
            .horizontalScroll(rememberScrollState())
            .clip(shape)
            .border(1.dp, MaterialTheme.colorScheme.outlineVariant, shape),
    ) {
        for (column in 0 until columns) {
            // Every cell is one line of the same style, so the rows of all columns line up.
            Column(Modifier.width(IntrinsicSize.Max)) {
                for ((index, row) in rows.withIndex()) {
                    Text(
                        styled(row.getOrElse(column) { "" }),
                        style = body,
                        fontWeight = if (index == 0) FontWeight.SemiBold else null,
                        softWrap = false,
                        maxLines = 1,
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(if (index == 0) MaterialTheme.colorScheme.surfaceVariant else Color.Transparent)
                            .padding(horizontal = 10.dp, vertical = 6.dp),
                    )
                }
            }
        }
    }
}

/** Text as it was written: monospace, not wrapped, on a tinted ground that scrolls sideways. */
@Composable
fun Preformatted(text: String, modifier: Modifier = Modifier) {
    Text(
        text,
        fontFamily = FontFamily.Monospace,
        style = MaterialTheme.typography.bodySmall,
        softWrap = false,
        modifier = modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .background(MaterialTheme.colorScheme.surfaceVariant)
            .horizontalScroll(rememberScrollState())
            .padding(10.dp),
    )
}
