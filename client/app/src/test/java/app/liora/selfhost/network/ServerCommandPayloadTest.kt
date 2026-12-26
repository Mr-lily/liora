package app.liora.selfhost.network

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.double
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerCommandPayloadTest {
    private val json = Json { ignoreUnknownKeys = true }

    @Test
    fun `SPEAK keeps int bool null fields and exposes text`() {
        val raw = """
            {
              "cmd_id": "cmd-speak-1",
              "task_id": 7,
              "type": "SPEAK",
              "payload": {
                "script_id": 42,
                "degraded": true,
                "voice_id": null,
                "role": "anchor",
                "trigger": "always",
                "text": "欢迎来到直播间"
              },
              "ts": 1733900000.125
            }
        """.trimIndent()

        val command = json.decodeFromString(ServerCommand.serializer(), raw)

        assertEquals("欢迎来到直播间", command.payload["text"])
        assertEquals(42, command.payload.element("script_id")!!.jsonPrimitive.int)
        assertTrue(command.payload.element("degraded")!!.jsonPrimitive.boolean)
        assertTrue(command.payload.element("voice_id") is JsonNull)
    }

    @Test
    fun `REPORT accepts float payload timestamp`() {
        val raw = """
            {
              "cmd_id": "cmd-report-1",
              "task_id": 7,
              "type": "REPORT",
              "payload": {
                "event": "heartbeat",
                "role": "anchor",
                "ts": 1733900000.125
              },
              "ts": 1733900000.125
            }
        """.trimIndent()

        val command = json.decodeFromString(ServerCommand.serializer(), raw)

        assertEquals("REPORT", command.type)
        assertEquals("heartbeat", command.payload["event"])
        assertEquals(1733900000.125, command.payload.element("ts")!!.jsonPrimitive.double, 0.0)
    }
}
