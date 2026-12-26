package app.liora.selfhost.live

import app.liora.selfhost.player.AudioUrlPolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueSessionTest {
    private val key = SessionKey(identityEpoch = 4, epoch = 2, taskId = 11)

    @Test
    fun `duplicate cmd id is dropped and text throttle prevents repeat`() {
        val q = AudioQueue()
        assertTrue(q.offer("欢迎", "anchor", "welcome", 50, 1, cmdId = "c1", sessionKey = key))
        assertFalse(q.offer("欢迎", "anchor", "welcome", 50, 1, cmdId = "c1", sessionKey = key))
        assertFalse(q.offer("欢迎", "anchor", "welcome", 50, 1, cmdId = "c2", sessionKey = key))
        assertEquals(1, q.size.value)
    }

    @Test
    fun `clear keeps dedupe memory while reset session forgets everything`() {
        val q = AudioQueue()
        q.offer("第一句", "anchor", "always", 50, 1, cmdId = "c1", sessionKey = key)
        q.clear()
        assertEquals(0, q.size.value)
        assertFalse(q.offer("第一句", "anchor", "always", 50, 1, cmdId = "c1", sessionKey = key))

        q.resetSession()
        assertTrue(q.offer("第一句", "anchor", "always", 50, 1, cmdId = "c1", taskId = 11, sessionKey = key))
        val item = q.poll()
        assertNotNull(item)
        assertEquals(key, item!!.sessionKey)
        assertEquals(4L, item.identityEpoch)
        assertEquals(11, item.taskId)
    }

    @Test
    fun `higher priority interrupt is delivered before normal speech`() {
        val q = AudioQueue()
        q.offer("普通脚本", "anchor", "always", 50, 1, cmdId = "c1")
        q.offer("欢迎新朋友", "anchor", "welcome", 100, 1, cmdId = "c2")
        val first = q.poll()!!
        assertEquals("欢迎新朋友", first.text)
        assertEquals("普通脚本", q.poll()!!.text)
    }

    @Test
    fun `loopback ipv6 audio is rewritten to the current server`() {
        assertEquals(
            "http://192.0.2.20:8000/static/audio/a.wav",
            AudioUrlPolicy.rewriteDownloadUrl("http://[::1]:8000/static/audio/a.wav", "http://192.0.2.20:8000/"),
        )
    }
}