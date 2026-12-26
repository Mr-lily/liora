package app.liora.selfhost.ui.screen

import android.content.Context
import android.net.Uri
import android.media.MediaPlayer
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.live.SessionPhase
import kotlinx.coroutines.Job
import android.provider.OpenableColumns
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.data.VoiceCloneReceiptStore
import app.liora.selfhost.data.voiceCloneOwner
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.VoiceOut
import app.liora.selfhost.network.toUserMessage
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

data class VoiceCloneForm(
    val name: String = "",
    val sample: VoiceSampleInfo? = null,
    val authorized: Boolean = false,
    val error: String? = null,
) {
    val complete: Boolean get() = voiceCloneName(name) != null && sample != null && authorized
}

data class VoiceUiState(
    val loading: Boolean = true,
    val voices: List<VoiceOut> = emptyList(),
    val listError: String? = null,
    val actionError: String? = null,
    val notice: String? = null,
    val canOpenClone: Boolean = false,
    val audioMode: String = "unknown",
    val previewId: Int? = null,
    val form: VoiceCloneForm? = null,
    val readingSampleInfo: Boolean = false,
    val submitting: Boolean = false,
    val refreshingVoiceId: Int? = null,
    val needsReview: Boolean = false,
    val reviewLoaded: Boolean = false,
    val clearingReview: Boolean = false,
) {
    val working: Boolean get() = readingSampleInfo || submitting || refreshingVoiceId != null || clearingReview
    val canSubmit: Boolean get() = canOpenClone && !loading && !working && !needsReview && form?.complete == true
}

@HiltViewModel
class VoiceViewModel @Inject constructor(
    private val api: AiliveApi,
    private val store: TokenStore,
    private val journal: VoiceCloneReceiptStore,
    @ApplicationContext private val context: Context,
    private val previewGateway: VoicePreviewGateway,
    private val live: LiveManager,
) : ViewModel() {
    private val ui = MutableStateFlow(VoiceUiState())
    val state = ui.asStateFlow()
    private var epoch: Long? = null
    private var formRevision = 0L
    private var pickerRevision: Long? = null
    private var selectedUri: Uri? = null
    private var reviewedTicket: String? = null
    private var previewJob: Job? = null
    private var player: MediaPlayer? = null
    private var previewRevision = 0L

    private fun localPlaybackIdle() = live.session.value.phase in setOf(SessionPhase.IDLE, SessionPhase.STOPPED)

    fun stopPreview() {
        previewRevision++
        previewJob?.cancel()
        previewJob = null
        player?.release()
        player = null
        if (ui.value.previewId != null) ui.value = ui.value.copy(previewId = null, notice = "试听已停止")
    }

    fun startPreview(id: Int) {
        val current = ui.value
        if (!localPlaybackIdle()) { ui.value = current.copy(notice = "本机已有播报任务，请先结束任务再试听。"); return }
        if (current.audioMode != "configured" || current.voices.none { it.id == id && it.status == "ready" }) return
        val owner = epoch ?: return
        stopPreview()
        val revision = previewRevision
        ui.value = ui.value.copy(previewId = id, notice = "正在准备所选音色的试听…", actionError = null)
        previewJob = viewModelScope.launch {
            try {
                val snapshot = store.snapshot()
                if (snapshot.identityEpoch != owner || snapshot.token.isNullOrBlank()) return@launch
                val bytes = previewGateway.sample(id, snapshot.root, owner)
                if (revision != previewRevision || store.snapshot().identityEpoch != owner || !localPlaybackIdle()) return@launch
                val local = MediaPlayer()
                player = local
                local.setDataSource(PreviewBuffer(bytes))
                local.setOnPreparedListener {
                    viewModelScope.launch {
                        if (player !== local) return@launch
                        if (store.snapshot().identityEpoch != owner || !localPlaybackIdle() || player !== local) {
                            if (player === local) stopPreview()
                        } else {
                            runCatching { local.start() }.onSuccess {
                                ui.value = ui.value.copy(notice = "仅在本机试听，不进入播报队列。")
                            }.onFailure { if (player === local) { stopPreview(); ui.value = ui.value.copy(actionError = "无法播放试听音频。", notice = null) } }
                        }
                    }
                }
                local.setOnCompletionListener { if (player === local) { stopPreview(); ui.value = ui.value.copy(notice = "试听结束") } }
                local.setOnErrorListener { _, _, _ ->
                    if (player === local) { stopPreview(); ui.value = ui.value.copy(actionError = "无法播放试听音频。", notice = null) }
                    true
                }
                local.prepareAsync()
            } catch (c: CancellationException) {
                throw c
            } catch (e: Exception) {
                if (revision == previewRevision) {
                    player?.release(); player = null
                    ui.value = ui.value.copy(actionError = e.toUserMessage("无法合成所选音色，未改播其他音色。"), notice = null)
                }
            } finally {
                if (revision == previewRevision && player == null) ui.value = ui.value.copy(previewId = null)
            }
        }
    }

    override fun onCleared() { stopPreview(); super.onCleared() }

    init {
        viewModelScope.launch {
            live.session.collect { if (!localPlaybackIdle() && ui.value.previewId != null) stopPreview() }
        }
        viewModelScope.launch {
            store.gate.distinctUntilChanged().collect { (nextEpoch, signedIn) ->
                val bound = nextEpoch.takeIf { signedIn }
                stopPreview()
                epoch = bound
                reviewedTicket = null
                resetForm()
                ui.value = VoiceUiState(loading = false)
                if (bound != null) {
                    refresh()
                    viewModelScope.launch {
                        val mode = try { api.config().audio_mode } catch (c: CancellationException) { throw c } catch (_: Exception) { "unknown" }
                        if (epoch == bound) ui.value = ui.value.copy(audioMode = mode)
                    }
                }
            }
        }
    }

    private fun resetForm() {
        formRevision++
        pickerRevision = null
        selectedUri = null
    }

    private suspend fun identity(expected: Long): AuthSnapshot? {
        if (epoch != expected) return null
        return try {
            store.snapshot().takeIf { epoch == expected && it.identityEpoch == expected && !it.token.isNullOrBlank() }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    private fun showUnconfirmedIdentity(expected: Long) {
        if (epoch != expected) return
        resetForm()
        reviewedTicket = null
        ui.value = VoiceUiState(loading = false, listError = "暂时无法确认当前账号，请刷新或重新登录")
    }

    fun refresh() {
        val expected = epoch ?: return
        val initial = ui.value
        if (initial.loading || initial.working) return
        reviewedTicket = null
        ui.value = initial.copy(loading = true, listError = null, reviewLoaded = false)
        viewModelScope.launch {
            try {
                val auth = identity(expected) ?: return@launch showUnconfirmedIdentity(expected)
                val owner = voiceCloneOwner(auth)
                val ticket = owner?.let { withContext(Dispatchers.IO) { journal.pending(it) } }
                val voices = api.listVoices(IdentityTag(expected))
                if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
                reviewedTicket = ticket
                val unresolved = ticket != null
                ui.value = ui.value.copy(
                    voices = voices,
                    loading = false,
                    canOpenClone = owner != null,
                    needsReview = unresolved,
                    reviewLoaded = unresolved,
                )
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
                ui.value = ui.value.copy(
                    loading = false,
                    listError = e.toUserMessage("音色列表加载失败，请重试"),
                )
            }
        }
    }

    fun openClone() {
        val current = ui.value
        if (!current.canOpenClone || current.working || current.loading || current.needsReview || current.form != null) return
        resetForm()
        ui.value = current.copy(form = VoiceCloneForm(), actionError = null, notice = null)
    }

    fun dismissClone() {
        if (ui.value.submitting) return
        resetForm()
        ui.value = ui.value.copy(form = null, readingSampleInfo = false)
    }

    fun setName(value: String) {
        val current = ui.value
        val form = current.form ?: return
        if (!current.working) ui.value = current.copy(form = form.copy(name = value.take(256), error = null))
    }

    fun setAuthorization(authorized: Boolean) {
        val current = ui.value
        val form = current.form ?: return
        if (!current.working) ui.value = current.copy(form = form.copy(authorized = authorized))
    }

    fun beginPicker(): Boolean {
        val current = ui.value
        if (epoch == null || current.form == null || current.working || current.needsReview) return false
        pickerRevision = formRevision
        return true
    }

    fun picked(uri: Uri?) {
        val revision = pickerRevision ?: return
        pickerRevision = null
        val expected = epoch ?: return
        val current = ui.value
        val form = current.form ?: return
        if (uri == null || revision != formRevision || current.working) return
        selectedUri = null
        ui.value = current.copy(
            readingSampleInfo = true,
            form = form.copy(sample = null, authorized = false, error = null),
        )
        viewModelScope.launch {
            val info = try {
                if (uri.scheme != "content") throw VoiceInputException("请从系统文件选择器选择音频")
                withContext(Dispatchers.IO) {
                    val resolver = context.contentResolver
                    val nameColumn = OpenableColumns.DISPLAY_NAME
                    val sizeColumn = OpenableColumns.SIZE
                    resolver.query(uri, arrayOf(nameColumn, sizeColumn), null, null, null)?.use { cursor ->
                        if (!cursor.moveToFirst()) throw VoiceInputException("找不到音频，请重新选择")
                        val name = cursor.getColumnIndex(nameColumn).takeIf { it >= 0 }?.let(cursor::getString)
                        val size = cursor.getColumnIndex(sizeColumn).takeIf { it >= 0 && !cursor.isNull(it) }?.let(cursor::getLong)
                        describeVoiceSample(name, size)
                    } ?: throw VoiceInputException("无法读取音频信息，请重新选择")
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (epoch == expected && revision == formRevision) {
                    ui.value = ui.value.copy(readingSampleInfo = false, form = ui.value.form?.copy(
                        error = (e as? VoiceInputException)?.message ?: "无法读取音频信息，请重新选择",
                    ))
                }
                return@launch
            }
            if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
            if (revision != formRevision) return@launch
            selectedUri = uri
            ui.value = ui.value.copy(readingSampleInfo = false, form = ui.value.form?.copy(sample = info))
        }
    }

    fun submitClone(onVoicesChanged: (Long) -> Unit) {
        val expected = epoch ?: return
        val initial = ui.value
        val form = initial.form ?: return
        val name = voiceCloneName(form.name) ?: return
        val info = form.sample ?: return
        val uri = selectedUri ?: return
        // 独立于按钮：只有明确同意、当前表单和当前账号才可上传。
        if (!initial.canSubmit || !form.authorized) return
        ui.value = initial.copy(submitting = true, actionError = null, form = form.copy(error = null))
        viewModelScope.launch {
            val auth = identity(expected) ?: return@launch showUnconfirmedIdentity(expected)
            val owner = voiceCloneOwner(auth)
            if (owner == null) {
                ui.value = ui.value.copy(submitting = false, form = ui.value.form?.copy(error = "请重新登录后创建克隆音色"))
                return@launch
            }
            val audio = try {
                withContext(Dispatchers.IO) {
                    val job = currentCoroutineContext()
                    val bytes = context.contentResolver.openInputStream(uri)?.use { stream ->
                        readVoiceSample(stream) { job.ensureActive() }
                    } ?: throw VoiceInputException("无法打开音频，请重新选择")
                    makeVoiceCloneUpload(info, bytes)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
                ui.value = ui.value.copy(submitting = false, form = ui.value.form?.copy(
                    error = (e as? VoiceInputException)?.message ?: "无法读取音频，请换一个文件",
                ))
                return@launch
            }
            val result = submitVoiceCloneOnce(journal, owner, isCurrent = {
                identity(expected)?.let { it.root == auth.root && it.token == auth.token && it.phone == auth.phone } == true
            }) {
                api.createVoiceClone(name, audio, IdentityTag(expected))
            }
            if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
            when (result) {
                VoiceCloneResult.Stale -> showUnconfirmedIdentity(expected)
                VoiceCloneResult.Unresolved -> {
                    resetForm()
                    ui.value = ui.value.copy(
                        submitting = false, form = null, needsReview = true, reviewLoaded = false,
                        actionError = "无法确认创建结果。请先刷新列表核对，不要重复提交；如果一直查不到，请联系管理员。",
                    )
                }
                VoiceCloneResult.RecordFailed -> ui.value = ui.value.copy(
                    submitting = false, form = ui.value.form?.copy(error = "本机无法保存提交记录，未上传音频，请稍后重试"),
                )
                is VoiceCloneResult.Rejected -> {
                    if (result.needsReview) resetForm()
                    ui.value = ui.value.copy(
                        submitting = false,
                        needsReview = result.needsReview,
                        reviewLoaded = false,
                        form = if (result.needsReview) null else ui.value.form?.copy(error = result.message),
                        actionError = result.message.takeIf { result.needsReview },
                    )
                }
                is VoiceCloneResult.Created -> {
                    resetForm()
                    ui.value = ui.value.copy(
                        submitting = false, form = null, voices = upsertVoice(result.voice),
                        needsReview = result.needsReview,
                        notice = "克隆已创建，处理完成后可在任务中选择。",
                    )
                    onVoicesChanged(expected)
                    refresh()
                }
            }
        }
    }

    fun confirmReviewed() {
        val expected = epoch ?: return
        val current = ui.value
        if (!current.needsReview || !current.reviewLoaded || current.working || current.loading) return
        // 只能解锁成功查询列表时的那次提交，不能误清另一个页面的更新提交。
        val confirmedTicket = reviewedTicket ?: return
        ui.value = current.copy(clearingReview = true)
        viewModelScope.launch {
            val auth = identity(expected) ?: return@launch showUnconfirmedIdentity(expected)
            val owner = voiceCloneOwner(auth) ?: return@launch showUnconfirmedIdentity(expected)
            val ok = try {
                withContext(Dispatchers.IO) {
                    journal.clear(owner, confirmedTicket)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                false
            }
            if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
            reviewedTicket = null
            ui.value = ui.value.copy(
                clearingReview = false, needsReview = !ok, reviewLoaded = false,
                actionError = if (ok) null else "待核对记录已变化或未能清除，请重新刷新列表",
            )
        }
    }

    fun refreshVoice(id: Int, onVoicesChanged: (Long) -> Unit) {
        val expected = epoch ?: return
        val current = ui.value
        if (current.loading || current.working || current.voices.none { it.id == id && it.is_cloned }) return
        ui.value = current.copy(refreshingVoiceId = id, actionError = null)
        viewModelScope.launch {
            try {
                if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
                val voice = api.refreshVoiceClone(id, IdentityTag(expected))
                if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
                if (!voice.is_cloned || voice.id != id) {
                    ui.value = ui.value.copy(refreshingVoiceId = null, actionError = "未确认音色状态，请稍后刷新")
                    return@launch
                }
                ui.value = ui.value.copy(voices = upsertVoice(voice), refreshingVoiceId = null)
                if (voice.status == "ready") onVoicesChanged(expected)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (identity(expected) == null) return@launch showUnconfirmedIdentity(expected)
                ui.value = ui.value.copy(refreshingVoiceId = null, actionError = e.toUserMessage("查询音色状态失败，请稍后重试"))
            }
        }
    }

    private fun upsertVoice(voice: VoiceOut): List<VoiceOut> {
        val voices = ui.value.voices
        return if (voices.any { it.id == voice.id }) voices.map { if (it.id == voice.id) voice else it } else voices + voice
    }
}
