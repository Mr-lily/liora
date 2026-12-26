package app.liora.selfhost.ui.screen

import app.liora.selfhost.audio.AudioRoute
import app.liora.selfhost.audio.sanitizePlaybackVolume
import app.liora.selfhost.audio.usableRoute
import org.junit.Assert.assertEquals
import org.junit.Test

class MobilePresentationTest {
    @Test
    fun `playback volume stays within safe adjustable range`() {
        assertEquals(0.2f, sanitizePlaybackVolume(-1f))
        assertEquals(0.2f, sanitizePlaybackVolume(0f))
        assertEquals(0.65f, sanitizePlaybackVolume(0.65f))
        assertEquals(1f, sanitizePlaybackVolume(1.8f))
    }

    @Test
    fun `unavailable audio device falls back to system route`() {
        val available = setOf(AudioRoute.AUTO, AudioRoute.SPEAKER)
        assertEquals(AudioRoute.AUTO, usableRoute(AudioRoute.USB, available))
        assertEquals(AudioRoute.SPEAKER, usableRoute(AudioRoute.SPEAKER, available))
    }

    @Test
    fun `danmaku types have explicit Chinese labels`() {
        assertEquals("评论", danmakuTypeLabel("chat"))
        assertEquals("进场", danmakuTypeLabel("enter"))
        assertEquals("关注", danmakuTypeLabel("follow"))
        assertEquals("点赞", danmakuTypeLabel("like"))
        assertEquals("礼物", danmakuTypeLabel("gift"))
        assertEquals("互动", danmakuTypeLabel(""))
    }

    @Test
    fun `latency formatting uses readable units`() {
        assertEquals("850 毫秒", formatLatency(850.0))
        assertEquals("2 秒", formatLatency(1600.0))
    }
}
