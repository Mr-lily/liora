package app.liora.selfhost.live

import app.liora.selfhost.network.ServerCommand
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SpeakMapperTest {
    private val json = Json { ignoreUnknownKeys = true }

    private fun decode(payload: String, taskId: Int = 7, cmdId: String = "cmd-1"): ServerCommand = json.decodeFromString(
        ServerCommand.serializer(),
        """{"cmd_id":"$cmdId","task_id":$taskId,"type":"SPEAK","payload":$payload,"ts":1733900000.1}""",
    )

    @Test
    fun warmedSentenceReusesServerAudioAndDoesNotOutrankManualInterruption() {
        val queue = AudioQueue()
        fun offer(spec: SpeakMapper.Spec) = queue.offer(
            text = spec.text,
            role = spec.role,
            trigger = spec.trigger,
            priority = spec.priority,
            voiceId = spec.voiceId,
            cmdId = spec.cmdId,
            audioUrl = spec.audioUrl,
            piece = spec.piece,
            taskId = spec.taskId,
        )
        val warm = decode("""{"text":"下一句","role":"anchor","piece":true,"audio_url":"/static/audio/warm.mp3"}""", cmdId = "sentence")
        val manual = decode("""{"text":"紧急插话","role":"anchor","trigger":"manual"}""", cmdId = "manual")
        val spec = SpeakMapper.map(warm, 1, 2)!!
        assertTrue(offer(spec))
        assertTrue(offer(SpeakMapper.map(manual, 1, 2)!!))
        assertFalse(offer(spec)) // A reconnect cannot replay the same command.
        assertEquals("manual", queue.poll()?.cmdId)
        val warmed = queue.poll()!!
        assertTrue(warmed.piece)
        assertEquals("/static/audio/warm.mp3", warmed.audioUrl)
        assertNull(queue.poll())
    }

    @Test
    fun `prefetched audio_url and piece are carried through`() {
        val cmd = decode(
            """{"text":"欢迎","role":"anchor","trigger":"welcome","voice_id":12,"audio_url":"/static/audio/x.mp3","piece":true}"""
        )

        val spec = SpeakMapper.map(cmd, anchorVoiceId = 1, assistantVoiceId = 2)!!

        assertEquals("/static/audio/x.mp3", spec.audioUrl)
        assertTrue(spec.piece)
        assertEquals(12, spec.voiceId)
        assertEquals(AudioQueue.PRIORITY_INTERRUPT, spec.priority)
        assertEquals("cmd-1", spec.cmdId)
        assertEquals(7, spec.taskId)
    }

    @Test
    fun `voice id falls back to the task configuration per role`() {
        val anchor = SpeakMapper.map(decode("""{"text":"主播句","role":"anchor"}"""), 11, 22)!!
        val assistant = SpeakMapper.map(decode("""{"text":"助播句","role":"assistant"}"""), 11, 22)!!

        assertEquals(11, anchor.voiceId)
        assertEquals(22, assistant.voiceId)
        assertEquals(AudioQueue.PRIORITY_ANCHOR, anchor.priority)
        assertEquals(AudioQueue.PRIORITY_ASSISTANT, assistant.priority)
        assertFalse(anchor.piece)
        assertNull(anchor.audioUrl)
    }

    @Test
    fun `manual trigger outranks the main loop`() {
        val spec = SpeakMapper.map(decode("""{"text":"插播","role":"anchor","trigger":"manual"}"""), 1, 2)!!
        assertEquals(AudioQueue.PRIORITY_MANUAL, spec.priority)
    }

    @Test
    fun `blank or missing text is rejected instead of speaking an empty line`() {
        assertNull(SpeakMapper.map(decode("""{"role":"anchor"}"""), 1, 2))
        assertNull(SpeakMapper.map(decode("""{"text":"   ","role":"anchor"}"""), 1, 2))
    }

    @Test
    fun `string false is not treated as piece`() {
        val spec = SpeakMapper.map(decode("""{"text":"x","piece":"false"}"""), 1, 2)!!
        assertFalse(spec.piece)
    }
}
