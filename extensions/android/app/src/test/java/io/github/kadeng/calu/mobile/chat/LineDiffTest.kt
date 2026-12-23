package io.github.kadeng.calu.mobile.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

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

    /**
     * A text of [count] lines, "line 1", "line 2" and so on, with a line break at its end.
     * [change] gets a line's number and returns the text that replaces the line, or null to keep it.
     */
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
    fun aChangeWithMoreDifferencesThanTheSearchLooksForIsRemovedAndAddedInOnePiece() {
        // 600 old lines, a line both contents have, 600 more: 2400 changed lines.
        fun content(word: String) =
            ((1..600).map { "$word $it" } + "kept" + (601..1200).map { "$word $it" } + "shared").joinToString("\n", postfix = "\n")

        val diff = fileDiff("big.txt", content("old"), content("new"), maxLines = 5000)

        // The line in the middle is not looked for any more; the common end still is.
        assertEquals(1201, diff.added)
        assertEquals(1201, diff.removed)
        val hunk = diff.hunks.single()
        assertEquals(LineKind.REMOVED, hunk[1200].kind)
        assertEquals(LineKind.ADDED, hunk[1201].kind)
        assertEquals(" shared 1202/1202", shown(hunk).last())

        // With fewer differences than the limit the same shape keeps its middle line.
        fun small(word: String) =
            ((1..200).map { "$word $it" } + "kept" + (201..400).map { "$word $it" }).joinToString("\n", postfix = "\n")
        val searched = fileDiff("big.txt", small("old"), small("new"), maxLines = 5000)
        assertEquals(400 to 400, searched.added to searched.removed)
        assertEquals(" kept 201/201", shown(searched.hunks.single())[400])
    }

    @Test
    fun twoSmallEditsFarApartInALargeFileAreShownAsTwoSmallEdits() {
        // The size of the files does not matter, only the number of changed lines.
        val before = numbered(20_000)
        val after = numbered(20_000) { if (it == 3 || it == 19_990) "changed $it" else null }

        val diff = fileDiff("large.txt", before, after, context = 1)

        assertEquals(2 to 2, diff.added to diff.removed)
        assertEquals(
            listOf(
                listOf(" line 2 2/2", "-line 3 3/.", "+changed 3 ./3", " line 4 4/4"),
                listOf(" line 19989 19989/19989", "-line 19990 19990/.", "+changed 19990 ./19990", " line 19991 19991/19991"),
            ),
            diff.hunks.map(::shown),
        )
    }

    @Test
    fun theRemovedLinesOfAPlaceComeBeforeItsAddedLines() {
        val diff = fileDiff("a.txt", "top\na\nb\nc\nend\n", "top\nx\ny\nz\nw\nend\n")

        assertEquals(
            listOf(" top 1/1", "-a 2/.", "-b 3/.", "-c 4/.", "+x ./2", "+y ./3", "+z ./4", "+w ./5", " end 5/6"),
            shown(diff.hunks.single()),
        )
    }

    /**
     * The length of the longest common subsequence of two lists: the most lines they share in
     * the same order, with other lines allowed between them. The reference for the fewest changes.
     */
    private fun commonLines(old: List<String>, new: List<String>): Int {
        val common = Array(old.size + 1) { IntArray(new.size + 1) }
        for (i in old.indices.reversed()) {
            for (j in new.indices.reversed()) {
                common[i][j] = if (old[i] == new[j]) common[i + 1][j + 1] + 1 else maxOf(common[i + 1][j], common[i][j + 1])
            }
        }
        return common[0][0]
    }

    @Test
    fun aDiffRebuildsBothContentsAndHasNoMoreChangesThanNeeded() {
        // Few distinct lines, so that lines repeat and many ways lead from one content to the other.
        val random = Random(20261219)
        repeat(300) {
            val old = List(random.nextInt(0, 25)) { "line ${random.nextInt(4)}" }
            val new = List(random.nextInt(0, 25)) { "line ${random.nextInt(4)}" }

            val diff = fileDiff("r.txt", old.joinToString("") { "$it\n" }, new.joinToString("") { "$it\n" }, context = 100)

            val lines = diff.hunks.flatten()
            if (old != new) {
                assertEquals(old, lines.filter { it.kind != LineKind.ADDED }.map { it.text })
                assertEquals(new, lines.filter { it.kind != LineKind.REMOVED }.map { it.text })
                assertEquals((1..old.size).toList(), lines.mapNotNull { it.oldNumber })
                assertEquals((1..new.size).toList(), lines.mapNotNull { it.newNumber })
            }
            val kept = commonLines(old, new)
            assertEquals("$old -> $new", old.size - kept to new.size - kept, diff.removed to diff.added)
        }
    }

    @Test
    fun windowsLineEndsAreLeftOutUnlessTheyDiffer() {
        // Every line of both contents ends with a carriage return: it is nothing to show.
        val windows = fileDiff("w.txt", "a\r\nb\r\n", "a\r\nc\r\n", context = 1)
        assertEquals(listOf(" a 1/1", "-b 2/.", "+c ./2"), shown(windows.hunks.single()))

        // An edit that changes the line ends changes every line, and the diff shows how.
        val converted = fileDiff("w.txt", "a\r\nb\r\n", "a\nb\n")
        assertEquals(listOf("-a␍ 1/.", "-b␍ 2/.", "+a ./1", "+b ./2"), shown(converted.hunks.single()))

        // One line of a file without them got one.
        val mixed = fileDiff("w.txt", "a\nb\nc\n", "a\nb\r\nc\n", context = 1)
        assertEquals(listOf(" a 1/1", "-b 2/.", "+b␍ ./2", " c 3/3"), shown(mixed.hunks.single()))
        // A carriage return inside a line is no line end.
        assertEquals(listOf("-x\ry 1/.", "+z ./1"), shown(fileDiff("w.txt", "x\ry\n", "z\n").hunks.single()))
        // A last line without a line break has no carriage return and is still of such a file.
        val open = fileDiff("w.txt", "a\r\nb", "a\r\nc", context = 1)
        assertEquals(listOf(" a 1/1", "-b 2/.", "+c ./2"), shown(open.hunks.single()))
        // A new file with Windows line ends shows none of them.
        assertEquals(listOf("+a ./1", "+b ./2"), shown(fileDiff("w.txt", "", "a\r\nb\r\n").hunks.single()))
    }

    @Test
    fun theSearchFindsAChangeOfExactlyAsManyLinesAsItLooksFor() {
        // 500 lines replaced are 1000 changed lines: the line between the two halves is kept.
        fun content(word: String, half: Int) =
            ((1..half).map { "$word $it" } + "kept" + (1..half).map { "$word more $it" }).joinToString("\n", postfix = "\n")
        val half = MAX_DIFFERENCES / 4

        val within = fileDiff("big.txt", content("old", half), content("new", half), maxLines = 5000)
        assertEquals(2 * half to 2 * half, within.added to within.removed)
        assertEquals(LineKind.SAME, within.hunks.single()[2 * half].kind)

        // Four changed lines more: the search gives up, and "kept" is not looked for.
        val beyond = fileDiff("big.txt", content("old", half + 1), content("new", half + 1), maxLines = 5000)
        assertEquals(2 * half + 3 to 2 * half + 3, beyond.added to beyond.removed)
    }
}
