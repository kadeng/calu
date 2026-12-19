package io.github.kadeng.calu.mobile.chat

/** The most lines of one file's diff the app keeps; a longer diff is cut after them. */
const val MAX_DIFF_LINES = 400

/**
 * The most cells of the table that compares the changed middle of two files. Beyond it the
 * middle is shown as removed and added in one piece.
 */
const val MAX_COMPARE_CELLS = 1_000_000

/** What a line of a diff is. */
enum class LineKind { SAME, ADDED, REMOVED }

/**
 * One line of a diff.
 *
 * @property text The line, without its line break.
 * @property oldNumber Its 1-based number in the content before the edit; null for an added line.
 * @property newNumber Its 1-based number in the content after the edit; null for a removed line.
 */
data class DiffLine(val kind: LineKind, val text: String, val oldNumber: Int?, val newNumber: Int?)

/**
 * The diff of one file, as the chat shows it: the changed lines with a few unchanged lines
 * around them.
 *
 * @property path The file, as calu names it.
 * @property hunks The changed regions in file order, each a run of lines that follow one
 *   another in the file. Empty if the two contents have the same lines.
 * @property added How many lines the edit adds, in the whole file.
 * @property removed How many lines the edit removes, in the whole file.
 * @property created True if the file had no content before the edit.
 * @property cut True if the diff was longer than the app keeps and [hunks] hold only its beginning.
 */
data class FileDiff(
    val path: String,
    val hunks: List<List<DiffLine>>,
    val added: Int,
    val removed: Int,
    val created: Boolean,
    val cut: Boolean,
)

/**
 * Compare two contents of a file line by line.
 *
 * The lines both contents begin with and the lines both end with are unchanged. The middle
 * between them is compared by its longest common subsequence of lines, so that lines which
 * stay between two changes are shown as unchanged. A middle with more than
 * [MAX_COMPARE_CELLS] pairs of lines is not compared: all of its old lines count as removed
 * and all of its new lines as added.
 *
 * A line break at the end of a content makes no line of its own, so a content with and
 * without it compare as equal.
 *
 * @param path The file's name for [FileDiff.path].
 * @param before The content before the edit; "" for a new file.
 * @param after The content after the edit.
 * @param context How many unchanged lines are kept before and after a change. Two changes
 *   with at most twice as many unchanged lines between them share a hunk.
 * @param maxLines The most lines kept in all hunks together.
 * @return The diff.
 */
fun fileDiff(
    path: String,
    before: String,
    after: String,
    context: Int = 3,
    maxLines: Int = MAX_DIFF_LINES,
): FileDiff {
    val old = linesOf(before)
    val new = linesOf(after)
    var head = 0
    while (head < old.size && head < new.size && old[head] == new[head]) head += 1
    var tail = 0
    while (tail < old.size - head && tail < new.size - head && old[old.size - 1 - tail] == new[new.size - 1 - tail]) {
        tail += 1
    }
    val kinds = compare(old.subList(head, old.size - tail), new.subList(head, new.size - tail))
    var oldAt = head
    var newAt = head
    val middle = kinds.map { kind ->
        when (kind) {
            LineKind.SAME -> DiffLine(kind, old[oldAt], ++oldAt, ++newAt)
            LineKind.REMOVED -> DiffLine(kind, old[oldAt], ++oldAt, null)
            LineKind.ADDED -> DiffLine(kind, new[newAt], null, ++newAt)
        }
    }

    /** The unchanged line that is [steps] lines before the middle (1 is the line just before it). */
    fun before(steps: Int): DiffLine? =
        (head - steps).takeIf { it >= 0 }?.let { DiffLine(LineKind.SAME, old[it], it + 1, it + 1) }

    /** The unchanged line that is [steps] lines after the middle (1 is the line just after it). */
    fun after(steps: Int): DiffLine? = (steps - 1).takeIf { it < tail }?.let {
        DiffLine(LineKind.SAME, old[old.size - tail + it], old.size - tail + it + 1, new.size - tail + it + 1)
    }

    val hunks = mutableListOf<List<DiffLine>>()
    var kept = 0
    var cut = false
    for ((first, last) in changedRuns(kinds, context)) {
        val lines = mutableListOf<DiffLine>()
        for (steps in context downTo 1) {
            val at = first - steps
            (if (at >= 0) middle[at] else before(-at))?.let(lines::add)
        }
        lines.addAll(middle.subList(first, last + 1))
        for (steps in 1..context) {
            val at = last + steps
            (if (at < middle.size) middle[at] else after(at - middle.size + 1))?.let(lines::add)
        }
        if (kept + lines.size > maxLines) {
            cut = true
            if (maxLines > kept) hunks.add(lines.take(maxLines - kept))
            break
        }
        kept += lines.size
        hunks.add(lines)
    }
    return FileDiff(
        path = path,
        hunks = hunks,
        added = kinds.count { it == LineKind.ADDED },
        removed = kinds.count { it == LineKind.REMOVED },
        created = before.isEmpty(),
        cut = cut,
    )
}

/** The lines of a text; a line break at its end makes no empty last line. */
private fun linesOf(text: String): List<String> {
    if (text.isEmpty()) return emptyList()
    val lines = text.split("\n")
    return if (lines.last().isEmpty()) lines.dropLast(1) else lines
}

/**
 * Say for two runs of lines which are kept, removed and added, in the order a diff lists
 * them: a removed line before the added lines of the same place.
 *
 * @return One kind per line of the result; the SAME and REMOVED ones in order are [old], the
 *   SAME and ADDED ones in order are [new].
 */
private fun compare(old: List<String>, new: List<String>): List<LineKind> {
    val whole = List(old.size) { LineKind.REMOVED } + List(new.size) { LineKind.ADDED }
    if (old.isEmpty() || new.isEmpty() || old.size.toLong() * new.size > MAX_COMPARE_CELLS) return whole
    // common[i][j]: the length of the longest common subsequence of old[i..] and new[j..].
    val width = new.size + 1
    val common = IntArray((old.size + 1) * width)
    for (i in old.size - 1 downTo 0) {
        for (j in new.size - 1 downTo 0) {
            common[i * width + j] = if (old[i] == new[j]) {
                common[(i + 1) * width + j + 1] + 1
            } else {
                maxOf(common[(i + 1) * width + j], common[i * width + j + 1])
            }
        }
    }
    val kinds = ArrayList<LineKind>(old.size + new.size)
    var i = 0
    var j = 0
    while (i < old.size && j < new.size) {
        when {
            old[i] == new[j] -> {
                kinds.add(LineKind.SAME)
                i += 1
                j += 1
            }
            common[(i + 1) * width + j] >= common[i * width + j + 1] -> {
                kinds.add(LineKind.REMOVED)
                i += 1
            }
            else -> {
                kinds.add(LineKind.ADDED)
                j += 1
            }
        }
    }
    repeat(old.size - i) { kinds.add(LineKind.REMOVED) }
    repeat(new.size - j) { kinds.add(LineKind.ADDED) }
    return kinds
}

/**
 * Group the changed lines of a comparison into the runs that become hunks.
 *
 * @param kinds The comparison.
 * @param context The unchanged lines a hunk keeps around a change.
 * @return The first and last index of each run, in order. A run begins and ends with a
 *   changed line; inside it no more than twice [context] unchanged lines follow one another.
 */
private fun changedRuns(kinds: List<LineKind>, context: Int): List<Pair<Int, Int>> {
    val runs = mutableListOf<Pair<Int, Int>>()
    var first = -1
    var last = -1
    for ((at, kind) in kinds.withIndex()) {
        if (kind == LineKind.SAME) continue
        if (first >= 0 && at - last - 1 > 2 * context) {
            runs.add(first to last)
            first = -1
        }
        if (first < 0) first = at
        last = at
    }
    if (first >= 0) runs.add(first to last)
    return runs
}
