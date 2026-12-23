package io.github.kadeng.calu.mobile.review

import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.chat.FileDiff
import io.github.kadeng.calu.mobile.chat.LineKind
import io.github.kadeng.calu.mobile.rpc.RpcClient
import io.github.kadeng.calu.mobile.rpc.intOf
import io.github.kadeng.calu.mobile.rpc.textOf
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/** The bridge's capability "it shows commits and diffs and takes comments on them" (`ide.git.*`). */
const val GIT = "git"

/**
 * One commit of the log.
 *
 * @property id Its full id.
 * @property time When it was committed, in seconds since the epoch.
 */
data class CommitInfo(val id: String, val subject: String, val author: String, val time: Long)

/**
 * The newest commits of the branch the session's project is on.
 *
 * @property branch The branch; null if a single commit is checked out.
 * @property uncommitted How many files have changes that no commit holds.
 * @property more True if older commits follow.
 */
data class CommitLog(val branch: String?, val uncommitted: Int, val commits: List<CommitInfo>, val more: Boolean)

/**
 * One file of a change.
 *
 * @property oldPath Its path before the change if that was another one, else null.
 * @property status "added", "deleted", "renamed", "type" (e.g. a link became a file) or "changed".
 * @property old Names its content before the change for the bridge; null for a new file and for a submodule.
 * @property new Names its content after the change; null for a deleted file, for a submodule,
 *   and for an untracked file that is too large to be compared.
 * @property diff Its changed lines; [FileDiff.cut] if the bridge left some of them out.
 * @property binary True if it is no text, so that [diff] has no lines.
 * @property tooLarge True if it is too large to be compared.
 */
data class ReviewFile(
    val path: String,
    val oldPath: String?,
    val status: String,
    val old: String?,
    val new: String?,
    val diff: FileDiff,
    val binary: Boolean = false,
    val tooLarge: Boolean = false,
)

/**
 * All files of one commit or of the uncommitted changes.
 *
 * @property leftOut How many files the bridge did not list, because the change has too many.
 */
data class Change(val files: List<ReviewFile>, val leftOut: Int)

/**
 * What the review asks of a connection, about the project of the attached session.
 * [BridgeReview] is `calu ide`; tests script one. Every method throws
 * [io.github.kadeng.calu.mobile.rpc.RpcError] if the bridge refuses, e.g. because the
 * directory is in no git repository, and [io.github.kadeng.calu.mobile.rpc.RpcClosed] if the
 * connection ended.
 */
interface Review {
    /** Read at most [limit] commits, without the [skip] newest ones. */
    suspend fun log(limit: Int, skip: Int): CommitLog

    /** Read what the commit with the id [commit] changed; null for the uncommitted changes. */
    suspend fun change(commit: String?): Change

    /** Read the diff of a file whose diff was cut, with more of its lines. A very long one is still cut. */
    suspend fun whole(file: ReviewFile): ReviewFile

    /**
     * Send a comment on a line into the session's chat. It reaches the agent as a message of the
     * user that quotes the line as the diff showed it.
     *
     * @param commit The commit the diff belongs to; null for the uncommitted changes.
     * @param line A line of the diff of [file].
     * @param text What the user wrote.
     */
    suspend fun comment(commit: String?, file: ReviewFile, line: DiffLine, text: String)
}

/**
 * [Review] over the bridge protocol of `calu ide` (`ide.git.*`, `calu.ide.reviewview`).
 *
 * @param rpc The JSON-RPC client of a running `calu ide`.
 */
class BridgeReview(private val rpc: RpcClient) : Review {
    override suspend fun log(limit: Int, skip: Int): CommitLog {
        val answer = ask(
            "ide.git.log",
            buildJsonObject {
                put("limit", limit)
                put("skip", skip)
            },
        )
        val commits = answer.objects("commits").map { row ->
            CommitInfo(row.textOf("id"), row.textOf("subject"), row.textOf("author"), row.longOf("time"))
        }
        return CommitLog(answer.nameOf("branch"), answer.intOf("uncommitted"), commits, answer.isTrue("more"))
    }

    override suspend fun change(commit: String?): Change {
        val answer = ask("ide.git.diff", buildJsonObject { put("commit", commit) })
        return Change(answer.objects("files").map(::file), answer.intOf("left_out"))
    }

    override suspend fun whole(file: ReviewFile): ReviewFile {
        val answer = ask(
            "ide.git.file",
            buildJsonObject {
                put("old", file.old)
                put("new", file.new)
            },
        )
        return file.copy(diff = diff(file.path, file.old == null, answer), binary = answer.isTrue("binary"))
    }

    override suspend fun comment(commit: String?, file: ReviewFile, line: DiffLine, text: String) {
        ask(
            "ide.git.comment",
            buildJsonObject {
                put("commit", commit)
                put("path", file.path)
                put("old", file.old)
                put("new", file.new)
                put("side", if (line.newNumber == null) "before" else "after")
                put("line", line.newNumber ?: line.oldNumber)
                put("text", text)
            },
        )
    }

    private suspend fun ask(method: String, params: JsonObject): JsonObject =
        rpc.request(method, params) as? JsonObject ?: JsonObject(emptyMap())

    private fun file(row: JsonObject): ReviewFile {
        val lines = row["diff"] as? JsonObject ?: JsonObject(emptyMap())
        val old = row.nameOf("old")
        return ReviewFile(
            path = row.textOf("path"),
            oldPath = row.nameOf("old_path"),
            status = row.textOf("status"),
            old = old,
            new = row.nameOf("new"),
            diff = diff(row.textOf("path"), created = row.textOf("status") == "added", lines),
            binary = lines.isTrue("binary"),
            tooLarge = row.isTrue("too_large"),
        )
    }

    /** Give each line of the bridge's hunks its kind and its numbers. */
    private fun diff(path: String, created: Boolean, row: JsonObject): FileDiff {
        val hunks = row.objects("hunks").map { hunk ->
            var old = hunk.intOf("old_start")
            var new = hunk.intOf("new_start")
            (hunk["lines"] as? JsonArray).orEmpty().mapNotNull { (it as? JsonPrimitive)?.content }.map { line ->
                val text = line.drop(1)
                when (line.firstOrNull()) {
                    '+' -> DiffLine(LineKind.ADDED, text, null, new++)
                    '-' -> DiffLine(LineKind.REMOVED, text, old++, null)
                    else -> DiffLine(LineKind.SAME, text, old++, new++)
                }
            }
        }
        return FileDiff(path, hunks, row.intOf("added"), row.intOf("removed"), created, row.isTrue("cut"))
    }
}

private fun JsonObject.objects(key: String): List<JsonObject> =
    (this[key] as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }

private fun JsonObject.isTrue(key: String): Boolean = (this[key] as? JsonPrimitive)?.booleanOrNull ?: false

private fun JsonObject.longOf(key: String): Long = (this[key] as? JsonPrimitive)?.longOrNull ?: 0

/** A string member that names something; null if it is missing, null or empty. */
private fun JsonObject.nameOf(key: String): String? = textOf(key).ifEmpty { null }
