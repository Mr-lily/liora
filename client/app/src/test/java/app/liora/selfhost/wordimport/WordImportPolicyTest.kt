package app.liora.selfhost.wordimport

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WordImportPolicyTest {

    private fun item(
        id: String,
        status: String = "pending",
        reasons: List<String> = emptyList(),
        draft: String = "成稿",
        usage: String = "script",
    ) = WordItem(
        item_id = id,
        job_id = "j1",
        status = status,
        blocking_reason = reasons,
        source_text = "原文 $id",
        facts_text = "事实 $id",
        draft_text = draft,
        usage = usage,
    )

    private fun job(
        vararg items: WordItem,
        committable: List<String> = emptyList(),
        status: String = "pending",
        reasons: Map<String, List<String>> = emptyMap(),
    ) = WordJobDetail(
        job_id = "j1",
        status = status,
        revision = 3,
        room_id = 7,
        items = items.toList(),
        committable_ids = committable,
        reasons = reasons,
    )

    @Test fun `阻断条目不可勾选也不可提交`() {
        val blockedStatus = item("b1", status = "blocked")
        val blockedReason = item("b2", reasons = listOf("价格待核对"))
        val job = job(blockedStatus, blockedReason, item("ok1"), committable = listOf("ok1"))

        assertTrue(WordImportPolicy.isBlocked(blockedStatus))
        assertTrue(WordImportPolicy.isBlocked(blockedReason))
        assertFalse(WordImportPolicy.isSelectable(blockedStatus, job.committable_ids.toSet()))
        assertFalse(WordImportPolicy.isSelectable(blockedReason, job.committable_ids.toSet()))
        assertEquals(setOf("ok1"), WordImportPolicy.selectableIds(job))

        val sanitized = WordImportPolicy.sanitizeSelection(setOf("b1", "b2", "ok1"), job)
        assertEquals(setOf("ok1"), sanitized)
        assertFalse(WordImportPolicy.canCommit(job, setOf("b1", "ok1"), 7))
    }

    @Test fun `可提交集合内的条目才可勾选`() {
        val inList = item("c1", status = "pending")
        val committableStatus = item("c2", status = "committable")
        val other = item("c3", status = "pending")
        val job = job(inList, committableStatus, other, committable = listOf("c1"))

        assertTrue(WordImportPolicy.isSelectable(inList, job.committable_ids.toSet()))
        assertTrue(WordImportPolicy.isSelectable(committableStatus, job.committable_ids.toSet()))
        assertFalse(WordImportPolicy.isSelectable(other, job.committable_ids.toSet()))
        assertEquals(setOf("c1", "c2"), WordImportPolicy.selectableIds(job))
    }

    @Test fun `提交闸门要求房间 非空 条目干净 任务非终态`() {
        val ok = item("ok1", status = "committable")
        val running = job(ok, status = "committable")
        assertTrue(WordImportPolicy.canCommit(running, setOf("ok1"), 7))
        assertFalse(WordImportPolicy.canCommit(running, setOf("ok1"), null))
        assertFalse(WordImportPolicy.canCommit(null, setOf("ok1"), 7))
        assertFalse(WordImportPolicy.canCommit(running, emptySet(), 7))

        val canceled = job(ok, status = "canceled")
        assertFalse(WordImportPolicy.canCommit(canceled, setOf("ok1"), 7))
        val expired = job(ok, status = "expired")
        assertFalse(WordImportPolicy.canCommit(expired, setOf("ok1"), 7))
    }

    @Test fun `阶段与终态判断`() {
        assertTrue(WordImportPolicy.isProgressing("queued"))
        assertTrue(WordImportPolicy.isProgressing("drafting"))
        assertFalse(WordImportPolicy.isProgressing("committable"))
        assertTrue(WordImportPolicy.isTerminal("committed"))
        assertTrue(WordImportPolicy.isTerminal("canceled"))
        assertTrue(WordImportPolicy.isTerminal("failed"))
        assertTrue(WordImportPolicy.isTerminal("expired"))
        assertFalse(WordImportPolicy.isTerminal("pending"))
    }

    @Test fun `高风险事实为冲突或已排除`() {
        assertTrue(WordImportPolicy.isHighRiskFact(WordFact(fact_id = "f1", status = "conflict")))
        assertTrue(WordImportPolicy.isHighRiskFact(WordFact(fact_id = "f2", status = "rejected")))
        assertFalse(WordImportPolicy.isHighRiskFact(WordFact(fact_id = "f3", status = "extracted")))
        assertFalse(WordImportPolicy.isHighRiskFact(WordFact(fact_id = "f4", status = "confirmed")))
    }

    @Test fun `幂等键生成带前缀 同任务复用旧键`() {
        val key = WordImportPolicy.newIdempotencyKey()
        assertTrue(key.startsWith("wi-"))
        assertTrue(key.length > "wi-".length)
        assertEquals(key, WordImportPolicy.reuseOrNewIdempotencyKey(key))
        assertTrue(WordImportPolicy.reuseOrNewIdempotencyKey("").startsWith("wi-"))
        assertTrue(WordImportPolicy.reuseOrNewIdempotencyKey(null).startsWith("wi-"))
    }

    @Test fun `入口仅在配置明确开启时展示 取配置失败保持隐藏`() {
        assertFalse(WordUiState().wizardEnabled)
        assertFalse(WordUiState(config = WordImportConfig(enabled = false)).wizardEnabled)
        assertTrue(WordUiState(config = WordImportConfig(enabled = true)).wizardEnabled)
    }

    @Test fun `身份代次或根地址变化都视为过期身份`() {
        val current = WordIdentity(epoch = 5L, root = "http://a.test/")
        assertTrue(WordImportPolicy.isSameIdentity(current, WordIdentity(5L, "http://a.test/")))
        assertFalse(WordImportPolicy.isSameIdentity(current, WordIdentity(6L, "http://a.test/")))
        assertFalse(WordImportPolicy.isSameIdentity(current, WordIdentity(5L, "http://b.test/")))
        assertFalse(WordImportPolicy.isSameIdentity(null, current))
    }

    @Test fun `阻断明细优先条目自带 其次回查任务原因字典`() {
        val withOwn = item("i1", reasons = listOf("价格待核对"))
        val inDict = item("i2")
        val job = job(withOwn, inDict, reasons = mapOf("i2" to listOf("日期冲突")))
        assertEquals(listOf("价格待核对"), WordImportPolicy.reasonsFor(withOwn, job))
        assertEquals(listOf("日期冲突"), WordImportPolicy.reasonsFor(inDict, job))
    }

    @Test fun `金额数字与字符串都格式化为两位小数带符号`() {
        assertEquals("￥12.50", WordImportPolicy.formatMoney("12.5"))
        assertEquals("￥0.00", WordImportPolicy.formatMoney("0.00"))
        assertEquals("￥8.00", WordImportPolicy.formatMoney("8"))
        assertEquals("￥0.00", WordImportPolicy.formatMoney(""))
    }

    @Test fun `FAQ 内部备注 待核稿一律不可勾选提交`() {
        val script = item("ok1", status = "committable")
        val faq = item("faq1", usage = "faq")
        val internal = item("int1", usage = "internal")
        val pending = item("pr1", usage = "pending_review")
        val job = job(script, faq, internal, pending, committable = listOf("ok1", "faq1", "int1", "pr1"))

        assertTrue(WordImportPolicy.isUsageCommittable(script))
        assertFalse(WordImportPolicy.isUsageCommittable(faq))
        assertFalse(WordImportPolicy.isUsageCommittable(internal))
        assertFalse(WordImportPolicy.isUsageCommittable(pending))

        assertEquals(setOf("ok1"), WordImportPolicy.selectableIds(job))
        assertNotNull(WordImportPolicy.usageBlockedReason(faq))
        assertNotNull(WordImportPolicy.usageBlockedReason(internal))
        assertNotNull(WordImportPolicy.usageBlockedReason(pending))
        assertNull(WordImportPolicy.usageBlockedReason(script))

        val sanitized = WordImportPolicy.sanitizeSelection(setOf("ok1", "faq1", "int1", "pr1"), job)
        assertEquals(setOf("ok1"), sanitized)
        assertFalse(WordImportPolicy.canCommit(job, setOf("faq1", "ok1"), 7))
    }

    @Test fun `stage 进度映射 排队 解析 制稿 待核 可提交`() {
        assertEquals("排队中", WordImportPolicy.stageLabel("queued", "queued"))
        assertEquals("正在解析文档", WordImportPolicy.stageLabel("parsing", "parsing"))
        assertEquals("正在起草话术", WordImportPolicy.stageLabel("drafting", "drafting"))
        assertEquals("待核对", WordImportPolicy.stageLabel("review", "pending"))
        assertEquals("待核对", WordImportPolicy.stageLabel("pending", "pending"))
        assertEquals("核对完成，待提交", WordImportPolicy.stageLabel("committable", "committable"))
        // stage 缺失时回退状态文案。
        assertEquals("解析失败", WordImportPolicy.stageLabel("", "failed"))
    }

    @Test fun `刷新后可提交集合内勾选保留 不在集合内剔除`() {
        val onPage = item("i1", status = "committable")
        val offPage = item("i2", status = "pending")
        val job = job(onPage, offPage, committable = listOf("i1", "i2"))

        // i2 不在当前页条目里，但仍在服务端可提交集合内：刷新保留；i3 不在集合内才剔除。
        val kept = WordImportPolicy.retainedSelection(setOf("i1", "i2", "i3"), job)
        assertEquals(setOf("i1", "i2"), kept)
    }

    @Test fun `提交键带 wc 前缀 同任务复用旧键`() {
        val key = WordImportPolicy.newCommitKey()
        assertTrue(key.startsWith("wc-"))
        assertEquals(key, WordImportPolicy.reuseOrNewCommitKey(key))
        assertTrue(WordImportPolicy.reuseOrNewCommitKey("").startsWith("wc-"))
        assertTrue(WordImportPolicy.reuseOrNewCommitKey(null).startsWith("wc-"))
    }

    @Test fun `付费开关未放开时试听不得走真实 TTS`() {
        assertFalse(WordImportPolicy.realPreviewAllowed(null))
        assertFalse(WordImportPolicy.realPreviewAllowed(WordImportConfig(enabled = true, paid_enabled = false)))
        assertTrue(WordImportPolicy.realPreviewAllowed(WordImportConfig(enabled = true, paid_enabled = true)))
    }
}
