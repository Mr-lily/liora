package app.liora.selfhost.player

import app.liora.selfhost.live.LiveSessionStore
import app.liora.selfhost.live.QueueItem
import app.liora.selfhost.live.SessionKey
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PlaybackControlTest {
    private val key = SessionKey(identityEpoch = 2, epoch = 1, taskId = 9)
    private val oldKey = SessionKey(identityEpoch = 2, epoch = 0, taskId = 8)

    private fun item(cmd: String = "cmd-1") = QueueItem(
        text = "欢迎来到直播间", role = "anchor", trigger = "always", priority = 50,
        voiceId = 1, seq = 1, cmdId = cmd, taskId = 9, sessionKey = key, identityEpoch = 2,
    )

    @Test
    fun `begin starts paused and unlock requires explicit resume`() {
        val control = PlaybackControl()
        control.begin(key)
        val target = control.target.value
        assertTrue(target.enabled)
        assertTrue(target.paused)
        val stamp = PlaybackStamp(key, target.stopGeneration)
        assertFalse(control.canStart(stamp))

        control.setPaused(key, false)
        assertTrue(control.canStart(stamp))
    }

    @Test
    fun `stopCurrent invalidates old generation and late playing report`() {
        val control = PlaybackControl()
        control.begin(key)
        control.setPaused(key, false)
        val gen = control.target.value.stopGeneration
        val stamp = PlaybackStamp(key, gen)
        assertTrue(control.canStart(stamp))

        control.stopCurrent(key)
        assertFalse(control.canStart(stamp))
        control.reportPlaying(key, gen, item(), 123L)
        assertFalse(control.state.value.playing)
        assertEquals(gen + 1, control.target.value.stopGeneration)
        // 停止当前句不改变暂停目标。
        assertFalse(control.target.value.paused)
    }

    @Test
    fun `pause during resolve blocks canStart until resumed`() {
        val control = PlaybackControl()
        control.begin(key)
        control.setPaused(key, false)
        val stamp = PlaybackStamp(key, control.target.value.stopGeneration)
        control.setPaused(key, true)
        assertFalse(control.canStart(stamp))
        control.setPaused(key, false)
        assertTrue(control.canStart(stamp))
    }

    @Test
    fun `end invalidates session and ignores late callbacks`() {
        val control = PlaybackControl()
        control.begin(key)
        control.setPaused(key, false)
        val stamp = PlaybackStamp(key, control.target.value.stopGeneration)
        control.reportPlaying(key, stamp.stopGeneration, item(), 1L)
        assertTrue(control.state.value.playing)
        assertEquals("欢迎来到直播间", control.state.value.currentText)
        control.end(key)
        assertFalse(control.canStart(stamp))
        assertFalse(control.target.value.enabled)
        control.reportIdle(key, stamp.stopGeneration)
        // 终态后状态保持清空，不被迟到回调复活。
        assertTrue(control.state.value.currentText.isEmpty())
    }

    @Test
    fun `new session key invalidates previous target`() {
        val control = PlaybackControl()
        control.begin(oldKey)
        control.setPaused(oldKey, false)
        val oldStamp = PlaybackStamp(oldKey, control.target.value.stopGeneration)
        control.begin(key)
        assertFalse(control.canStart(oldStamp))
        assertTrue(control.target.value.paused)
        assertEquals(key, control.target.value.key)
    }
    @Test fun pausedDuringLookupRevalidatesAfterResumeInsteadOfPlayingOldSpeed() = runBlocking {
        val control = PlaybackControl()
        control.begin(key); control.setPaused(key, false)
        val stamp = PlaybackStamp(key, control.target.value.stopGeneration)
        val called = CompletableDeferred<Unit>(); val resumeFirstLookup = CompletableDeferred<Unit>()
        var count = 0
        val work = async {
            control.resolveForPlayback(stamp, { true }) {
                count++
                if (count == 1) { called.complete(Unit); resumeFirstLookup.await(); "speed13" } else "speed12"
            }
        }
        called.await(); control.setPaused(key, true); control.setPaused(key, false)
        resumeFirstLookup.complete(Unit)
        assertEquals("speed12", work.await()); assertEquals(2, count)
    }

    @Test fun stoppedDuringLookupDoesNotReleaseOldItemIntoNewGeneration() = runBlocking {
        val control = PlaybackControl()
        control.begin(key); control.setPaused(key, false)
        val stamp = PlaybackStamp(key, control.target.value.stopGeneration)
        val called = CompletableDeferred<Unit>(); val release = CompletableDeferred<Unit>()
        val work = async { control.resolveForPlayback(stamp, { true }) {
            called.complete(Unit); release.await(); "stale"
        } }
        called.await(); control.stopCurrent(key); release.complete(Unit)
        org.junit.Assert.assertNull(work.await())
    }

}