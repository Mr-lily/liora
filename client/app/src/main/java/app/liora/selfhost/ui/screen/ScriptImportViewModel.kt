package app.liora.selfhost.ui.screen

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.ScriptImport
import app.liora.selfhost.network.ScriptPreview
import app.liora.selfhost.network.toUserMessage
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import java.io.ByteArrayOutputStream
import java.io.InputStream
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody

internal const val MAX_FILE_BYTES = 8 * 1024 * 1024
private val extensions = setOf("txt", "text", "md", "markdown", "csv", "tsv", "json", "docx", "xlsx")

private class DocumentError(message: String) : IllegalArgumentException(message)

internal fun readDocument(stream: InputStream): ByteArray {
    val output = ByteArrayOutputStream()
    val chunk = ByteArray(16384)
    while (true) {
        val n = stream.read(chunk)
        if (n < 0) break
        if (n <= 0 || output.size() + n > MAX_FILE_BYTES) throw DocumentError("文件过大或不可读，请选择 8 MB 以内的文档")
        output.write(chunk, 0, n)
    }
    if (output.size() == 0) throw DocumentError("文档为空，请重新选择")
    return output.toByteArray()
}

internal fun ScriptPreview.selectable(): Set<Int> {
    val existing = existing_indices.toSet()
    val seen = mutableSetOf<String>()
    return items.indices.filterTo(mutableSetOf()) { i ->
        val text = items[i].text.trim()
        i !in existing && text.isNotBlank() && text.codePointCount(0, text.length) <= 300 &&
            !text.contains('\uFFFD') && !text.contains('\u0000') && !text.contains("锟斤拷") && seen.add(text)
    }
}

internal fun ScriptPreview.initialSelection(ai: Boolean) =
    if (ai && ai_status == "complete") selectable() else emptySet()

data class ImportUi(
    val open: Boolean = false,
    val room: Int? = null,
    val busy: Boolean = false,
    val file: String = "",
    val ai: Boolean = true,
    val preview: ScriptPreview? = null,
    val eligible: Set<Int> = emptySet(),
    val selected: Set<Int> = emptySet(),
    val error: String? = null,
    val receipt: String? = null,
    val createdIds: List<Int> = emptyList(),
)

@HiltViewModel
class ScriptImportViewModel @Inject constructor(
    private val api: AiliveApi,
    private val store: TokenStore,
    @ApplicationContext private val context: Context,
) : ViewModel() {
    private val ui = MutableStateFlow(ImportUi())
    val state = ui.asStateFlow()
    private var epoch: Long? = null
    internal val spoken = SpokenController(api, viewModelScope) { epoch }

    init {
        viewModelScope.launch {
            store.identityEpoch.collect { now ->
                if (epoch != now) {
                    ui.value = ImportUi()
                    spoken.reset()
                }
                epoch = now
            }
        }
    }

    fun open(room: Int?) {
        if (!ui.value.busy) ui.value = ImportUi(open = true, room = room)
    }

    fun dismiss() {
        if (!ui.value.busy) ui.value = ImportUi()
    }

    fun select(indices: Set<Int>) {
        if (!ui.value.busy) ui.value = ui.value.copy(selected = indices.intersect(ui.value.eligible))
    }

    fun preview(uri: Uri, ai: Boolean) {
        val start = ui.value
        val id = epoch ?: return
        if (!start.open || start.busy || uri.scheme != "content") {
            if (start.open && !start.busy) ui.value = start.copy(error = "请选择系统文件管理器中的文档")
            return
        }
        ui.value = ImportUi(open = true, room = start.room, ai = ai, busy = true)
        viewModelScope.launch {
            var reading = true
            try {
                val (name, part) = withContext(Dispatchers.IO) {
                    val resolver = context.contentResolver
                    val column = OpenableColumns.DISPLAY_NAME
                    val name = resolver.query(uri, arrayOf(column), null, null, null)?.use {
                        if (it.moveToFirst()) it.getString(it.getColumnIndexOrThrow(column)) else null
                    }.orEmpty()
                    val ext = name.substringAfterLast('.', "").lowercase()
                    if (ext !in extensions) throw DocumentError("不支持此格式，请另存为 TXT、DOCX 或 XLSX")
                    val bytes = resolver.openInputStream(uri)?.use { readDocument(it) }
                        ?: throw IllegalArgumentException("文件无法打开")
                    // 不把本地路径或原文件名发送给服务器。
                    name to MultipartBody.Part.createFormData("file", "upload.$ext", bytes.toRequestBody())
                }
                reading = false
                if (epoch != id) return@launch
                val result = api.previewScripts(part, start.room, ai, IdentityTag(id))
                if (epoch != id) return@launch
                val allowed = result.selectable()
                ui.value = ui.value.copy(file = name, preview = result, eligible = allowed, busy = false,
                    selected = result.initialSelection(ai))
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val message = when {
                    e is DocumentError -> e.message
                    reading -> "读取失败，请选择有效的非空文档，支持 TXT、MD、CSV、TSV、JSON、DOCX、XLSX"
                    else -> e.toUserMessage("文档识别失败，请检查格式和编码后重试")
                }
                if (epoch == id) ui.value = ui.value.copy(busy = false, error = message)
            }
        }
    }

    fun commit(refresh: () -> Unit) {
        val current = ui.value
        val id = epoch ?: return
        val items = current.preview?.items ?: return
        if (current.busy || current.selected.isEmpty()) return
        val body = ScriptImport(items.filterIndexed { i, _ -> i in current.selected }, current.room)
        ui.value = current.copy(busy = true, error = null)
        viewModelScope.launch {
            try {
                val result = api.commitScripts(body, IdentityTag(id))
                if (epoch != id) return@launch
                ui.value = ImportUi(
                    open = true, room = current.room,
                    createdIds = result.created_ids.takeIf { it.distinct().size == result.created } ?: emptyList(),
                    receipt = "已导入 ${result.created} 条，跳过重复 ${result.skipped_existing} 条、无效 ${result.skipped_invalid} 条",
                )
                refresh()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (epoch == id) ui.value = current.copy(busy = false,
                    error = e.toUserMessage("导入结果未知") + "。请刷新列表核对后再试")
            }
        }
    }
}
