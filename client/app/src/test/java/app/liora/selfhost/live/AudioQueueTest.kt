package app.liora.selfhost.live

import app.liora.selfhost.network.ScheduleConfig
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AudioQueueTest {

    private fun queue(max: Int = 10, throttle: Int = 30) =
        AudioQueue(ScheduleConfig(min_same_text_interval_seconds = throttle, max_queue_size = max))

    @Test
    fun `same cmd_id is only queued once so a reconnect cannot double-speak`() {
        val q = queue()

        assertTrue(q.offer("你好", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, 1, cmdId = "cmd-1"))
        assertFalse(q.offer("你好", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, 1, cmdId = "cmd-1"))
        assertEquals(1, q.size.value)
    }

    @Test
    fun `piece lines bypass the same-text throttle because they belong to one speech`() {
        val q = queue()

        assertTrue(q.offer("第一句", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, 1, cmdId = "c1"))
        // 同一段话的分句即使文案重复也必须播出去，否则长文案会被掐断
        assertTrue(q.offer("第一句", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, 1, cmdId = "c2", piece = true))
        assertEquals(2, q.size.value)
    }

    @Test
    fun `repeat without a new cmd id is throttled`() {
        val q = queue()

        assertTrue(q.offer("欢迎来到直播间", "anchor", "welcome", AudioQueue.PRIORITY_INTERRUPT, 1, cmdId = "c1"))
        assertFalse(q.offer("欢迎来到直播间", "anchor", "welcome", AudioQueue.PRIORITY_INTERRUPT, 1, cmdId = "c2"))
    }

    @Test
    fun `interrupt pops before the main loop`() {
        val q = queue()

        q.offer("主循环", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, 1, cmdId = "c1")
        q.offer("欢迎", "anchor", "welcome", AudioQueue.PRIORITY_INTERRUPT, 1, cmdId = "c2")

        assertEquals("欢迎", q.poll()?.text)
        assertEquals("主循环", q.poll()?.text)
        assertNull(q.poll())
    }

    @Test
    fun `queue is bounded so a stuck player cannot grow memory without limit`() {
        val q = queue(max = 2)

        assertTrue(q.offer("一", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, null, cmdId = "c1"))
        assertTrue(q.offer("二", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, null, cmdId = "c2"))
        assertFalse(q.offer("三", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, null, cmdId = "c3"))
    }

    @Test
    fun `blank text is rejected`() {
        val q = queue()
        assertFalse(q.offer("  ", "anchor", "always", AudioQueue.PRIORITY_ANCHOR, null, cmdId = "c1"))
        assertEquals(0, q.size.value)
    }
    private fun entry(id: String, trigger: String = "always", piece: Boolean = false, text: String = id) =
        QueueItem(text, "anchor", trigger, SpeakMapper.priorityOf(trigger, "anchor"), 1, 0,
            cmdId = id, piece = piece, traceId = if (trigger == "keyword") "trace-$id" else "")

    @Test fun protectedFifoEvictsOnlyReplaceableSpeech() {
        val q = queue(max = 4)
        q.admit(entry("piece1", piece = true)); q.admit(entry("replace")); q.admit(entry("piece2", piece = true))
        q.admit(entry("r1", "keyword"))
        assertEquals(listOf("replace"), q.admit(entry("manual", "manual")).drops.map { it.item.cmdId })
        assertEquals(listOf("r1", "manual", "piece1", "piece2"), List(4) { q.poll()!!.cmdId })
    }

    @Test fun sameAnswerForDifferentViewerIsAllowedButDuplicateCommandIsNot() {
        val q = queue()
        assertTrue(q.admit(entry("A", "keyword", text = "九点")).accepted)
        assertTrue(q.admit(entry("B", "keyword", text = "九点")).accepted)
        assertFalse(q.admit(entry("A", "keyword", text = "九点")).accepted)
        assertEquals(2, q.size.value)
    }

    @Test fun fullProtectedQueueReportsExactlyTheRejectedCommandAndOldItemsStay() {
        val q = queue()
        (1..6).forEach { assertTrue(q.admit(entry("r$it", "keyword")).accepted) }
        val full = q.admit(entry("seven", "manual"))
        assertFalse(full.accepted)
        assertEquals("seven", full.drops.single().item.cmdId)
        assertEquals("queue_full", full.drops.single().reason)
        assertEquals((1..6).map { "r$it" }, List(6) { q.poll()!!.cmdId })
    }

    @Test fun monotonicExpiryFreesSpaceWithoutDiscardingPendingPieces() {
        var now = 0L
        val q = AudioQueue(ScheduleConfig(max_queue_size = 2)) { now }
        q.admit(entry("old", "keyword")); q.admit(entry("next", piece = true))
        now = AudioQueue.STALE_NS + 1
        val r = q.admit(entry("new", "keyword"))
        assertTrue(r.accepted)
        assertEquals("old", r.drops.single().item.cmdId)
        assertEquals("queue_expired", r.drops.single().reason)
        assertEquals(listOf("new", "next"), List(2) { q.poll()!!.cmdId })
    }

}
