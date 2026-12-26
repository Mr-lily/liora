package app.liora.selfhost.wordimport

import kotlinx.serialization.Serializable

/**
 * Word 话术导入 V2 数据对象，字段与冻结契约一一对应（前缀 `/api/v1/scripts/import/word`）。
 * 协议字段名保持 snake_case 原样；界面展示由 Policy 与 Screens 收敛为简体中文。
 */

// ---- GET /config ----

@Serializable
data class WordTemplateStep(
    val order: Int = 0,
    val name: String = "",
    val allowed_fact_types: List<String> = emptyList(),
    val required_conditions: List<String> = emptyList(),
    val transition: String = "",
    val style: String = "",
    val examples: List<String> = emptyList(),
    val max_chars: Int = 0,
)

@Serializable
data class WordTemplate(
    val template_id: String = "",
    val version: String = "",
    val product_type: String = "",
    val steps: List<WordTemplateStep> = emptyList(),
)

@Serializable
data class WordImportConfig(
    val enabled: Boolean = false,
    val paid_enabled: Boolean = false,
    val faq_export_enabled: Boolean = false,
    val templates: List<WordTemplate> = emptyList(),
)

// ---- GET /jobs/{id} ----

@Serializable
data class WordCost(
    val requests: Int = 0,
    val input_tokens: Int = 0,
    val output_tokens: Int = 0,
    @Serializable(with = LenientMoneySerializer::class)
    val amount_cny: String = "0.00",
    val budget_exhausted: Boolean = false,
)

@Serializable
data class WordSource(
    val source_id: String = "",
    @Serializable(with = LenientIdSerializer::class)
    val job_id: String = "",
    val doc_sha256: String = "",
    val kind: String = "",
    @Serializable(with = StringListSerializer::class)
    val section_path: List<String> = emptyList(),
    val block_index: Int? = null,
    val table_index: Int? = null,
    val row: Int? = null,
    val col: Int? = null,
    val char_start: Int? = null,
    val char_end: Int? = null,
    val text: String = "",
)

@Serializable
data class WordFact(
    val fact_id: String = "",
    @Serializable(with = LenientIdSerializer::class)
    val job_id: String = "",
    val product: String = "",
    val attribute: String = "",
    val raw_value: String = "",
    val normalized_value: String? = null,
    val unit: String = "",
    val time_cond: String = "",
    val conditions: List<String> = emptyList(),
    val source_ids: List<String> = emptyList(),
    val status: String = "extracted",
    val origin: String = "word",
    val note: String = "",
)

@Serializable
data class WordItem(
    val item_id: String = "",
    @Serializable(with = LenientIdSerializer::class)
    val job_id: String = "",
    val revision: Int = 0,
    val source_text: String = "",
    val facts_text: String = "",
    val draft_text: String = "",
    val step: String = "",
    val role: String = "anchor",
    val trigger: String = "always",
    val keywords: List<String> = emptyList(),
    val source_ids: List<String> = emptyList(),
    val fact_ids: List<String> = emptyList(),
    val status: String = "pending",
    @Serializable(with = StringListSerializer::class)
    val blocking_reason: List<String> = emptyList(),
    /** 用途分类：script 话术 / faq 问答 / internal 内部 / pending_review 待核稿；字段缺失按 script 兜住。 */
    val usage: String = "script",
)

/** FAQ 审核稿条目：只读展示，不可勾选、不可提交。 */
@Serializable
data class WordReviewItem(
    val faq_id: String = "",
    val product: String = "",
    @Serializable(with = StringListSerializer::class)
    val question_variants: List<String> = emptyList(),
    @Serializable(with = StringListSerializer::class)
    val keywords: List<String> = emptyList(),
    val answer_text: String = "",
    val status: String = "",
    val notes: String = "",
)

@Serializable
data class WordJobDetail(
    @Serializable(with = LenientIdSerializer::class)
    val job_id: String = "",
    val status: String = "",
    val stage: String = "",
    val revision: Int = 0,
    val room_id: Int? = null,
    val template_id: String = "",
    val template_version: String = "",
    val doc_sha256: String = "",
    val items: List<WordItem> = emptyList(),
    val facts: List<WordFact> = emptyList(),
    val committable_ids: List<String> = emptyList(),
    @Serializable(with = ReasonsMapSerializer::class)
    val reasons: Map<String, List<String>> = emptyMap(),
    /** FAQ 审核稿（只读，不可提交）；线协议字段 `review_draft`，兼容对象包裹与数组两种形状。 */
    @Serializable(with = ReviewDraftSerializer::class)
    @kotlinx.serialization.SerialName("review_draft")
    val review_items: List<WordReviewItem> = emptyList(),
    val cost: WordCost = WordCost(),
    val expires_at: String = "",
    /** 原文已被清理（过期 / 脱敏）：界面不得把空白原文当成正常状态。 */
    val scrubbed: Boolean = false,
    /** 服务端权威提交回执；缺失 / null 表示本轮详情未带回执，不从条目页自行拼 ID。 */
    @Serializable(with = ReceiptSerializer::class)
    val receipt: WordCommitReceipt? = null,
    /** 兼容读取：部分形状用独立布尔位表达已入库；与 `status == "committed"` 互为兜底。 */
    val committed: Boolean = false,
)

// ---- POST /jobs ----

@Serializable
data class WordJobCreated(
    @Serializable(with = LenientIdSerializer::class)
    val job_id: String = "",
    val status: String = "",
)

// ---- PATCH /jobs/{id}/facts/{fact_id} ----

@Serializable
data class WordFactPatchBody(
    val revision: Int,
    val status: String,
    val normalized_value: String? = null,
    val note: String? = null,
)

@Serializable
data class WordFactPatchAck(
    val revision: Int = 0,
    val affected_item_ids: List<String> = emptyList(),
)

// POST /jobs/{id}/items/{item_id}/regenerate

@Serializable
data class WordRegenBody(val revision: Int)

@Serializable
data class WordRegenAck(
    val item: WordItem? = null,
    val revision: Int = 0,
)

// POST /jobs/{id}/commit

@Serializable
data class WordCommitBody(
    val revision: Int,
    val room_id: Int?,
    val item_ids: List<String> = emptyList(),
    val idempotency_key: String = "",
)

@Serializable
data class WordCommitReceipt(
    @Serializable(with = LenientStringListSerializer::class)
    val created_ids: List<String> = emptyList(),
    @Serializable(with = LenientStringListSerializer::class)
    val skipped: List<String> = emptyList(),
    @Serializable(with = LenientStringListSerializer::class)
    val blocked: List<String> = emptyList(),
)

@Serializable
data class WordCommitResult(
    val receipt: WordCommitReceipt = WordCommitReceipt(),
    val revision: Int = 0,
)
