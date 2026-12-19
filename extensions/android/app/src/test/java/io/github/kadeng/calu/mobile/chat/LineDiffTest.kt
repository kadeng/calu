package io.github.kadeng.calu.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LineDiffTest {
    /** A hunk as text: one line per diff line, marked " ", "+" or "-" and with both numbers. */
    private fun shown(hunk: List<DiffLine>): List<String> = hunk.map { line ->
        val mark = when (line.kind) {
            LineKind.SAME -> " "
            LineKind.ADDED -> "+"
            LineKind.REMOVED -> "-"
        }
        "$mark${line.text} ${line.oldNumber ?: "."}/${line.newNumber ?: "."}"
    }

    private fun numbered(count: Int, change: (Int) -> String? = { null }): String =
        (1..count).joinToString("\n", postfix = "\n") { change(it) ?: "line $it" }

    @Test
    fun aChangedLineIsShownWithTheLinesAroundIt() {
        val diff = fileDiff("a.txt", numbered(10), numbered(10) { if (it == 5) "five" else null }, context = 2)

        assertEquals(1, diff.hunks.size)
        assertEquals(
            listOf(" line 3 3/3", " line 4 4/4", "-line 5 5/.", "+five ./5", " line 6 6/6", " line 7 7/7"),
            shown(diff.hunks[0]),
        )
        assertEquals(1, diff.added)
        assertEquals(1, diff.removed)
        assertFalse(diff.created)
        assertFalse(diff.cut)
    }

    @Test
    fun twoChangesFarApartMakeTwoHunksAndCloseOnesShareOne() {
        val far = fileDiff("a.txt", numbered(30), numbered(30) { if (it == 5 || it == 25) "changed" else null }, context = 2)
        val close = fileDiff("a.txt", numbered(30), numbered(30) { if (it == 5 || it == 9) "changed" else null }, context = 2)

        assertEquals(listOf(3, 23), far.hunks.map { it.first().oldNumber })
        assertEquals(listOf(7, 27), far.hunks.map { it.last().oldNumber })
        // Lines 6 to 8 stay between the two changes: three lines, no more than twice the context.
        assertEquals(1, close.hunks.size)
        assertEquals(listOf(" line 6 6/6", " line 7 7/7", " line 8 8/8"), shown(close.hunks[0]).subList(4, 7))
    }

    @Test
    fun aLineThatStaysBetweenTwoChangesIsNotShownAsChanged() {
        val diff = fileDiff("a.txt", "a\nb\nc\n", "x\nb\ny\n")

        assertEquals(listOf("-a 1/.", "+x ./1", " b 2/2", "-c 3/.", "+y ./3"), shown(diff.hunks.single()))
    }

    @Test
    fun aNewFileIsAllAddedAndAnEmptiedFileAllRemoved() {
        val created = fileDiff("new.txt", "", "one\ntwo\n")
        val emptied = fileDiff("old.txt", "one\ntwo\n", "")

        assertTrue(created.created)
        assertEquals(listOf("+one ./1", "+two ./2"), shown(created.hunks.single()))
        assertEquals(2 to 0, created.added to created.removed)
        assertFalse(emptied.created)
        assertEquals(listOf("-one 1/.", "-two 2/."), shown(emptied.hunks.single()))
    }

    @Test
    fun insertedAndDeletedLinesShiftTheNumbersOfTheLinesAfterThem() {
        val inserted = fileDiff("a.txt", "a\nb\n", "a\nnew\nb\n", context = 1)
        val deleted = fileDiff("a.txt", "a\nold\nb\n", "a\nb\n", context = 1)

        assertEquals(listOf(" a 1/1", "+new ./2", " b 2/3"), shown(inserted.hunks.single()))
        assertEquals(listOf(" a 1/1", "-old 2/.", " b 3/2"), shown(deleted.hunks.single()))
    }

    @Test
    fun equalContentsHaveNoHunksAndALineBreakAtTheEndMakesNoDifference() {
        assertEquals(emptyList<List<DiffLine>>(), fileDiff("a.txt", "a\nb\n", "a\nb\n").hunks)
        assertEquals(emptyList<List<DiffLine>>(), fileDiff("a.txt", "a\nb", "a\nb\n").hunks)
    }

    @Test
    fun aLongDiffIsCutAndSaysSo() {
        val diff = fileDiff("big.txt", "", numbered(50), maxLines = 20)

        assertTrue(diff.cut)
        assertEquals(20, diff.hunks.sumOf { it.size })
        // The counts are those of the whole file, not of the part that is kept.
        assertEquals(50, diff.added)
    }

    @Test
    fun aMiddleTooLargeToCompareIsRemovedAndAddedInOnePiece() {
        val before = (1..1100).joinToString("\n") { "old $it" } + "\nshared\n"
        val after = (1..1100).joinToString("\n") { "new $it" } + "\nshared\n"

        val diff = fileDiff("big.txt", before, after, maxLines = 5000)

        assertEquals(1100, diff.added)
        assertEquals(1100, diff.removed)
        val hunk = diff.hunks.single()
        assertEquals(LineKind.REMOVED, hunk[1099].kind)
        assertEquals(LineKind.ADDED, hunk[1100].kind)
        assertEquals(" shared 1101/1101", shown(hunk).last())
    }
}
