package io.github.kadeng.calu.mobile.chat

/** The most lines of one file's diff the app keeps; a longer diff is cut after them. */
const val MAX_DIFF_LINES = 400

/**
 * The most removed and added lines the comparison of two files looks for. A change with more
 * of them is shown as its old lines removed and its new lines added, in one piece.
 */
const val MAX_DIFFERENCES = 1000

/** The sign that stands for a carriage return at the end of a diff's line. */
const val CARRIAGE_RETURN_SIGN = "␍"

/** What a line of a diff is. */
enum class LineKind { SAME, ADDED, REMOVED }

/**
 * One line of a diff.
 *
 * @property text The line, without its line break; see [fileDiff] for a carriage return at
 *   its end.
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
 * The lines both contents begin with and the lines both end with are unchanged. For the
 * middle between them the fewest removed and added lines are searched that turn the old one
 * into the new one, so that lines which stay between two changes are shown as unchanged. If
 * the middle needs more than [MAX_DIFFERENCES] of them, all of its old lines count as
 * removed and all of its new lines as added.
 *
 * A line break at the end of a content makes no line of its own, so a content with and
 * without it compare as equal. Lines are split at line feeds only. If every line break of
 * both contents is a carriage return with a line feed (a file with Windows line ends), the
 * carriage returns are left out. Otherwise one at the end of a line is part of the line, and the diff shows
 * it as [CARRIAGE_RETURN_SIGN]: two lines that differ only in it would look the same.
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
    var old = linesOf(before)
    var new = linesOf(after)
    if (windowsLineEnds(before, old) && windowsLineEnds(after, new)) {
        old = old.map { it.removeSuffix("\r") }
        new = new.map { it.removeSuffix("\r") }
    }

    /** A line as the diff shows it. */
    fun shown(line: String) = if (line.endsWith('\r')) line.dropLast(1) + CARRIAGE_RETURN_SIGN else line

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
            LineKind.SAME -> DiffLine(kind, shown(old[oldAt]), ++oldAt, ++newAt)
            LineKind.REMOVED -> DiffLine(kind, shown(old[oldAt]), ++oldAt, null)
            LineKind.ADDED -> DiffLine(kind, shown(new[newAt]), null, ++newAt)
        }
    }

    /** The unchanged line that is [steps] lines before the middle (1 is the line just before it). */
    fun before(steps: Int): DiffLine? =
        (head - steps).takeIf { it >= 0 }?.let { DiffLine(LineKind.SAME, shown(old[it]), it + 1, it + 1) }

    /** The unchanged line that is [steps] lines after the middle (1 is the line just after it). */
    fun after(steps: Int): DiffLine? = (steps - 1).takeIf { it < tail }?.let {
        DiffLine(LineKind.SAME, shown(old[old.size - tail + it]), old.size - tail + it + 1, new.size - tail + it + 1)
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

/**
 * Whether every line break of [text] is a carriage return with a line feed. A last line
 * without a line break has none of its own and does not count.
 *
 * @param lines The lines of [text], as [linesOf] gives them.
 */
private fun windowsLineEnds(text: String, lines: List<String>): Boolean {
    val ended = if (text.endsWith("\n")) lines else lines.dropLast(1)
    return ended.all { it.endsWith('\r') }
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
    val steps = if (old.isEmpty() || new.isEmpty()) null else fewestChanges(old, new)
    if (steps == null) return List(old.size) { LineKind.REMOVED } + List(new.size) { LineKind.ADDED }
    // Within one changed place the search may mix removed and added lines; a diff lists the
    // removed ones first.
    val kinds = ArrayList<LineKind>(steps.size)
    var at = 0
    while (at < steps.size) {
        if (steps[at] == LineKind.SAME) {
            kinds.add(LineKind.SAME)
            at += 1
            continue
        }
        var end = at
        while (end < steps.size && steps[end] != LineKind.SAME) end += 1
        val removed = (at until end).count { steps[it] == LineKind.REMOVED }
        repeat(removed) { kinds.add(LineKind.REMOVED) }
        repeat(end - at - removed) { kinds.add(LineKind.ADDED) }
        at = end
    }
    return kinds
}

/**
 * Find a shortest way to turn [old] into [new] by removing and adding lines (Myers, "An
 * O(ND) Difference Algorithm", 1986). Its cost grows with the number of changed lines and
 * not with the size of the files, so two small edits far apart in a large file are found.
 *
 * A path is a walk from (0, 0) to (old.size, new.size): a step right removes a line of
 * `old`, a step down adds a line of `new`, a diagonal step keeps a line both have. Round `d`
 * finds, for each diagonal `k = i - j`, how far a path with `d` changes gets.
 *
 * @return One kind per step of the way, or null if it has more than [MAX_DIFFERENCES] changes.
 */
private fun fewestChanges(old: List<String>, new: List<String>): List<LineKind>? {
    val limit = minOf(old.size + new.size, MAX_DIFFERENCES)
    // reach[limit + k]: the `i` the best path on diagonal k has reached; -1 if no path is there.
    val reach = IntArray(2 * limit + 1) { -1 }
    // before[d][d + k]: `reach` of diagonal k as round d found it; round d reads k - 1 and k + 1.
    val before = ArrayList<IntArray>()

    /**
     * Where a path with `d` changes that ends on diagonal `k` begins its last run of kept
     * lines: `i` after its last change, and whether that change added a line. Null if no
     * such path exists.
     */
    fun arrive(seen: IntArray, base: Int, d: Int, k: Int): Pair<Int, Boolean>? {
        val right = if (k > -d) seen[base + k - 1] else -1
        val down = if (k < d) seen[base + k + 1] else -1
        val canRemove = right in 0 until old.size
        val canAdd = down >= 0 && down - (k + 1) < new.size
        return when {
            canAdd && (!canRemove || right < down) -> down to true
            canRemove -> right + 1 to false
            else -> null
        }
    }

    for (d in 0..limit) {
        before.add(reach.copyOfRange(limit - d, limit + d + 1))
        for (k in -d..d step 2) {
            var i = if (d == 0) 0 else arrive(reach, limit, d, k)?.first ?: -1
            if (i < 0) {
                reach[limit + k] = -1
                continue
            }
            while (i < old.size && i - k < new.size && old[i] == new[i - k]) i += 1
            reach[limit + k] = i
            if (i == old.size && i - k == new.size) return walkBack(before, d, k, i, ::arrive)
        }
    }
    return null
}

/**
 * Read the way of [fewestChanges] from its end back to its beginning.
 *
 * @param before Per round, what the round saw of the round before it.
 * @param rounds The number of changes of the way.
 * @param diagonal The diagonal the way ends on.
 * @param end The `i` the way ends at.
 * @param arrive The choice each round made, as [fewestChanges] defines it.
 */
private fun walkBack(
    before: List<IntArray>,
    rounds: Int,
    diagonal: Int,
    end: Int,
    arrive: (IntArray, Int, Int, Int) -> Pair<Int, Boolean>?,
): List<LineKind> {
    val steps = ArrayList<LineKind>()
    var i = end
    var k = diagonal
    for (d in rounds downTo 1) {
        val (from, added) = checkNotNull(arrive(before[d], d, d, k)) { "round $d has no path on diagonal $k" }
        repeat(i - from) { steps.add(LineKind.SAME) }
        steps.add(if (added) LineKind.ADDED else LineKind.REMOVED)
        i = if (added) from else from - 1
        k += if (added) 1 else -1
    }
    repeat(i) { steps.add(LineKind.SAME) }
    return steps.asReversed()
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
