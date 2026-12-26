package app.liora.selfhost.live

import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.network.CommandPayload
import app.liora.selfhost.network.ServerCommand
import app.liora.selfhost.player.AudioUrlResolver
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class DanmakuOptimizationTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    @Test
    fun speakMapperAndQueuePreserveTraceId() {
        val cmd = ServerCommand(
            cmd_id = "cmd-trace-1",
            task_id = 7,
            type = "SPEAK",
            payload = CommandPayload(
                mapOf(
                    "text" to JsonPrimitive("住店客人停车免费。"),
                    "role" to JsonPrimitive("anchor"),
                    "trigger" to JsonPrimitive("keyword"),
                    "trace_id" to JsonPrimitive("tr-abc123def456"),
                    "audio_url" to JsonPrimitive("https://example.invalid/static/audio/a.mp3"),
                )
            ),
            ts = 1000.0,
        )
        val spec = SpeakMapper.map(cmd, anchorVoiceId = 1, assistantVoiceId = 2)!!
        assertEquals("tr-abc123def456", spec.traceId)
        assertEquals("https://example.invalid/static/audio/a.mp3", spec.audioUrl)

        val queue = AudioQueue()
        assertTrue(
            queue.offer(
                text = spec.text,
                role = spec.role,
                trigger = spec.trigger,
                priority = spec.priority,
                voiceId = spec.voiceId,
                cmdId = spec.cmdId,
                audioUrl = spec.audioUrl,
                taskId = spec.taskId,
                traceId = spec.traceId,
            )
        )
        val polled = queue.poll()!!
        assertEquals("tr-abc123def456", polled.traceId)
    }

    @Test
    fun prefetchSkipsItemsWithoutPreparedAudioUrlOrMismatchedEpoch() = runBlocking {
        var synthCalls = 0
        val resolver = AudioUrlResolver(
            readSnapshot = {
                AuthSnapshot(
                    token = "tok",
                    root = "https://example.invalid/",
                    identityEpoch = 2L,
                    phone = "00000001000",
                )
            },
            synthesizeUrl = { _, _, _ ->
                synthCalls += 1
                "https://example.invalid/static/audio/should-not-happen.mp3"
            },
            cacheDir = { tempFolder.newFolder("audio") },
            warn = {},
        )
        val sessionKey = SessionKey(identityEpoch = 2L, epoch = 1L, taskId = 7)
        val noUrlItem = QueueItem(
            text = "未预合成句子",
            role = "anchor",
            trigger = "keyword",
            priority = AudioQueue.PRIORITY_INTERRUPT,
            voiceId = 1,
            seq = 1L,
            audioUrl = null,
            sessionKey = sessionKey,
            identityEpoch = 2L,
        )
        assertFalse(resolver.prefetch(noUrlItem, sessionKey))
        assertEquals(0, synthCalls)

        val wrongEpochKey = SessionKey(identityEpoch = 1L, epoch = 1L, taskId = 7)
        val staleItem = noUrlItem.copy(
            audioUrl = "https://example.invalid/static/audio/a.mp3",
            sessionKey = wrongEpochKey,
            identityEpoch = 1L,
        )
        assertFalse(resolver.prefetch(staleItem, wrongEpochKey))
        assertEquals(0, synthCalls)
    }

    @Test
    fun outputReportRequiresCurrentAudioPositionAndUsesMonotonicTime() {
        assertFalse(app.liora.selfhost.player.isFirstLocalAudioAdvance("old", "new", ""))
        assertFalse(app.liora.selfhost.player.isFirstLocalAudioAdvance("new", "new", "new"))
        assertTrue(app.liora.selfhost.player.isFirstLocalAudioAdvance("new", "new", ""))
        assertEquals(5L, app.liora.selfhost.player.localPlaybackLatency(10_000_000L, 15_000_000L))
        assertEquals(0L, app.liora.selfhost.player.localPlaybackLatency(15_000_000L, 10_000_000L))
    }
}
