package app.liora.selfhost.wordimport

import java.util.UUID

/**
 * Word 导入 V2 的纯逻辑规则：条目可否勾选、提交前本地复核、阶段与状态文案、幂等键。
 * 不依赖 Android 框架，便于 JVM 单测直接覆盖。
 */
object WordImportPolicy {

    const val PAGE_SIZE = 20
    private const val IDEMPOTENCY_PREFIX = "wi"
    private const val COMMIT_PREFIX = "wc"

    /** 向导内部分阶段：选文件与房间 → 可离开的进度 → 三栏核对 → 回执。 */
    enum class WizardStage { PICK, PROGRESS, REVIEW, DONE }

    /** 后台任务仍在处理，进度页继续轮询。 */
    fun isProgressing(status: String): Boolean = status in setOf(
        "queued", "parsing", "drafting", "running", "paused",
    )

    /** 终态：不再轮询，迟到结果不可重新启用。 */
    fun isTerminal(status: String): Boolean = status in setOf(
        "committed", "canceled", "failed", "expired", "budget_exhausted",
    )

    /** 阻断条目：状态 blocked 或带阻断原因，不可勾选、不可提交。 */
    fun isBlocked(item: WordItem): Boolean =
        item.status == "blocked" || item.blocking_reason.isNotEmpty()

    /** 用途分类归一：字段缺失或空值按 script 兜住。 */
    fun usageOf(item: WordItem): String = item.usage.trim().ifBlank { "script" }

    /** 只有话术稿（script）可勾选提交；FAQ / 内部备注 / 待核稿一律不可提交。 */
    fun isUsageCommittable(item: WordItem): Boolean = usageOf(item) == "script"

    /** 非话术用途的界面原因；null 表示用途本身不阻断。 */
    fun usageBlockedReason(item: WordItem): String? = when (usageOf(item)) {
        "faq" -> "FAQ 问答仅作审核稿，不可提交"
        "internal" -> "内部备注不进入播报"
        "pending_review" -> "待审核稿尚未核准，不可提交"
        else -> null
    }

    fun usageLabel(usage: String): String = when (usage.trim()) {
        "faq" -> "FAQ 问答"
        "internal" -> "内部备注"
        "pending_review" -> "待审核稿"
        else -> "话术"
    }

    /** 条目阻断明细：优先条目自带原因，其次任务 reasons 字典按 item_id 回查。 */
    fun reasonsFor(item: WordItem, job: WordJobDetail): List<String> =
        item.blocking_reason.ifEmpty { job.reasons[item.item_id].orEmpty() }

    /** 金额格式化：数字或字符串原值 → ￥ 两位小数。 */
    fun formatMoney(raw: String): String {
        val amount = raw.trim().removePrefix("￥").toDoubleOrNull()
        return if (amount == null) raw.ifBlank { "￥0.00" } else "￥%.2f".format(amount)
    }

    /** 可勾选：用途为话术、未阻断，且状态 committable 或出现在服务端可提交集合内。 */
    fun isSelectable(item: WordItem, committableIds: Set<String>): Boolean =
        isUsageCommittable(item) &&
            !isBlocked(item) &&
            (item.status == "committable" || item.item_id in committableIds)

    /** 轮询进度：优先用服务端 stage（排队 → 解析 → 制稿 → 待核 → 可提交），缺失时回退 status。 */
    fun stageLabel(stage: String, status: String): String = when (stage.trim()) {
        "queued" -> "排队中"
        "parsing" -> "正在解析文档"
        "drafting", "running" -> "正在起草话术"
        "review", "pending" -> "待核对"
        "committable" -> "核对完成，待提交"
        else -> statusLabel(status)
    }

    fun selectableIds(job: WordJobDetail): Set<String> =
        job.items.filter { isSelectable(it, job.committable_ids.toSet()) }
            .map { it.item_id }
            .toSet()

    /** 提交前本地再筛一遍：阻断条目、不在可提交集合内的一律剔除。 */
    fun sanitizeSelection(selected: Set<String>, job: WordJobDetail): Set<String> =
        selected intersect selectableIds(job)

    /**
     * 刷新 / 重传后保留原勾选：以服务端可提交集合 `committable_ids` 为准做交集清洗。
     * 当前页缺载但仍在服务端可提交集合内的条目不丢；只有明确不在可提交集合、或当前页已
     * 阻断 / 非话术用途的条目才剔除，不静默清空整组勾选。
     */
    fun retainedSelection(selected: Set<String>, job: WordJobDetail): Set<String> {
        val committable = job.committable_ids.toSet()
        val onPageSelectable = selectableIds(job)
        return selected.filter { it in committable || it in onPageSelectable }.toSet()
    }

    /**
     * 本地提交闸门：必须有绑定房间（全局池禁止写）、存在未阻断的勾选项、任务未终态。
     */
    fun canCommit(job: WordJobDetail?, selected: Set<String>, roomId: Int?): Boolean {
        if (job == null || roomId == null || isTerminal(job.status)) return false
        val clean = sanitizeSelection(selected, job)
        return clean.isNotEmpty() && clean.size == selected.size
    }

    /** 高风险事实：冲突或被拒绝，需要人工优先核对。 */
    fun isHighRiskFact(fact: WordFact): Boolean = fact.status in setOf("conflict", "rejected")

    /**
     * 试听费用门槛：付费开关未生效（费率未核实）前，不直调真实 TTS，
     * 只允许已缓存音频或模拟音占位。开关默认关闭，fail closed。
     */
    fun realPreviewAllowed(config: WordImportConfig?): Boolean = config?.paid_enabled == true

    fun statusLabel(status: String): String = when (status) {
        "queued" -> "排队中"
        "parsing" -> "正在解析文档"
        "drafting", "running" -> "正在起草话术"
        "paused" -> "处理已暂停"
        "pending" -> "待核对"
        "committable" -> "核对完成，待提交"
        "blocked" -> "存在阻断条目"
        "committed" -> "已入库"
        "canceled" -> "任务已取消"
        "failed" -> "解析失败"
        "expired" -> "任务已过期"
        "budget_exhausted" -> "预算已耗尽"
        else -> "处理中"
    }

    /** FAQ 审核稿状态：只读展示，不参与提交闸门。 */
    fun reviewStatusLabel(status: String): String = when (status.trim()) {
        "approved" -> "已核准"
        "rejected" -> "已排除"
        "conflict" -> "存在冲突"
        "pending_review", "pending" -> "待审核"
        else -> "待审核"
    }

    fun factStatusLabel(status: String): String = when (status) {
        "extracted" -> "待核对"
        "confirmed" -> "已确认"
        "rejected" -> "已排除"
        "conflict" -> "存在冲突"
        else -> "待核对"
    }

    /** 新的幂等键；同一任务的重试与提交复用同一把键，避免服务端重复建单。 */
    fun newIdempotencyKey(): String =
        "$IDEMPOTENCY_PREFIX-${UUID.randomUUID()}"

    fun reuseOrNewIdempotencyKey(previous: String?): String =
        previous?.takeIf { it.isNotBlank() } ?: newIdempotencyKey()

    /** 新的提交幂等键；同一任务的重试提交复用同一把键，服务端按键 + 请求指纹幂等去重。 */
    fun newCommitKey(): String = "$COMMIT_PREFIX-${UUID.randomUUID()}"

    fun reuseOrNewCommitKey(previous: String?): String =
        previous?.takeIf { it.isNotBlank() } ?: newCommitKey()

    /** 身份代次与根地址都一致才视为同一身份；任一变化，旧回包都必须丢弃。 */
    fun isSameIdentity(a: WordIdentity?, b: WordIdentity): Boolean =
        a != null && a.epoch == b.epoch && a.root == b.root
}
