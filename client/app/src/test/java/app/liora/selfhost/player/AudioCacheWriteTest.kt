package app.liora.selfhost.player

import java.io.File
import java.io.IOException
import java.io.InputStream
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class AudioCacheWriteTest {
    @get:Rule val temp = TemporaryFolder()

    @Test fun truncatedAndEmptyResponsesDoNotPolluteCache() {
        val dest = File(temp.root, "test.mp3")
        for (size in listOf(0, 2)) {
            assertThrows(IOException::class.java) {
                AudioCacheWrite.commit(dest, if (size == 0) -1 else 4, ByteArray(size).inputStream())
            }
            assertTrue(temp.root.list().orEmpty().isEmpty())
        }
    }

    @Test fun interruptedTransferPreservesOldFileAndLeavesNoPartialEntry() {
        val dest = temp.newFile("test.mp3").apply { writeText("original") }
        val broken = object : InputStream() {
            var called = false
            override fun read(): Int {
                if (called) throw IOException("broken")
                called = true
                return 1
            }
        }
        assertThrows(IOException::class.java) { AudioCacheWrite.commit(dest, -1, broken) }
        assertEquals("original", dest.readText())
        assertEquals(listOf("test.mp3"), temp.root.list().orEmpty().toList())
    }

    @Test fun completedFixedAndChunkedTransfersArePublished() {
        val dest = File(temp.root, "test.mp3")
        AudioCacheWrite.commit(dest, 3, "abc".byteInputStream())
        assertEquals("abc", dest.readText())
        AudioCacheWrite.commit(dest, -1, "def".byteInputStream())
        assertEquals("def", dest.readText())
    }
}
