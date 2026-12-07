package io.github.kadeng.calu.mobile.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp

/** One block of a Markdown text, as far as the app tells blocks apart. */
sealed interface Block {
    /** A heading of [level] 1 to 6. */
    data class Heading(val level: Int, val text: String) : Block

    /** A fenced code block, without its fences. */
    data class Code(val text: String) : Block

    /** Any other run of lines up to an empty line. */
    data class Paragraph(val text: String) : Block
}

/** A piece of a paragraph and how it is set. */
data class Span(val text: String, val bold: Boolean = false, val code: Boolean = false)

/**
 * Split a Markdown text into headings, fenced code blocks and paragraphs. Everything else of
 * Markdown (lists, quotes, tables, links) stays as the text it is, inside a paragraph.
 *
 * A fence is a line that starts, after any spaces, with three or more backticks or tildes. The
 * block ends at a line that holds only that character, at least as many times as the fence, after
 * any spaces; or at the end of the text.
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
        val fence = Regex("^\\s*(`{3,}|~{3,})").find(line)?.groupValues?.get(1)
        val heading = Regex("^(#{1,6})\\s+(.*)$").find(line)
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
            line.isBlank() -> flush()
            else -> paragraph.add(line)
        }
        at += 1
    }
    flush()
    return out
}

/** Whether [line] closes a code block opened by [fence]. */
private fun closes(line: String, fence: String): Boolean {
    val trimmed = line.trim()
    return trimmed.length >= fence.length && trimmed.all { it == fence[0] }
}

/**
 * Split a paragraph into plain pieces, `code` and **bold** ones. A mark without its closing
 * partner stays in the text as written.
 *
 * @param text One paragraph.
 * @return The pieces in order; their texts joined give [text] without the marks.
 */
fun spans(text: String): List<Span> {
    val out = mutableListOf<Span>()
    val plain = StringBuilder()

    fun flush() {
        if (plain.isNotEmpty()) out.add(Span(plain.toString()))
        plain.clear()
    }

    var at = 0
    while (at < text.length) {
        val mark = when {
            text.startsWith("**", at) -> "**"
            text[at] == '`' -> "`"
            else -> null
        }
        val end = mark?.let { text.indexOf(it, at + it.length) } ?: -1
        val unclosed = end < 0
        val empty = mark != null && end == at + mark.length
        if (mark == null || unclosed || empty) {
            plain.append(text[at])
            at += 1
            continue
        }
        flush()
        val inner = text.substring(at + mark.length, end)
        out.add(if (mark == "`") Span(inner, code = true) else Span(inner, bold = true))
        at = end + mark.length
    }
    flush()
    return out
}

/** A paragraph's pieces as styled text. */
private fun styled(text: String): AnnotatedString = buildAnnotatedString {
    for (span in spans(text)) {
        val style = when {
            span.code -> SpanStyle(fontFamily = FontFamily.Monospace)
            span.bold -> SpanStyle(fontWeight = FontWeight.Bold)
            else -> SpanStyle()
        }
        withStyle(style) { append(span.text) }
    }
}

/**
 * Show a Markdown text: headings, code blocks (monospace, scrolling sideways) and paragraphs
 * with `code` and **bold**.
 *
 * @param markdown The text.
 * @param modifier For the column of blocks.
 */
@Composable
fun Markdown(markdown: String, modifier: Modifier = Modifier) {
    val parsed = remember(markdown) { blocks(markdown) }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        for (block in parsed) {
            when (block) {
                is Block.Heading -> Text(
                    block.text,
                    style = if (block.level <= 2) {
                        MaterialTheme.typography.titleMedium
                    } else {
                        MaterialTheme.typography.titleSmall
                    },
                )
                is Block.Code -> Text(
                    block.text,
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                    softWrap = false,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(6.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant)
                        .horizontalScroll(rememberScrollState())
                        .padding(8.dp),
                )
                is Block.Paragraph -> Text(styled(block.text), style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}
