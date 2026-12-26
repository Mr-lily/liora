package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import retrofit2.HttpException

internal const val SPOKEN_PAGE = 8

internal data class SpokenState(
    val ids: List<Int> = emptyList(),
    val offset: Int = 0,
    val preview: SpokenPreview? = null,
    val generated: Boolean = false,
    val busy: Boolean = false,
    val error: String? = null,
    val receipt: String? = null,
    val decisions: Map<Int, SpokenDecision> = emptyMap(),
    val edits: Map<Int, String> = emptyMap(),
) {
    val page get() = ids.drop(offset).take(SPOKEN_PAGE)
    val next get() = offset + page.size < ids.size
    val changes get() = decisions.values.count { it.action != "keep" }
    fun draft(row: SpokenRow) = edits[row.id] ?: row.alternatives.firstOrNull().orEmpty()
    fun edited(row: SpokenRow, text: String) = copy(
        edits = edits + (row.id to text), decisions = decisions - row.id, error = null,
    )
    fun choose(row: SpokenRow, action: String): SpokenState {
        val text = if (action == "accept") draft(row).trim() else ""
        val kind = if (action == "accept" && text !in row.alternatives) "edit" else action
        val item = SpokenDecision(row.id, row.version, kind, text)
        return copy(decisions = if (decisions[row.id] == item) decisions - row.id
            else decisions + (row.id to item), error = null)
    }
}

/** 与导入共用身份代次，切账号即丢弃预览及在途请求的回执。 */
internal class SpokenController(
    private val api: AiliveApi,
    private val scope: CoroutineScope,
    private val identity: () -> Long?,
) {
    private val ui = MutableStateFlow(SpokenState())
    val state = ui.asStateFlow()

    fun reset() { ui.value = SpokenState() }
    fun close() { if (!ui.value.busy) reset() }
    fun open(ids: List<Int>) {
        if (ids.isEmpty() || ui.value.busy) return
        ui.value = SpokenState(ids.distinct())
        load()
    }
    fun next() {
        val s = ui.value
        if (s.busy || !s.next) return
        ui.value = SpokenState(s.ids, s.offset + s.page.size)
        load()
    }
    fun edit(row: SpokenRow, text: String) {
        if (!ui.value.busy && text.codePointCount(0, text.length) <= 300) ui.value = ui.value.edited(row, text)
    }
    fun choose(row: SpokenRow, action: String) {
        if (!ui.value.busy) ui.value = ui.value.choose(row, action)
    }

    private fun request(writing: Boolean, block: suspend (SpokenState, IdentityTag) -> SpokenState) {
        val s = ui.value
        if (s.busy || s.ids.isEmpty()) return
        val epoch = identity() ?: run {
            ui.value = s.copy(error = "正在确认登录状态，请重试")
            return
        }
        ui.value = s.copy(busy = true, error = null)
        scope.launch {
            val result = try {
                block(s, IdentityTag(epoch))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val detail = if (e is HttpException && e.code() in listOf(409, 422)) {
                    sanitizeServerDetail(e.response()?.errorBody()?.string())
                } else null
                val msg = detail ?: when {
                    e is HttpException && e.code() == 404 -> "话术不存在或服务端尚未升级，请刷新"
                    writing -> "操作结果未知，请返回话术列表刷新核对"
                    else -> e.toUserMessage("无法加载，请重试")
                }
                s.copy(error = msg)
            }
            if (epoch == identity()) ui.value = result.copy(busy = false)
        }
    }

    fun load(generate: Boolean = false) = request(false) { s, tag ->
        val versions = if (generate) requireNotNull(s.preview).items.map { it.version } else null
        val result = api.spokenPreview(SpokenRequest(s.page, versions), tag)
        check(result.items.map { it.id } == s.page)
        if (versions != null) check(versions == result.items.map { it.version })
        s.copy(preview = result, generated = generate && result.message.isBlank(),
            error = result.message.ifBlank { null }, decisions = emptyMap(), edits = emptyMap(), receipt = null)
    }

    fun apply(refresh: () -> Unit) {
        if (ui.value.decisions.isEmpty()) return
        request(true) { s, tag ->
            val result = api.spokenApply(SpokenApply(s.decisions.values.toList()), tag)
            if (identity() == tag.epoch) refresh()
            s.copy(receipt = if (result.changed > 0) "已更新 ${result.changed} 条话术" else "已保留原句",
                preview = null, error = null, edits = emptyMap(), decisions = emptyMap())
        }
    }
}
