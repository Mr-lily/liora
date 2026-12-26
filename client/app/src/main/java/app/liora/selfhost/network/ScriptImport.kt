package app.liora.selfhost.network

import kotlinx.serialization.Serializable

@Serializable
data class ScriptCandidate(
    val text: String,
    val role: String = "anchor",
    val trigger: String = "always",
    val keywords: List<String> = emptyList(),
    val priority: Int = 0,
)

@Serializable
data class ExcludedCandidate(val text: String, val reason: String = "")

@Serializable
data class ScriptPreview(
    val items: List<ScriptCandidate>,
    val ai_status: String = "legacy",
    val duplicates_in_file: Int = 0,
    val already_exists: Int = 0,
    val existing_indices: List<Int> = emptyList(),
    val warnings: List<String> = emptyList(),
    val excluded: List<ExcludedCandidate> = emptyList(),
)

@Serializable
data class ScriptImport(val items: List<ScriptCandidate>, val room_id: Int?)

@Serializable
data class ImportResult(
    val created: Int, val skipped_existing: Int, val skipped_invalid: Int,
    val created_ids: List<Int> = emptyList(),
)

@Serializable
data class SpokenRequest(val ids: List<Int>, val versions: List<String>? = null)

@Serializable
data class SpokenRow(
    val id: Int, val version: String, val text: String, val scene: String, val role: String,
    val room_id: Int?, val reason: String = "", val alternatives: List<String> = emptyList(),
    val restore_text: String = "",
)

@Serializable
data class SpokenPreview(val items: List<SpokenRow>, val model: String, val message: String = "")

@Serializable
data class SpokenDecision(val id: Int, val version: String, val action: String, val text: String = "")

@Serializable
data class SpokenApply(val items: List<SpokenDecision>)

@Serializable
data class SpokenReceipt(val changed: Int)
