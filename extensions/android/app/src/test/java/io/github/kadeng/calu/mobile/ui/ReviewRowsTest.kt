package io.github.kadeng.calu.mobile.ui

import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.chat.FileDiff
import io.github.kadeng.calu.mobile.chat.LineKind
import io.github.kadeng.calu.mobile.review.Change
import io.github.kadeng.calu.mobile.review.ReviewFile
import io.github.kadeng.calu.mobile.review.SentComment
import io.github.kadeng.calu.mobile.testing.reviewFile
import org.junit.Assert.assertEquals
import org.junit.Test

class ReviewRowsTest {
    /** What a row shows, in short. */
    private fun shown(row: ReviewRow): String = when (row) {
        is ReviewRow.Head -> "# ${row.file.path}"
        is ReviewRow.Gap -> "…"
        is ReviewRow.Line -> row.line.text
        is ReviewRow.Comment -> "> ${row.text}"
        is ReviewRow.Note -> "(${row.text})${if (row.canLoad) "!" else ""}"
    }

    @Test
    fun theFilesStandBelowOneAnotherWithTheCommentsAtTheirLines() {
        val lines = (1..20).map { "l$it" }
        val changed = lines.toMutableList().also { it[1] = "two"; it[17] = "eighteen" }
        val long = reviewFile("a.py", lines.joinToString("\n"), changed.joinToString("\n"))
        val same = reviewFile("b.py", null, "two")
        val comment = SentComment("a.py", DiffLine(LineKind.ADDED, "two", null, 2), "Why?")
        assertEquals(
            listOf("# a.py", "l1", "l2", "two", "> Why?", "l3", "l4", "l5", "…", "l15", "l16", "l17", "l18", "eighteen", "l19", "l20", "# b.py", "two"),
            reviewRows(Change(listOf(long, same), 0), listOf(comment)).map(::shown),
        )
    }

    @Test
    fun aFileWithoutLinesSaysWhy() {
        val none = FileDiff("x", emptyList(), 0, 0, created = false, cut = false)
        val file = ReviewFile("x", null, "changed", "1", "2", none)
        val rows = reviewRows(
            Change(listOf(file.copy(tooLarge = true), file.copy(binary = true), file.copy(diff = none.copy(cut = true)), file), 0),
            emptyList(),
        ).filterIsInstance<ReviewRow.Note>().map(::shown)
        assertEquals(
            listOf("(This file is too large to show.)", "(This file is not a text.)", "(Show the rest of this file)!", "(No line changed.)"),
            rows,
        )
    }

    @Test
    fun theSummariesCountFilesAndLines() {
        val new = reviewFile("new.py", null, "1\n2\n")
        val gone = reviewFile("gone.py", "1\n", null)
        assertEquals("2 files +2 −1", changeSummary(Change(listOf(new, gone), 0)))
        assertEquals("1 file +2", changeSummary(Change(listOf(new), 0)))
        assertEquals("4 files −1", changeSummary(Change(listOf(gone), 3)))
        assertEquals("new +2", fileSummary(new))
        assertEquals("deleted −1", fileSummary(gone))
        assertEquals("renamed from old.py +2", fileSummary(new.copy(status = "renamed", oldPath = "old.py")))
        assertEquals("gone.py, removed line 1", lineLabel(gone, gone.diff.hunks.single().single()))
        assertEquals("new.py, line 2", lineLabel(new, new.diff.hunks.single().last()))
    }

    @Test
    fun aLineIsAsWideAsItIsDrawn() {
        assertEquals(3, columns("a b"))
        assertEquals(9, columns("\tx"))
        assertEquals(4, columns("日本"))
        // Drawn as "a⟦RLO⟧⟦PDF⟧b": the two brackets of a sign may be wide.
        assertEquals(16, columns("a\u202E\u202Cb"))
    }
}
