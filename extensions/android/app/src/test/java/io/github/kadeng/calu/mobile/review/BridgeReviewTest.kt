package io.github.kadeng.calu.mobile.review

import io.github.kadeng.calu.mobile.chat.DiffLine
import io.github.kadeng.calu.mobile.chat.LineKind
import io.github.kadeng.calu.mobile.chat.fileDiff
import io.github.kadeng.calu.mobile.herd.ScriptedBridge
import io.github.kadeng.calu.mobile.rpc.RpcError
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class BridgeReviewTest {
    @Test
    fun theLogIsReadInPages() = runTest {
        val bridge = ScriptedBridge(
            mapOf(
                "ide.git.log" to
                    """{"branch":null,"uncommitted":2,"more":true,"commits":[{"id":"ab","subject":"Add","author":"Ada","time":1766000000}]}""",
            ),
        )
        val log = BridgeReview(bridge.rpc).log(limit = 5, skip = 10)
        assertEquals(CommitLog(null, 2, listOf(CommitInfo("ab", "Add", "Ada", 1766000000)), more = true), log)
        assertEquals("""{"limit":5,"skip":10}""", bridge.requests.single().second.toString())
    }

    @Test
    fun theLinesOfAHunkGetTheNumbersOfBothSides() = runTest {
        val bridge = ScriptedBridge(
            mapOf(
                "ide.git.diff" to
                    """
                    {"left_out":3,"files":[
                     {"path":"b.py","old_path":"a.py","status":"renamed","old":"1","new":"2","too_large":false,
                      "diff":{"added":2,"removed":1,"binary":false,"cut":true,"hunks":[
                       {"old_start":4,"new_start":9,"lines":[" same","-old","+new","+- dash","  indented"]}]}},
                     {"path":"logo.png","old_path":null,"status":"added","old":null,"new":"3","too_large":true,
                      "diff":{"added":0,"removed":0,"binary":true,"cut":false,"hunks":[]}}]}
                    """.trimIndent().replace("\n", ""),
            ),
        )
        val change = BridgeReview(bridge.rpc).change(null)
        assertEquals("""{"commit":null}""", bridge.requests.single().second.toString())
        assertEquals(3, change.leftOut)
        val (renamed, logo) = change.files
        assertEquals(listOf("b.py", "a.py", "renamed"), listOf(renamed.path, renamed.oldPath, renamed.status))
        assertTrue(renamed.diff.cut)
        assertEquals(
            listOf(
                DiffLine(LineKind.SAME, "same", 4, 9),
                DiffLine(LineKind.REMOVED, "old", 5, null),
                DiffLine(LineKind.ADDED, "new", null, 10),
                DiffLine(LineKind.ADDED, "- dash", null, 11),
                DiffLine(LineKind.SAME, " indented", 6, 12),
            ),
            renamed.diff.hunks.single(),
        )
        assertTrue(logo.binary && logo.tooLarge && logo.diff.created)
        assertNull(logo.old)
    }

    @Test
    fun aCommentNamesTheLineOnItsOwnSideAndTheContentsTheUserSaw() = runTest {
        val bridge = ScriptedBridge(mapOf("ide.git.comment" to """{"comment":{}}"""))
        val review = BridgeReview(bridge.rpc)
        val file = ReviewFile("a.py", null, "changed", "1", "2", fileDiff("a.py", "x", "y"))
        review.comment("c0", file, DiffLine(LineKind.REMOVED, "x", 7, null), "Why?")
        review.comment(null, file, DiffLine(LineKind.SAME, "z", 8, 9), "And \"this\"?")
        assertEquals(
            listOf(
                """{"commit":"c0","path":"a.py","old":"1","new":"2","side":"before","line":7,"text":"Why?"}""",
                """{"commit":null,"path":"a.py","old":"1","new":"2","side":"after","line":9,"text":"And \"this\"?"}""",
            ),
            bridge.requests.map { it.second.toString() },
        )
    }

    @Test
    fun aRefusalOfTheBridgeReachesTheCaller() = runTest {
        val bridge = ScriptedBridge(mapOf("ide.git.log" to """{"code":-32040,"message":"not a git repository"}"""))
        val failure = runCatching { BridgeReview(bridge.rpc).log(1, 0) }.exceptionOrNull()
        assertEquals("not a git repository", (failure as RpcError).message)
    }
}
