package io.github.kadeng.calu.mobile.ssh

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.PipedInputStream
import java.io.PipedOutputStream
import java.util.concurrent.atomic.AtomicLong
import kotlin.concurrent.thread

/** The count of the bytes that arrive on the SSH connection, which tells a slow connection from a dead one. */
class CountedStreamTest {
    @Test
    fun aLineThatHasNotEndedIsCountedWhileItArrives() {
        val count = AtomicLong()
        val server = PipedOutputStream()
        val lines = mutableListOf<String>()
        val phone = CountedStream(PipedInputStream(server), count)
        val reader = thread(isDaemon = true) { phone.bufferedReader(Charsets.UTF_8).forEachLine(lines::add) }

        server.write("half an änswer".toByteArray())
        server.flush()
        val deadline = System.nanoTime() + 10_000_000_000
        while (count.get() < 15 && System.nanoTime() < deadline) Thread.sleep(5)
        assertEquals("bytes, not characters", 15, count.get())
        assertEquals(emptyList<String>(), lines)

        server.write("\n".toByteArray())
        server.close()
        reader.join(10_000)
        assertEquals(listOf("half an änswer"), lines)
        assertEquals("the end of the stream adds nothing", 16, count.get())
    }

    @Test
    fun aSingleByteIsCountedAndTheEndIsNot() {
        val count = AtomicLong()
        val stream = CountedStream(byteArrayOf(7).inputStream(), count)
        assertEquals(listOf(7, -1, -1), listOf(stream.read(), stream.read(), stream.read(ByteArray(4))))
        assertEquals(1, count.get())
    }
}
