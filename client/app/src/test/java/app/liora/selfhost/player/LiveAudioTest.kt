package app.liora.selfhost.player

import app.liora.selfhost.audio.AudioOutputSettings
import app.liora.selfhost.audio.AudioRoute
import app.liora.selfhost.audio.OutputStatus
import app.liora.selfhost.live.LiveSession
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.live.SessionPhase
import app.liora.selfhost.live.StatsHealth
import app.liora.selfhost.live.WsState
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.ManualSpeakResult
import app.liora.selfhost.network.TaskStats
import kotlinx.serialization.json.Json
import org.junit.Assert.*
import org.junit.Test
import retrofit2.http.POST
import retrofit2.http.Query
import java.time.LocalTime

class LiveAudioTest {
    private val key = SessionKey(4, 5, 6)
    private val live = LiveSession(key = key, taskId = 6, phase = SessionPhase.LIVE,
        wsState = WsState.CONNECTED, statsHealth = StatsHealth.FRESH,
        lastStats = TaskStats(running = true, paused = false))
    private val sound = OutputStatus(8, 15, false, AudioOutputSettings(.75f), setOf(AudioRoute.AUTO))

    @Test fun levelAndPreferenceDoNotClaimCapture() {
        assertEquals("媒体 8/15 · 播报 75% · 首选跟随系统", sound.summary)
        assertNull(sound.warning)
    }

    private val playing = PlaybackTarget(key, enabled = true, paused = false, stopGeneration = 2)
    private val now = LocalTime.of(9, 8, 7)

    @Test fun outputUnderrunsShowLatestTimeWithoutHidingMute() {
        val tracker = UnderrunTracker()
        tracker.update(playing)
        assertTrue(tracker.record(playing, "a", "a", now))
        val next = playing.copy(stopGeneration = 3)
        tracker.update(next)
        assertTrue(tracker.record(next, "b", "b", now.plusSeconds(1)))
        val observed = sound.copy(muted = true, underruns = tracker.stats)
        assertTrue(observed.summary.contains("本机音频缓冲耗尽 2 次 · 最近 09:08:08"))
        assertTrue(observed.warning!!.contains("静音"))
    }

    @Test fun stalePausedAndEmptyEventsAreIgnored() {
        val tracker = UnderrunTracker()
        tracker.update(playing)
        assertFalse(tracker.record(playing, "b", "a", now))
        assertFalse(tracker.record(playing, "", "", now))
        assertFalse(tracker.record(playing.copy(stopGeneration = 3), "a", "a", now))
        val paused = playing.copy(paused = true)
        tracker.update(paused)
        assertFalse(tracker.record(paused, "a", "a", now))
        assertNull(tracker.stats)
    }

    @Test fun recentOutputTimesAreBoundedAndOrdered() {
        val tracker = UnderrunTracker()
        tracker.update(playing)
        repeat(7) { tracker.record(playing, "x", "x", now.plusSeconds(it.toLong())) }
        assertEquals(7, tracker.stats?.count)
        assertEquals("09:08:09、09:08:10、09:08:11、09:08:12、09:08:13", tracker.stats?.timeline)
    }

    @Test fun underrunsSurvivePauseButResetOnSessionChangeOrStop() {
        val tracker = UnderrunTracker()
        tracker.update(playing)
        tracker.record(playing, "a", "a", now)
        tracker.update(playing.copy(paused = true))
        assertEquals(1, tracker.stats?.count)
        val next = playing.copy(key = key.copy(epoch = 6))
        tracker.update(next)
        assertNull(tracker.stats)
        assertTrue(tracker.record(next, "c", "c", now))
        tracker.update(next.copy(enabled = false))
        assertNull(tracker.stats)
    }

    @Test fun quietAndUnknownAreDistinct() {
        assertTrue(sound.copy(mediaStep = 0).warning!!.contains("静音"))
        assertTrue(sound.copy(muted = true).warning!!.contains("静音"))
        assertTrue(sound.copy(mediaStep = null).warning!!.contains("无法读取"))
    }

    @Test fun missingPreferredDeviceAndReconnect() {
        val usb = sound.copy(settings = AudioOutputSettings(route = AudioRoute.USB))
        assertTrue(usb.warning!!.contains("不可用"))
        assertNull(usb.copy(available = setOf(AudioRoute.USB)).warning)
    }

    @Test fun noRebuildWithoutFailureAndLimitBursts() {
        val policy = PlayerRecovery()
        assertFalse(policy.beginIfNeeded(0))
        policy.failed()
        assertTrue(policy.beginIfNeeded(1))
        policy.failed()
        assertFalse(policy.beginIfNeeded(30_000))
        assertTrue(policy.beginIfNeeded(30_001))
        assertFalse(policy.beginIfNeeded(60_002))
    }

    @Test fun successOrSessionChangeClearsFault() {
        val policy = PlayerRecovery()
        policy.failed()
        policy.completed()
        assertFalse(policy.beginIfNeeded(1))
        policy.failed()
        policy.reset()
        assertFalse(policy.beginIfNeeded(2))
    }

    @Test fun onlyCurrentLiveSessionCanInterject() {
        assertTrue(live.canInterject(key))
        assertFalse(live.canInterject(key.copy(epoch = 6)))
        assertFalse(live.canInterject(key.copy(identityEpoch = 3)))
        assertFalse(live.copy(taskId = 2).canInterject(key))
        assertFalse(live.copy(phase = SessionPhase.PAUSED).canInterject(key))
        assertFalse(live.copy(controlBusy = true).canInterject(key))
        assertFalse(live.copy(wsState = WsState.RECONNECTING).canInterject(key))
    }

    @Test fun waitingOrStaleCannotInterject() {
        assertFalse(live.copy(lastStats = TaskStats(true, true, false)).canInterject(key))
        assertFalse(live.copy(lastStats = TaskStats(false, false, false)).canInterject(key))
        assertFalse(live.copy(lastStats = null).canInterject(key))
        assertFalse(live.copy(statsHealth = StatsHealth.STALE).canInterject(key))
    }

    @Test fun serverMustAcknowledgeDelivery() {
        assertFalse(Json.decodeFromString<ManualSpeakResult>("""{"delivered":false,"reason":"no_subscriber"}""").delivered)
        assertTrue(Json.decodeFromString<ManualSpeakResult>("""{"delivered":true,"cmd_id":"42"}""").delivered)
        assertFalse(Json.decodeFromString<ManualSpeakResult>("{}").delivered)
    }

    @Test fun compatibleStartUsesPerRequestWaitFlag() {
        val method = AiliveApi::class.java.declaredMethods.single { it.name == "startTask" }
        assertEquals("/api/v1/live/tasks/{id}/start", method.getAnnotation(POST::class.java)!!.value)
        assertEquals("wait_for_live", method.parameterAnnotations[2].filterIsInstance<Query>().single().value)
    }
}
