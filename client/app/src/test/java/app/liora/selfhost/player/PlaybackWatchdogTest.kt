package app.liora.selfhost.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PlaybackWatchdogTest {

    @Test
    fun `单句超时按字数算并对齐伴听页口径`() {
        // 伴听页：max(20000, 字数×500+12000)
        assertEquals(20_000L, PlaybackWatchdog.timeoutMsFor(""))
        assertEquals(20_000L, PlaybackWatchdog.timeoutMsFor("欢迎来到直播间"))       // 7 字 → 15500 → 抬到 20000
        assertEquals(22_000L, PlaybackWatchdog.timeoutMsFor("字".repeat(20)))          // 20 字 → 22000
        assertEquals(62_000L, PlaybackWatchdog.timeoutMsFor("字".repeat(100)))
    }

    @Test
    fun `超长句也要有上限`() {
        assertEquals(PlaybackWatchdog.MAX_TIMEOUT_MS, PlaybackWatchdog.timeoutMsFor("字".repeat(5000)))
    }

    @Test
    fun `位置不再前进且超过阈值才判卡死`() {
        // 位置在走：正常
        assertFalse(PlaybackWatchdog.isStalled(previousPositionMs = 1_000, currentPositionMs = 3_000, elapsedMs = 30_000))
        // 位置没动但还没到阈值：再等等
        assertFalse(PlaybackWatchdog.isStalled(previousPositionMs = 1_000, currentPositionMs = 1_000, elapsedMs = 9_000))
        // 位置没动且超过阈值：卡死
        assertTrue(PlaybackWatchdog.isStalled(previousPositionMs = 1_000, currentPositionMs = 1_000, elapsedMs = 10_000))
        // 位置倒退（seek 或播放器复位）同样按卡死处理
        assertTrue(PlaybackWatchdog.isStalled(previousPositionMs = 5_000, currentPositionMs = 0, elapsedMs = 12_000))
    }

    @Test
    fun `阈值可按机型调整`() {
        assertTrue(PlaybackWatchdog.isStalled(0, 0, elapsedMs = 5_000, stallMs = 5_000))
        assertFalse(PlaybackWatchdog.isStalled(0, 0, elapsedMs = 5_000, stallMs = 8_000))
    }
}
