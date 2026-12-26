package app.liora.selfhost.live

import app.liora.selfhost.floating.OverlayGeometry
import app.liora.selfhost.network.ServerCommand
import app.liora.selfhost.network.CommandPayload
import kotlinx.serialization.json.JsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SkipAndInteractionTest {
    @Test
    fun `409 skip feedback reports task not started without pretending stopped`() {
        val outcome = SkipPolicy.parse(409, """{"detail":"任务未启动"}""")
        assertEquals(SkipOutcome.TaskNotStarted, outcome)
        assertEquals("任务未启动", outcome.text)
        assertTrue(outcome.isFailure)
    }

    @Test
    fun `delivered true is success feedback`() {
        val outcome = SkipPolicy.parse(200, """{"delivered":true}""")
        assertTrue(outcome is SkipOutcome.Delivered)
        assertFalse(outcome.isFailure)
    }

    @Test
    fun `delivered false without reason is not confirmed`() {
        val outcome = SkipPolicy.parse(200, """{"delivered":false}""")
        assertEquals(SkipOutcome.NotConfirmed(), outcome)
        assertTrue(outcome.isFailure)
    }

    @Test
    fun `delivered false with auto stop reason uses safe Chinese text`() {
        val outcome = SkipPolicy.parse(
            200,
            """{"delivered":false,"auto_stopped_reason":"连续跳过 2 次达到上限 2，已自动停止"}""",
        )
        assertTrue(outcome is SkipOutcome.AutoStopped)
        assertEquals("连续跳过 2 次达到上限 2，任务已自动停止", outcome.text)
    }

    @Test
    fun `server error uses fixed fallback`() {
        val outcome = SkipPolicy.parse(500, "boom", "跳过失败，请稍后重试")
        assertTrue(outcome is SkipOutcome.Error)
        assertEquals("跳过失败，请稍后重试", outcome.text)
    }

    @Test
    fun `interaction ring keeps last fifty and sanitizes control characters`() {
        var items: List<Interaction> = emptyList()
        for (i in 1..60) {
            items = InteractionPolicy.append(items, Interaction("c$i", "chat", "观众", "内容$i", "人工", i.toLong()))
        }
        assertEquals(50, items.size)
        assertEquals("c11", items.first().cmdId)
        assertEquals("c60", items.last().cmdId)
        assertFalse(InteractionPolicy.sanitize("你好\u0000世界\n", 120).contains('\u0000'))
        assertEquals(10, InteractionPolicy.sanitize("x".repeat(30), 10).length)
    }

    @Test
    fun `source label separates manual and real sources`() {
        assertEquals("人工", InteractionPolicy.sourceLabel("manual"))
        assertEquals("人工", InteractionPolicy.sourceLabel("android_manual"))
        assertEquals("人工", InteractionPolicy.sourceLabel(null))
        assertEquals("已授权", InteractionPolicy.sourceLabel("authorized_push"))
    }

    @Test
    fun `danmaku command converts with fallback source and rejects blank content`() {
        val cmd = ServerCommand(
            cmd_id = "c1", task_id = 7, type = "DANMAKU", ts = 0.0,
            payload = CommandPayload(mapOf("nickname" to JsonPrimitive("小明"), "content" to JsonPrimitive("怎么买"))),
        )
        val item = InteractionPolicy.fromCommand(cmd, 100L, "manual")
        assertNotNull(item)
        assertEquals("小明", item!!.nickname)
        assertEquals("人工", item.source)
        val blank = cmd.copy(payload = CommandPayload(mapOf("content" to JsonPrimitive("   "))))
        assertEquals(null, InteractionPolicy.fromCommand(blank, 100L, "manual"))
    }

    @Test
    fun `overlay geometry clamps ball and anchors panel inside screen`() {
        assertEquals(0 to 0, OverlayGeometry.clamp(-20, -30, 1080, 2400, 150, 150))
        assertEquals(930 to 2250, OverlayGeometry.clamp(2000, 3000, 1080, 2400, 150, 150))
        assertEquals(500 to 700, OverlayGeometry.dragTo(400, 600, 100, 100, 1080, 2400, 150, 150))

        val (x, y) = OverlayGeometry.panelAnchor(900, 2200, 150, 150, 500, 600, 1080, 2400)
        assertTrue(x >= 0 && x + 500 <= 1080)
        assertTrue(y >= 0 && y + 600 <= 2400)

        val nearRight = OverlayGeometry.panelAnchor(900, 100, 150, 150, 500, 600, 1080, 2400)
        assertTrue(nearRight.first + 500 <= 1080)
    }
}