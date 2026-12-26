package app.liora.selfhost.wordimport

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.wordimport.WordImportPolicy.PAGE_SIZE
import app.liora.selfhost.wordimport.WordImportPolicy.WizardStage
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import java.io.ByteArrayOutputStream
import java.io.InputStream
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody

private const val MAX_FILE_BYTES = 8 * 1024 * 1024
private const val POLL_INTERVAL_MS = 1500L

private class WordDocumentError(message: String) : IllegalArgumentException(message)

internal fun readWordDocument(stream: InputStream): ByteArray {
    val output = ByteArrayOutputStream()
    val chunk = ByteArray(16384)
    while (true) {
        val n = stream.read(chunk)
        if (n < 0) break
        if (n <= 0 || output.size() + n > MAX_FILE_BYTES) {
            throw WordDocumentError("文件过大或不可读，请选择 8 MB 以内的文档")
        }
        output.write(chunk, 0, n)
    }
    if (output.size() == 0) throw WordDocumentError("文档为空，请重新选择")
    return output.toByteArray()
}

data class WordUiState(
    val open: Boolean = false,
    val config: WordImportConfig? = null,
    val stage: WizardStage = WizardStage.PICK,
    val busy: Boolean = false,
    val roomId: Int? = null,
    val templateId: String = "",
    val fileName: String = "",
    val jobId: String? = null,
    val job: WordJobDetail? = null,
    val selected: Set<String> = emptySet(),
    val offset: Int = 0,
    val error: WordImportError? = null,
    /** 409 修订冲突：界面提示重新核对，不沿用旧确认。 */
    val conflict: Boolean = false,
    val receipt: WordCommitReceipt? = null,
    val source: WordSource? = null,
    val previewItemId: String? = null,
    val previewAudioUrl: String? = null,
    val previewBusy: Boolean = false,
    /** 试听走缓存 / 模拟音占位：费用门槛未放开，未调用真实配音。 */
    val previewSimulated: Boolean = false,
    val canceled: Boolean = false,
    /** 服务端已落库但详情未带回执明细：进入回执页并给中文提示，不从条目页拼 ID。 */
    val committedWithoutReceipt: Boolean = false,
) {
    /** 入口可见性：配置未取回或服务端关闭时一律隐藏（fail closed）。 */
    val wizardEnabled: Boolean get() = config?.enabled == true

    /** 任务过期或原文已清理：服务端不再返回原文，界面给出明确提示而不是空白。 */
    val expiredNotice: Boolean
        get() = job?.let { it.status == "expired" || it.scrubbed } == true
}

@HiltViewModel
class WordImportViewModel internal constructor(
    private val gateway: WordGateway,
    private val sessionStore: WordSessionStore,
    @ApplicationContext private val context: Context?,
) : ViewModel() {

    @Inject
    constructor(
        repo: WordImportRepository,
        store: TokenStore,
        @ApplicationContext context: Context,
    ) : this(repo, SharedPreferencesWordSessionStore(context), context)

    private val ui = MutableStateFlow(WordUiState())
    val state = ui.asStateFlow()

    private var snapshot: WordIdentity? = null
    private var pollJob: Job? = null
    /** 建单幂等键：发建单请求之前落盘，回包丢失 / 杀进程后凭同一把键找回任务。 */
    private var createKey: String? = null
    /** 提交幂等键：发提交请求之前落盘，提交回包丢失后凭它回查回执。 */
    private var commitKey: String? = null
    private var pendingBytes: ByteArray? = null
    private var pendingName: String = ""

    init {
        viewModelScope.launch {
            gateway.identityEpoch.collect { epoch ->
                val current = snapshot
                // 首启快照为空：没有旧会话需要清存，不起清存协程，避免与恢复回写凭据的保存竞争。
                if (current != null && current.epoch != epoch) resetIdentity()
            }
        }
        loadConfig()
    }

    // ------------------------------------------------------------ 身份守卫

    private fun stale(id: WordIdentity): Boolean {
        val now = snapshot ?: return true
        return now.epoch != id.epoch || now.root != id.root
    }

    /** 换账号或换服务器后：清空向导状态、取消轮询、清除本机恢复凭据，旧回包不得刷新界面。 */
    private fun resetIdentity() {
        pollJob?.cancel()
        pollJob = null
        createKey = null
        commitKey = null
        pendingBytes = null
        pendingName = ""
        viewModelScope.launch { sessionStore.clear() }
        snapshot = null
        ui.value = WordUiState(config = ui.value.config)
    }

    private fun resetAfterDone() {
        pollJob?.cancel()
        pollJob = null
        createKey = null
        commitKey = null
        pendingBytes = null
        pendingName = ""
        viewModelScope.launch { sessionStore.clear() }
    }

    // ------------------------------------------------------------ 配置与入口

    fun loadConfig() {
        viewModelScope.launch {
            val id = runCatching { gateway.identity() }.getOrNull() ?: return@launch
            snapshot = id
            runCatching { gateway.fetchConfig(id) }
                .onSuccess { config ->
                    if (!stale(id)) ui.value = ui.value.copy(config = config)
                }
                .onFailure {
                    // 取不到配置就隐藏入口，不默认放开。
                    if (!stale(id)) ui.value = ui.value.copy(config = null)
                }
            recoverSession(id)
        }
    }

    /**
     * 杀进程后恢复：先凭本机保存的任务号回查；任务号缺失时按建单键、再按提交键找回同一任务，
     * **不盲目重新上传文档、不换键重传**。原文字节从不落盘；回包丢失 / 离线时保留凭据，下次打开再查。
     */
    private suspend fun recoverSession(id: WordIdentity) {
        val session = sessionStore.load(id) ?: return
        createKey = session.createKey.ifBlank { null }
        commitKey = session.commitKey.ifBlank { null }
        if (!stale(id)) {
            ui.value = ui.value.copy(jobId = session.jobId.ifBlank { null }, busy = true)
        }

        // 分层回查：先任务号，再建单键，最后提交键；任一层回包丢失都用同一把键找回，不换键重传。
        var detail = if (session.jobId.isNotBlank()) {
            runCatching { gateway.jobDetail(id, session.jobId, 0, PAGE_SIZE) }.getOrNull()
        } else {
            null
        }
        if (detail == null && session.createKey.isNotBlank()) {
            detail = runCatching { gateway.findJobByKey(id, session.createKey) }.getOrNull()
        }
        if (detail == null && session.commitKey.isNotBlank()) {
            detail = runCatching { gateway.findJobByKey(id, session.commitKey) }.getOrNull()
        }

        if (detail == null) {
            // 详情暂不可达或按键未查到：保留恢复凭据，不重建任务；下次打开继续回查。
            if (!stale(id)) ui.value = ui.value.copy(busy = false)
            return
        }
        if (stale(id)) return

        val committed = detail.status == "committed" || detail.committed
        if (WordImportPolicy.isTerminal(detail.status)) {
            if (committed) {
                // 杀进程前已提交：以服务端回执进入回执页；回执缺失给中文提示，不从条目页拼 ID。
                pollJob?.cancel()
                pollJob = null
                sessionStore.clear()
                resetAfterDone()
                ui.value = WordUiState(
                    config = ui.value.config,
                    open = ui.value.open,
                    receipt = detail.receipt,
                    committedWithoutReceipt = detail.receipt == null,
                    job = detail,
                    stage = WizardStage.DONE,
                )
            } else {
                sessionStore.clear()
                resetAfterDone()
                ui.value = WordUiState(
                    config = ui.value.config,
                    open = ui.value.open,
                    canceled = detail.status == "canceled",
                )
            }
            return
        }

        // 回包丢失后才补上任务号：凭据里先有键、后有 jobId，同一把键贯穿重试。
        if (session.jobId.isBlank() && detail.job_id.isNotBlank()) {
            sessionStore.save(id, WordSession(detail.job_id, createKey ?: "", commitKey ?: ""))
        }
        applyDetail(detail)
        startPolling(detail.job_id)
    }

    // ------------------------------------------------------------ 开合与选择

    fun open(roomId: Int?) {
        if (ui.value.busy) return
        val hasJob = ui.value.jobId != null
        ui.value = ui.value.copy(
            open = true,
            roomId = roomId ?: ui.value.roomId,
            error = null,
            conflict = false,
            stage = if (hasJob) stageForCurrentJob() else WizardStage.PICK,
        )
        if (hasJob) startPolling(ui.value.jobId!!)
    }

    fun dismiss() {
        pollJob?.cancel()
        pollJob = null
        if (!ui.value.busy) ui.value = ui.value.copy(open = false, error = null, source = null)
    }

    private fun stageForCurrentJob(): WizardStage {
        val job = ui.value.job ?: return WizardStage.PROGRESS
        return when {
            WordImportPolicy.isTerminal(job.status) -> WizardStage.DONE
            WordImportPolicy.isProgressing(job.status) -> WizardStage.PROGRESS
            else -> WizardStage.REVIEW
        }
    }

    fun selectRoom(roomId: Int) {
        ui.value = ui.value.copy(roomId = roomId)
    }

    fun selectTemplate(templateId: String) {
        ui.value = ui.value.copy(templateId = templateId)
    }

    fun clearError() {
        ui.value = ui.value.copy(error = null, conflict = false)
    }

    // ------------------------------------------------------------ 选文件

    fun pickFile(uri: Uri) {
        val start = ui.value
        if (start.busy || uri.scheme != "content") {
            if (start.open && !start.busy) {
                ui.value = start.copy(error = WordImportError.Rejected("请选择系统文件管理器中的文档"))
            }
            return
        }
        val resolver = context?.contentResolver ?: return
        viewModelScope.launch {
            var reading = true
            try {
                val (name, bytes) = withContext(Dispatchers.IO) {
                    val column = OpenableColumns.DISPLAY_NAME
                    val name = resolver.query(uri, arrayOf(column), null, null, null)?.use {
                        if (it.moveToFirst()) it.getString(it.getColumnIndexOrThrow(column)) else null
                    }.orEmpty()
                    val ext = name.substringAfterLast('.', "").lowercase()
                    if (ext != "docx") throw WordDocumentError("暂只支持 DOCX 文档，请另存为 DOCX 后重试")
                    val stream = resolver.openInputStream(uri) ?: throw WordDocumentError("文件无法打开")
                    name to stream.use { readWordDocument(it) }
                }
                reading = false
                pendingName = name
                pendingBytes = bytes
                ui.value = ui.value.copy(fileName = name, error = null)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                val message = when {
                    e is WordDocumentError -> e.message ?: "文档无法读取"
                    reading -> "读取失败，请选择有效的非空 DOCX 文档"
                    else -> "文档读取失败，请重试"
                }
                ui.value = ui.value.copy(error = WordImportError.Rejected(message))
            }
        }
    }

    // ------------------------------------------------------------ 建任务与轮询

    fun startJob() {
        val start = ui.value
        val roomId = start.roomId
        val bytes = pendingBytes
        if (start.busy) return
        if (roomId == null) {
            ui.value = start.copy(error = WordImportError.Rejected("请选择要导入的测试直播间"))
            return
        }
        if (start.templateId.isBlank()) {
            ui.value = start.copy(error = WordImportError.Rejected("请选择话术模板"))
            return
        }
        if (bytes == null) {
            ui.value = start.copy(error = WordImportError.Rejected("请先选择 DOCX 文档"))
            return
        }
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            ui.value = start.copy(busy = true, error = null)
            // 发请求之前先把建单键落盘：回包丢失 / 杀进程后凭同一把键找回任务，不换键重传。
            val key = WordImportPolicy.reuseOrNewIdempotencyKey(createKey)
            createKey = key
            sessionStore.save(id, WordSession(jobId = "", createKey = key, commitKey = ""))
            val part = MultipartBody.Part.createFormData("file", "upload.docx", bytes.toRequestBody())
            runCatching { gateway.createJob(id, part, roomId, start.templateId, key) }
                .onSuccess { created ->
                    if (stale(id)) return@launch
                    // 只落盘任务号与请求键；原文档字节仍只留在内存，不持久化。
                    sessionStore.save(id, WordSession(created.job_id, key, ""))
                    ui.value = ui.value.copy(
                        jobId = created.job_id,
                        stage = WizardStage.PROGRESS,
                        busy = false,
                        receipt = null,
                        committedWithoutReceipt = false,
                        selected = emptySet(),
                        offset = 0,
                    )
                    startPolling(created.job_id)
                }
                .onFailure {
                    if (stale(id)) return@launch
                    // 上传回包丢失：建单键已落盘，重试复用同一把键；保留内存字节，不生成第二条任务。
                    ui.value = ui.value.copy(busy = false, error = mapWordError(it))
                }
        }
    }

    private fun startPolling(jobId: String) {
        pollJob?.cancel()
        pollJob = viewModelScope.launch {
            while (true) {
                val id = runCatching { gateway.identity() }.getOrNull() ?: return@launch
                snapshot = id
                runCatching { gateway.jobDetail(id, jobId, ui.value.offset, PAGE_SIZE) }
                    .onSuccess { detail ->
                        if (stale(id)) return@launch
                        applyDetail(detail)
                        if (WordImportPolicy.isTerminal(detail.status)) {
                            // 终态（含已入库）：凭据清空，回执已由 applyDetail 写进界面态保留。
                            sessionStore.clear()
                            resetAfterDone()
                            return@launch
                        }
                    }
                    .onFailure {
                        if (stale(id)) return@launch
                        // 单次轮询失败不打断界面，下一轮继续。
                    }
                delay(POLL_INTERVAL_MS)
            }
        }
    }

    private fun applyDetail(detail: WordJobDetail) {
        // 刷新 / 重传后保留原勾选：以服务端可提交集合为准做交集清洗，不在当前页缺载时静默清空。
        val kept = WordImportPolicy.retainedSelection(ui.value.selected, detail)
        val committed = detail.status == "committed" || detail.committed
        val stage = when {
            WordImportPolicy.isTerminal(detail.status) -> WizardStage.DONE
            WordImportPolicy.isProgressing(detail.status) -> WizardStage.PROGRESS
            else -> WizardStage.REVIEW
        }
        ui.value = ui.value.copy(
            job = detail,
            jobId = detail.job_id,
            roomId = detail.room_id ?: ui.value.roomId,
            selected = kept,
            stage = stage,
            conflict = false,
            receipt = detail.receipt ?: ui.value.receipt,
            committedWithoutReceipt = committed && detail.receipt == null,
        )
    }

    fun loadMore() {
        val job = ui.value.job ?: return
        if (ui.value.busy) return
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            val nextOffset = ui.value.offset + PAGE_SIZE
            runCatching { gateway.jobDetail(id, job.job_id, nextOffset, PAGE_SIZE) }
                .onSuccess { detail ->
                    if (stale(id)) return@launch
                    val merged = job.items + detail.items.filterNot { existing ->
                        job.items.any { it.item_id == existing.item_id }
                    }
                    ui.value = ui.value.copy(
                        job = detail.copy(items = merged, facts = detail.facts.ifEmpty { job.facts }),
                        offset = nextOffset,
                    )
                }
                .onFailure { if (!stale(id)) ui.value = ui.value.copy(error = mapWordError(it)) }
        }
    }

    // ------------------------------------------------------------ 条目核对

    fun toggleItem(item: WordItem) {
        val job = ui.value.job ?: return
        if (WordImportPolicy.isBlocked(item)) return
        if (WordImportPolicy.usageBlockedReason(item) != null) return
        val selectable = WordImportPolicy.selectableIds(job)
        if (item.item_id !in selectable) return
        val next = if (item.item_id in ui.value.selected) {
            ui.value.selected - item.item_id
        } else {
            ui.value.selected + item.item_id
        }
        ui.value = ui.value.copy(selected = next)
    }

    fun patchFact(fact: WordFact, status: String, note: String = "") {
        val job = ui.value.job ?: return
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            ui.value = ui.value.copy(busy = true, error = null)
            runCatching {
                gateway.patchFact(
                    id,
                    job.job_id,
                    fact.fact_id,
                    WordFactPatchBody(job.revision, status, null, note.ifBlank { null }),
                )
            }.onSuccess { ack ->
                if (stale(id)) return@launch
                val affected = ack.affected_item_ids.toSet()
                val items = job.items.map {
                    if (it.item_id in affected) it.copy(status = "pending") else it
                }
                ui.value = ui.value.copy(
                    job = job.copy(revision = ack.revision, items = items),
                    selected = ui.value.selected - affected,
                    busy = false,
                )
            }.onFailure {
                if (stale(id)) return@launch
                val error = mapWordError(it)
                ui.value = ui.value.copy(
                    busy = false,
                    error = error,
                    conflict = error is WordImportError.RevisionConflict,
                )
            }
        }
    }

    fun regenerate(item: WordItem) {
        val job = ui.value.job ?: return
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            ui.value = ui.value.copy(busy = true, error = null)
            runCatching {
                gateway.regenerate(id, job.job_id, item.item_id, WordRegenBody(job.revision))
            }.onSuccess { ack ->
                if (stale(id)) return@launch
                val replaced = ack.item
                val items = job.items.map {
                    if (it.item_id == item.item_id) replaced ?: it else it
                }
                ui.value = ui.value.copy(
                    job = job.copy(revision = ack.revision, items = items),
                    selected = ui.value.selected - item.item_id,
                    busy = false,
                )
            }.onFailure {
                if (stale(id)) return@launch
                val error = mapWordError(it)
                ui.value = ui.value.copy(
                    busy = false,
                    error = error,
                    conflict = error is WordImportError.RevisionConflict,
                )
            }
        }
    }

    fun lookupSource(sourceId: String) {
        val job = ui.value.job ?: return
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            runCatching { gateway.source(id, job.job_id, sourceId) }
                .onSuccess { source -> if (!stale(id)) ui.value = ui.value.copy(source = source) }
                .onFailure { if (!stale(id)) ui.value = ui.value.copy(error = mapWordError(it)) }
        }
    }

    fun closeSource() {
        ui.value = ui.value.copy(source = null)
    }

    // ------------------------------------------------------------ 试听（费用门槛）

    fun previewItem(item: WordItem) {
        if (item.draft_text.isBlank()) return
        viewModelScope.launch {
            val id = runCatching { gateway.identity() }.getOrNull() ?: return@launch
            snapshot = id
            // 费率未核实 / 付费开关未生效：不直调真实 TTS，只给缓存 / 模拟音占位提示。
            if (!WordImportPolicy.realPreviewAllowed(ui.value.config)) {
                ui.value = ui.value.copy(
                    previewBusy = false,
                    previewItemId = item.item_id,
                    previewAudioUrl = null,
                    previewSimulated = true,
                )
                return@launch
            }
            ui.value = ui.value.copy(
                previewBusy = true,
                previewItemId = item.item_id,
                previewAudioUrl = null,
                previewSimulated = false,
            )
            runCatching { gateway.synthesizePreview(id, item.draft_text) }
                .onSuccess { resp ->
                    if (stale(id)) return@launch
                    ui.value = ui.value.copy(previewBusy = false, previewAudioUrl = resp.url)
                }
                .onFailure {
                    if (stale(id)) return@launch
                    ui.value = ui.value.copy(previewBusy = false, error = mapWordError(it))
                }
        }
    }

    fun clearPreview() {
        ui.value = ui.value.copy(
            previewItemId = null,
            previewAudioUrl = null,
            previewBusy = false,
            previewSimulated = false,
        )
    }

    // ------------------------------------------------------------ 提交 / 取消

    fun commit() {
        val s = ui.value
        val job = s.job ?: return
        val clean = WordImportPolicy.sanitizeSelection(s.selected, job)
        if (!WordImportPolicy.canCommit(job, clean, s.roomId)) {
            ui.value = s.copy(error = WordImportError.Rejected("存在不可提交的条目，请取消勾选后重试"))
            return
        }
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            ui.value = s.copy(busy = true, error = null, conflict = false)
            // 发提交请求之前先落盘提交键：回包丢失后凭提交键回查回执，不换键重提。
            val key = WordImportPolicy.reuseOrNewCommitKey(commitKey)
            commitKey = key
            sessionStore.save(id, WordSession(job.job_id, createKey ?: "", key))
            runCatching {
                gateway.commit(
                    id,
                    job.job_id,
                    WordCommitBody(
                        revision = job.revision,
                        room_id = s.roomId,
                        item_ids = clean.toList(),
                        idempotency_key = key,
                    ),
                )
            }.onSuccess { result ->
                if (stale(id)) return@launch
                pollJob?.cancel()
                pollJob = null
                sessionStore.clear()
                resetAfterDone()
                ui.value = ui.value.copy(
                    busy = false,
                    receipt = result.receipt,
                    committedWithoutReceipt = false,
                    stage = WizardStage.DONE,
                    job = job.copy(revision = result.revision),
                )
            }.onFailure {
                if (stale(id)) return@launch
                val error = mapWordError(it)
                if (error is WordImportError.Unknown) {
                    // 提交结果未知：先回查任务详情 / 回执，再决定是否重提，不盲目重复提交。
                    reconcileAfterUnknownCommit(id, job.job_id)
                } else {
                    ui.value = ui.value.copy(
                        busy = false,
                        error = error,
                        conflict = error is WordImportError.RevisionConflict,
                    )
                }
            }
        }
    }

    /**
     * 结果未知时回查：先按任务号查详情，详情没有再凭提交键找回。已落库则**以服务端返回的真实回执为准**；
     * 回执字段缺失时兼容兜住并给中文提示，不从第一页条目自行拼 ID；仍在处理则提示稍后凭同一任务重试。
     */
    private suspend fun reconcileAfterUnknownCommit(id: WordIdentity, jobId: String) {
        val detail = runCatching { gateway.jobDetail(id, jobId, 0, PAGE_SIZE) }
            .getOrNull()
            ?: commitKey?.let { runCatching { gateway.findJobByKey(id, it) }.getOrNull() }

        if (detail == null) {
            if (!stale(id)) {
                ui.value = ui.value.copy(
                    busy = false,
                    error = WordImportError.Rejected("提交结果暂未确认，网络恢复后可凭同一任务重试"),
                )
            }
            return
        }
        if (stale(id)) return

        val committed = detail.status == "committed" || detail.committed
        if (committed) {
            pollJob?.cancel()
            pollJob = null
            sessionStore.clear()
            resetAfterDone()
            ui.value = ui.value.copy(
                busy = false,
                receipt = detail.receipt,
                committedWithoutReceipt = detail.receipt == null,
                stage = WizardStage.DONE,
                job = detail,
            )
        } else {
            ui.value = ui.value.copy(
                busy = false,
                error = WordImportError.Rejected("提交结果暂未确认，已回查任务状态，可稍后重试"),
            )
        }
    }

    fun cancelJob() {
        val job = ui.value.job ?: return
        viewModelScope.launch {
            val id = gateway.identity()
            snapshot = id
            runCatching { gateway.cancel(id, job.job_id) }
                .onSuccess {
                    if (stale(id)) return@launch
                    pollJob?.cancel()
                    pollJob = null
                    sessionStore.clear()
                    resetAfterDone()
                    ui.value = WordUiState(
                        config = ui.value.config,
                        open = true,
                        canceled = true,
                        stage = WizardStage.PICK,
                    )
                }
                .onFailure {
                    if (!stale(id)) ui.value = ui.value.copy(error = mapWordError(it))
                }
        }
    }

    override fun onCleared() {
        pollJob?.cancel()
        super.onCleared()
    }

    // ------------------------------------------------------------ 测试接缝

    internal companion object {
        fun forTest(gateway: WordGateway, store: WordSessionStore): WordImportViewModel =
            WordImportViewModel(gateway, store, null)
    }

    /** 测试接缝：绕过文件选择器直接装入待上传字节（生产路径仍走系统文件选择器）。 */
    internal fun seedFileForTest(name: String, bytes: ByteArray) {
        pendingName = name
        pendingBytes = bytes
    }

    /** 测试接缝：替代受保护的 onCleared，释放轮询协程。 */
    internal fun disposeForTest() = onCleared()

    internal fun debugJobKey(): String? = createKey

    internal fun debugCommitKey(): String? = commitKey
}
