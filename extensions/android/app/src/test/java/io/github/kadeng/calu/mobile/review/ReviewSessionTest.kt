package io.github.kadeng.calu.mobile.review

import io.github.kadeng.calu.mobile.rpc.RpcClosed
import io.github.kadeng.calu.mobile.testing.FakeReview
import io.github.kadeng.calu.mobile.testing.reviewFile
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

@OptIn(ExperimentalCoroutinesApi::class)
class ReviewSessionTest {
    private val server = FakeReview()
    private var online = true

    /**
     * A review of [server], connected while [online] is true, that has already asked for the
     * newest commits. A `server.failure` set before the call hits that request.
     */
    private fun TestScope.review() =
        ReviewSession(backgroundScope, { server.takeIf { online } }, {}).also {
            it.reload()
            runCurrent()
        }

    private fun commit(number: Int) = CommitInfo("id$number", "commit $number", "Ada", number.toLong())

    @Test
    fun olderCommitsFollowWithoutOnesThatAreListedAlready() = runTest {
        server.commits += (40 downTo 1).map(::commit)
        val review = review()
        assertEquals(COMMITS_PER_PAGE, review.state.log!!.commits.size)
        assertTrue(review.state.log!!.more)
        // The agent commits while the list is open: every commit moves down by one.
        server.commits.add(0, commit(41))
        review.more()
        review.more()
        runCurrent()
        assertEquals((40 downTo 1).map { "id$it" }, review.state.log!!.commits.map { it.id })
        assertEquals(false, review.state.log!!.more)
        assertEquals(false, review.state.loading)
    }

    @Test
    fun aCommentArrivesAndStaysAtItsLine() = runTest {
        val file = reviewFile("a.py", "one\ntwo\n", "one\n2\n")
        server.commits += commit(1)
        server.changes["id1"] = listOf(file)
        val review = review()
        review.show(commit(1))
        runCurrent()
        val line = review.state.shown!!.change!!.files.single().diff.hunks.single().last()

        review.write(file, line)
        review.send("  ")
        runCurrent()
        assertTrue(server.comments.isEmpty())
        server.gate = CompletableDeferred()
        review.send(" Why 2? ")
        review.send("twice")
        runCurrent()
        assertTrue(review.state.shown!!.draft!!.sending)
        server.gate!!.complete(Unit)
        runCurrent()

        assertEquals(listOf(FakeReview.Sent("id1", "a.py", line, "Why 2?")), server.comments)
        assertNull(review.state.shown!!.draft)
        assertEquals(listOf(SentComment("a.py", line, "Why 2?")), review.state.shown!!.comments)
    }

    @Test
    fun aCommentThatFailsKeepsItsDraftAndSaysWhy() = runTest {
        val file = reviewFile("a.py", null, "one\n")
        server.uncommitted = listOf(file)
        val review = review()
        review.show(null)
        runCurrent()
        review.write(file, file.diff.hunks.single().single())
        for ((failure, says) in listOf(
            IOException("no session runs") to "no session runs",
            RpcClosed("gone") to "The connection was lost. Try again when the app is connected.",
        )) {
            server.failure = failure
            review.send("Why?")
            runCurrent()
            assertEquals(says, review.state.shown!!.draft!!.failure)
            assertEquals(false, review.state.shown!!.draft!!.sending)
        }
        online = false
        review.send("Why?")
        runCurrent()
        assertEquals("Not connected.", review.state.shown!!.draft!!.failure)
        online = true
        review.send("Why?")
        runCurrent()
        assertNull(review.state.shown!!.draft)
        assertEquals(1, server.comments.size)
    }

    @Test
    fun anAnswerForAChangeThatWasLeftDoesNotShowInAnotherOne() = runTest {
        server.commits += listOf(commit(2), commit(1))
        server.changes["id1"] = listOf(reviewFile("one.py", null, "1\n"))
        server.changes["id2"] = listOf(reviewFile("two.py", null, "2\n"))
        val review = review()
        val slow = CompletableDeferred<Unit>()
        server.gate = slow
        review.show(commit(1))
        runCurrent()
        review.closeChange()
        server.gate = null
        review.show(commit(2))
        runCurrent()
        slow.complete(Unit)
        runCurrent()
        assertEquals(listOf("two.py"), review.state.shown!!.change!!.files.map { it.path })
    }

    @Test
    fun theRestOfACutFileIsLoadedInItsPlace() = runTest {
        val whole = reviewFile("b.py", null, "1\n2\n3\n")
        val cut = whole.copy(diff = whole.diff.copy(hunks = emptyList(), cut = true))
        server.uncommitted = listOf(reviewFile("a.py", null, "a\n"), cut, reviewFile("c.py", null, "c\n"))
        server.wholes["b.py"] = whole
        val review = review()
        review.show(null)
        runCurrent()
        server.failure = IOException("git failed")
        review.whole(cut)
        runCurrent()
        assertEquals("git failed", review.state.shown!!.failure)
        review.whole(cut)
        runCurrent()
        assertNull(review.state.shown!!.failure)
        assertEquals(listOf("a.py", "b.py", "c.py"), review.state.shown!!.change!!.files.map { it.path })
        assertEquals(whole, review.state.shown!!.change!!.files[1])
    }

    @Test
    fun aFailureShowsAndAReloadReadsAgain() = runTest {
        server.failure = IOException("not a git repository")
        val review = review()
        assertEquals("not a git repository", review.state.failure)
        assertNull(review.state.log)
        review.reload()
        runCurrent()
        assertNull(review.state.failure)
        assertNotNull(review.state.log)
    }

    @Test
    fun aClosedReviewReportsNothing() = runTest {
        val seen = mutableListOf<ReviewState>()
        val review = ReviewSession(backgroundScope, { server }, seen::add)
        server.gate = CompletableDeferred()
        review.show(null)
        runCurrent()
        val before = seen.size
        review.close()
        server.gate!!.complete(Unit)
        runCurrent()
        assertEquals(before, seen.size)
    }
}
