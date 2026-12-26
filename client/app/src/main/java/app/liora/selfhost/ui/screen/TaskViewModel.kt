package app.liora.selfhost.ui.screen

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.data.UserPrefs
import app.liora.selfhost.floating.OverlayOpenDecision
import app.liora.selfhost.live.ReadyKey
import app.liora.selfhost.live.ReadyStage
import app.liora.selfhost.live.LiveAttachFailure
import app.liora.selfhost.live.PlaybackCheckpoint
import app.liora.selfhost.live.PlaybackInterruption
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.live.LiveSession
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.live.SessionPhase
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.network.LiveTaskCreate
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.LiveTaskUpdate
import app.liora.selfhost.network.ManualSpeakRequest
import app.liora.selfhost.network.RoomLinkCreate
import app.liora.selfhost.network.RoomPreviewRequest
import app.liora.selfhost.network.ScheduleConfig
import app.liora.selfhost.network.VoiceOut
import app.liora.selfhost.network.toUserMessage
import java.io.IOException
import java.net.SocketTimeoutException
import java.util.UUID
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class TaskUiState(
    val loading: Boolean = true,
    val refreshing: Boolean = false,
    val tasks: List<LiveTaskOut> = emptyList(),
    val rooms: List<LiveRoomOut> = emptyList(),
    val voices: List<VoiceOut> = emptyList(),
    val error: String? = null,
    val operationError: String? = null,
    val message: String? = null,
    val actionTaskId: Int? = null,
    val draft: CreateDraft = CreateDraft(),
    val manualText: String = "",
    val manualBusy: Boolean = false,
    /** 首页上次选中的任务；为空时由 HomePolicy 回退到最近使用/第一个任务。 */
    val selectedTaskId: Int? = null,
    val recentTaskIds: List<Int> = emptyList(),
    val drafts: List<LocalTaskDraft> = emptyList(),
    /** 正在编辑的本地草稿 ID；成功后据此删除草稿。 */
    val editingDraftId: String? = null,
    val interruptedPlaybackTaskId: Int? = null,
) {
    val selectedTask: LiveTaskOut?
        get() = tasks.firstOrNull { it.id == selectedTaskId } ?: tasks.firstOrNull()
}

@HiltViewModel
class TaskViewModel @Inject constructor(
    private val api: AiliveApi,
    private val live: LiveManager,
    output: app.liora.selfhost.audio.AudioOutputManager,
    private val interruption: PlaybackInterruption,
    private val prefs: UserPrefs,
    private val tokenStore: TokenStore,
) : ViewModel() {
    private class StaleIdentityException : Exception()

    private suspend fun currentIdentityEpoch(): Long = tokenStore.snapshot().identityEpoch

    private suspend fun requireSameIdentity(epoch: Long) {
        if (tokenStore.snapshot().identityEpoch != epoch) throw StaleIdentityException()
    }

    private val initialDrafts = prefs.drafts()
    private val initialPendingDraft = initialDrafts.firstOrNull { it.needsReview }
    private val _state = MutableStateFlow(
        TaskUiState(
            selectedTaskId = prefs.selectedTaskId(),
            recentTaskIds = prefs.recentTaskIds(),
            drafts = initialDrafts,
            draft = initialPendingDraft?.toForm(SubmitStage.NeedsReview(restored = true)) ?: CreateDraft(),
            editingDraftId = initialPendingDraft?.id,
        )
    )
    val state: StateFlow<TaskUiState> = _state
    val session: StateFlow<LiveSession> = live.session
    internal val preparedBroadcast = live.prepared.state
    val queueSize = live.queueSize
    val outputStatus = output.status

    init { refresh() }

    private fun selectedTask(): LiveTaskOut? = _state.value.selectedTask

    private fun sessionActive(session: LiveSession = live.session.value): Boolean =
        HomePolicy.isSessionActive(session.phase.name) && session.taskId > 0

    private fun taskName(taskId: Int): String =
        _state.value.tasks.firstOrNull { it.id == taskId }?.name?.let { "「$it」" } ?: "其他任务"

    private fun persistSelection(selected: Int?, recent: List<Int>) {
        prefs.setSelectedTaskId(selected)
        prefs.setRecentTaskIds(recent)
    }

    private fun touchRecent(taskId: Int): List<Int> {
        val next = HomePolicy.updateRecent(_state.value.recentTaskIds, taskId)
        prefs.setRecentTaskIds(next)
        return next
    }

    private var checkedPreviousPlayback = false
    private var previousCheckpoint: PlaybackCheckpoint? = null

    /** Optional cold-start hint after the first successful server task list; never attach or stop here. */
    private fun checkPreviousPlayback(epoch: Long) {
        if (checkedPreviousPlayback) return
        checkedPreviousPlayback = true
        if (sessionActive()) return
        val remote = _state.value.tasks.filter { it.status == "running" || it.status == "paused" }.map { it.id }.toSet()
        if (remote.isEmpty()) return
        viewModelScope.launch {
            val identity = try { tokenStore.snapshot() } catch (_: IOException) { return@launch }
            if (identity.identityEpoch != epoch) return@launch
            val mark = interruption.previous(identity, remote) ?: return@launch
            val stillCurrent = try { currentIdentityEpoch() == epoch } catch (_: IOException) { false }
            if (!stillCurrent || sessionActive()) return@launch
            if (_state.value.tasks.none { it.id == mark.taskId && (it.status == "running" || it.status == "paused") }) return@launch
            previousCheckpoint = mark
            _state.value = _state.value.copy(interruptedPlaybackTaskId = mark.taskId)
        }
    }

    fun dismissInterruptedPlayback() {
        previousCheckpoint?.let(interruption::claim)
        previousCheckpoint = null
        _state.value = _state.value.copy(interruptedPlaybackTaskId = null)
    }

    private var pendingForceRefresh = false
    private var refreshSeq = 0L
    private var unknownResolveAfterSeq = Long.MAX_VALUE

    fun refresh() = startRefresh(force = false)

    fun refreshAfterVoiceChange(epoch: Long) {
        viewModelScope.launch {
            try {
                requireSameIdentity(epoch)
                refreshNow()
            } catch (_: StaleIdentityException) {
                // 旧音色页完成后不触发另一身份的任务刷新。
            } catch (_: IOException) {
                // 账号状态暂不可读，任务页可手动刷新。
            }
        }
    }

    /** 动作收尾的强制刷新：若已有刷新在途，排队在当前刷新结束后再拉一次，避免刚操作的状态被丢弃。 */
    private fun refreshNow() = startRefresh(force = true)

    private fun startRefresh(force: Boolean) {
        if (_state.value.refreshing) {
            if (force) pendingForceRefresh = true
            return
        }
        refreshSeq += 1
        val seq = refreshSeq
        _state.value = _state.value.copy(loading = _state.value.tasks.isEmpty(), refreshing = true, error = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            // 三路并行：音色或直播间失败不能再把已加载的任务整页清空。
            val (roomsResult, voicesResult, tasksResult) = coroutineScope {
                val rooms = async { runCatching { api.listRooms(IdentityTag(epoch)) } }
                val voices = async { runCatching { api.listVoices(IdentityTag(epoch)) } }
                val tasks = async { runCatching { api.listTasks(IdentityTag(epoch)) } }
                Triple(rooms.await(), voices.await(), tasks.await())
            }
            if (currentIdentityEpoch() != epoch) return@launch
            val taskFailure = tasksResult.exceptionOrNull()
            val partialFailure = roomsResult.exceptionOrNull() ?: voicesResult.exceptionOrNull()
            val current = _state.value
            val mergedTasks = tasksResult.getOrElse { current.tasks }
            var draft = current.draft
            var operationError = current.operationError
            var editingDraftId = current.editingDraftId
            var drafts = current.drafts
            if (tasksResult.isSuccess && draft.stage is SubmitStage.Unknown && seq > unknownResolveAfterSeq) {
                draft = draft.resolveUnknown(mergedTasks)
                unknownResolveAfterSeq = Long.MAX_VALUE
                val stage = draft.stage as? SubmitStage.NeedsReview
                if (stage != null) {
                    operationError = when {
                        stage.matchingTaskIds.size == 1 -> {
                            val likely = mergedTasks.firstOrNull { it.id == stage.matchingTaskIds.first() }
                            "发现与本次提交字段一致的新任务「${likely?.name?.ifBlank { "新任务" } ?: "新任务"}」，但无法确认是否本次创建；本地草稿已保留，请到任务列表核对后处理"
                        }
                        stage.newTaskIds.isNotEmpty() ->
                            "任务列表出现 ${stage.newTaskIds.size} 个新增任务，但无法确认就是本次创建；本地草稿已保留，请到任务列表核对后处理"
                        else ->
                            "暂未核对到新增任务，创建结果仍未确认（可能列表延迟）；本地草稿已保留，请稍后刷新任务列表核对"
                    }
                }
            }
            var selected = current.selectedTaskId
            var recent = current.recentTaskIds
            if (tasksResult.isSuccess) {
                selected = HomePolicy.resolveSelection(mergedTasks, current.selectedTaskId, current.recentTaskIds)
                live.prepared.state.value?.key?.let { key ->
                    if (key.identityEpoch == epoch && mergedTasks.none { it.id == key.taskId })
                        live.prepared.invalidate()
                }
                recent = current.recentTaskIds.filter { id -> mergedTasks.any { it.id == id } }
                if (selected != current.selectedTaskId || recent != current.recentTaskIds) {
                    persistSelection(selected, recent)
                }
            }
            _state.value = current.copy(
                loading = false,
                refreshing = false,
                rooms = roomsResult.getOrElse { current.rooms },
                voices = voicesResult.getOrElse { current.voices },
                tasks = mergedTasks,
                draft = draft,
                operationError = operationError,
                error = when {
                    taskFailure != null -> taskFailure.toUserMessage("任务加载失败，请重试")
                    partialFailure != null -> "任务已保留，直播间或音色暂未刷新，请重试"
                    else -> null
                },
                selectedTaskId = selected,
                recentTaskIds = recent,
                drafts = drafts,
                editingDraftId = editingDraftId,
            )
            if (tasksResult.isSuccess) checkPreviousPlayback(epoch)
            if (pendingForceRefresh) {
                pendingForceRefresh = false
                refreshNow()
            }
        }
    }

    /** 选择上次/准备任务：只改选中态，不启动任务；活动播报中的任务仍优先在首页显示。 */
    fun selectTask(id: Int) {
        val current = _state.value
        if (current.actionTaskId != null) return
        if (current.tasks.none { it.id == id }) return
        if (live.prepared.state.value?.stage == ReadyStage.STARTING) return
        if (id != current.selectedTaskId) live.prepared.invalidate()
        val nextRecent = HomePolicy.updateRecent(current.recentTaskIds, id)
        _state.value = current.copy(
            selectedTaskId = id,
            recentTaskIds = nextRecent,
            operationError = null,
            message = null,
        )
        persistSelection(id, nextRecent)
    }

    /** App 开播只创建一次性的本机准备凭证并开窗，既不联网，也不启动播放器。 */
    fun prepareSelected() {
        val current = _state.value
        if (current.actionTaskId != null || live.prepared.state.value != null) return
        val task = selectedTask() ?: return
        if (sessionActive() || task.status == "running" || task.status == "paused") {
            _state.value = current.copy(operationError = "任务已在运行，请接入或结束当前播报")
            return
        }
        val revision = live.prepared.revision()
        _state.value = current.copy(actionTaskId = task.id, operationError = null)
        viewModelScope.launch {
            try {
                val auth = tokenStore.snapshot()
                if (auth.token.isNullOrBlank()) {
                    _state.value = _state.value.copy(operationError = "登录已失效，请重新登录")
                    return@launch
                }
                if (selectedTask()?.id != task.id) return@launch
                live.prepared.prepare(task, auth.identityEpoch, revision) { live.openPreparedOverlay(it) } ?: return@launch
                val recent = touchRecent(task.id)
                _state.value = _state.value.copy(selectedTaskId = task.id, recentTaskIds = recent)
                persistSelection(task.id, recent)
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                _state.value = _state.value.copy(operationError = "本机准备未完成，请重试；任务未启动。")
            } finally {
                if (_state.value.actionTaskId == task.id) _state.value = _state.value.copy(actionTaskId = null)
            }
        }
    }

    internal fun openPreparedOverlay(key: ReadyKey) = live.openPreparedOverlay(key)
    internal fun preparedPermissionLost() {
        preparedBroadcast.value?.takeIf { it.visible || it.opening }?.key?.let { key ->
            live.prepared.update(key) { it.copy(visible = false, opening = false, message = "悬浮窗权限已关闭。可以重新授权或在本页手动开始。") }
        }
    }
    internal fun cancelPrepared(key: ReadyKey) = live.prepared.cancel(key)
    internal fun startFromPage(key: ReadyKey) {
        if (selectedTask()?.id == key.taskId) live.prepared.startFromPage(key)
    }

    /** 附着到已在运行的任务：不重复 startTask，不重复建房；单飞防连点。 */
    fun attach(task: LiveTaskOut) {
        val current = _state.value
        if (current.actionTaskId != null) return
        _state.value = current.copy(actionTaskId = task.id, operationError = null, message = "正在接入「${task.name}」")
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = runCatching {
                live.attach(task, expectedEpoch = epoch).getOrThrow()
            }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onSuccess {
                val nextRecent = HomePolicy.updateRecent(_state.value.recentTaskIds, task.id)
                _state.value = _state.value.copy(
                    selectedTaskId = task.id,
                    recentTaskIds = nextRecent,
                    message = "已接入「${task.name}」",
                )
                persistSelection(task.id, nextRecent)
            }.onFailure {
                val reason = (it as? LiveAttachFailure)?.reason ?: it.toUserMessage("接入播报失败，请重试")
                _state.value = _state.value.copy(operationError = reason)
            }
            _state.value = _state.value.copy(actionTaskId = null)
            refreshNow()
        }
    }

    fun stop(task: LiveTaskOut) = runTaskAction(task.id, "结束播报失败，请重试") { epoch ->
        requireSameIdentity(epoch)
        val result = live.stopTask(task.id, expectedEpoch = epoch).getOrThrow()
        requireSameIdentity(epoch)
        _state.value = _state.value.copy(message = "已结束播报「${task.name}」")
        result
    }

    fun manualTrigger() {
        val text = _state.value.manualText.trim()
        val session = live.session.value
        val taskId = session.taskId
        if (text.isBlank() || taskId <= 0 || _state.value.manualBusy) return
        if (session.waitingForLive) {
            _state.value = _state.value.copy(operationError = "正在等待直播间开播，暂不能插话")
            return
        }
        _state.value = _state.value.copy(manualBusy = true, operationError = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = runCatching {
                check(api.manualSpeak(taskId, ManualSpeakRequest(text), IdentityTag(epoch)).delivered)
            }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onSuccess {
                _state.value = _state.value.copy(
                    manualText = "",
                    manualBusy = false,
                    message = "插话已下发",
                )
            }.onFailure {
                _state.value = _state.value.copy(
                    manualBusy = false,
                    operationError = it.toUserMessage("插话发送失败，请重试"),
                )
            }
        }
    }

    fun onManualText(value: String) {
        _state.value = _state.value.copy(manualText = value, operationError = null)
    }

    /** 打开新建表单：上一轮已结束/已部分成功时重置表单；结果未知/待人工核对或存在待核对草稿时拒绝新建。 */
    fun openCreateForm(): Boolean {
        val current = _state.value
        val stage = current.draft.stage
        if (stage is SubmitStage.Unknown || stage is SubmitStage.NeedsReview ||
            stage is SubmitStage.Saving || stage is SubmitStage.Creating ||
            current.drafts.any { it.needsReview }
        ) {
            _state.value = current.copy(
                operationError = when {
                    stage is SubmitStage.Unknown || stage is SubmitStage.NeedsReview || current.drafts.any { it.needsReview } ->
                        "还有待核对的本地草稿，请先到任务管理核对并确认处理"
                    else -> "当前任务操作进行中，请稍后再试"
                },
            )
            return false
        }
        _state.value = current.copy(
            draft = current.draft.freshAfterLeaving(),
            editingDraftId = null,
            operationError = null,
            message = null,
        )
        return true
    }

    /** 离开编辑器：仅清理已知部分成功阶段；待人工核对阶段保留，回任务管理仍显示核对提示。 */
    fun leaveEditor() {
        val current = _state.value
        val stage = current.draft.stage
        val draft = when (stage) {
            is SubmitStage.PartialCreated -> current.draft.freshAfterLeaving()
            else -> current.draft
        }
        // 创建结果未知/待人工核对时保留草稿与绑定，供用户核对后手动处理，绝不自动删除。
        val editingDraftId = when (stage) {
            is SubmitStage.Unknown, is SubmitStage.NeedsReview -> current.editingDraftId
            else -> null
        }
        _state.value = current.copy(draft = draft, editingDraftId = editingDraftId, operationError = null)
    }

    fun clearOperationError() {
        if (_state.value.operationError != null) {
            _state.value = _state.value.copy(operationError = null)
        }
    }

    private fun editDraft(block: (CreateDraft) -> CreateDraft) {
        val current = _state.value
        if (!current.draft.inputsEnabled) return
        val next = block(current.draft)
        if (next !== current.draft) {
            _state.value = current.copy(draft = next, operationError = null)
        }
    }

    fun onRoomModeChange(mode: RoomMode) = editDraft { it.switchMode(mode) }
    fun onRoomInputChange(value: String) = editDraft { it.editRoomInput(value) }
    /** Owned by the editor effect, not by a save or creation event. */
    suspend fun previewRoom(revision: Long, input: RoomInput, draftId: String?) {
        val value = when (input) {
            is RoomInput.Link -> input.shareUrl
            is RoomInput.Number -> input.id
            else -> return
        }
        fun current(): Boolean {
            val state = _state.value
            return state.editingDraftId == draftId && state.draft.let {
                it.mode == RoomMode.NEW && it.inputsEnabled && it.roomInputRevision == revision && it.parsedRoomInput == input
            }
        }
        val epoch = try { currentIdentityEpoch() } catch (e: CancellationException) { throw e } catch (_: Exception) { return }
        delay(550)
        if (!current()) return
        editDraft { it.copy(roomPreviewHint = "正在识别直播间…") }
        val result = try {
            api.previewRoom(RoomPreviewRequest(value), IdentityTag(epoch))
        } catch (e: CancellationException) { throw e } catch (_: Exception) { null }
        currentCoroutineContext().ensureActive()
        val sameIdentity = try { currentIdentityEpoch() == epoch } catch (e: CancellationException) { throw e } catch (_: Exception) { false }
        if (sameIdentity && current()) editDraft { it.applyRoomPreview(revision, result) }
    }

    fun onRoomTitleChange(value: String) = editDraft { it.editRoomTitle(value) }
    fun onRoomAnchorChange(value: String) = editDraft { it.editRoomAnchor(value) }
    fun onTaskNameChange(value: String) = editDraft { it.editName(value) }
    fun onAnchorVoiceChange(id: Int?) = editDraft { it.editAnchor(id) }

    /** 助播可空：界面只能从 ready 列表选择，不允许置空覆盖。 */
    fun onAssistantVoiceChange(id: Int?) = editDraft { it.editAssistant(id) }
    fun onDanmakuSourceChange(value: String) = editDraft { it.editDanmakuSource(value) }

    fun applyVoiceDefaults(voices: List<VoiceOut>) {
        val ready = voices.filter { it.status == "ready" }.map { it.id }
        editDraft { it.fillDefaultVoices(ready) }
    }

    /** 保存新建任务但不自动启动；保存后不改变首页选中项。 */
    fun createTaskOnly(onDone: () -> Unit) {
        val current = _state.value
        val draft = current.draft
        if (draft.busy) return
        if (draft.mode != RoomMode.EXISTING || draft.selectedRoomId == null) {
            _state.value = current.copy(
                operationError = if (draft.mode == RoomMode.NEW) "新直播间保存成功后才会自动选中，请先点击「保存直播间」" else "请先选择直播间",
            )
            return
        }
        if (draft.anchorVoiceId == null) {
            _state.value = current.copy(operationError = "请先选择主播音色")
            return
        }
        val creating = draft.requestCreate() ?: return
        val roomId = draft.selectedRoomId ?: return
        val anchorId = draft.anchorVoiceId ?: return
        val taskName = draft.name.trim().ifBlank { "手机直播" }
        val source = draft.danmakuSource.ifBlank { HomePolicy.DANMAKU_MANUAL }
        val expectation = TaskCreateExpectation(
            roomId = roomId,
            name = taskName,
            anchorVoiceId = anchorId,
            assistantVoiceId = draft.assistantVoiceId,
            danmakuSource = source,
        )
        val baseTaskIds = current.tasks.map { it.id }.toSet()
        // 发请求前先把「提交在途」同步落盘：进程若在收到回包前被结束，重启后恢复为待核对草稿，
        // 不会当作普通草稿再次提交；只有明确回包才清除标记或移除草稿。
        val (prepared, persisted) = persistCurrentDraftResult(
            current.copy(draft = creating),
            needsReview = true,
            immediate = true,
        )
        if (!persisted) {
            _state.value = current.copy(
                operationError = "本地草稿保存失败，请检查存储空间后重试；任务尚未创建",
            )
            return
        }
        val editingDraftId = prepared.editingDraftId
        unknownResolveAfterSeq = Long.MAX_VALUE
        _state.value = prepared.copy(operationError = null, message = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = try {
                Result.success(
                    api.createTask(
                        LiveTaskCreate(
                            room_id = roomId,
                            name = taskName,
                            anchor_voice_id = anchorId,
                            assistant_voice_id = draft.assistantVoiceId,
                            schedule_config = ScheduleConfig(danmaku_source = source),


                            industry = "通用",
                        ),
                        IdentityTag(epoch),
                    )
                )
            } catch (c: CancellationException) {
                // 协程取消/进程退出前没有明确回包：保留已同步落盘的在途标记，重启恢复为待核对。
                throw c
            } catch (t: Throwable) {
                Result.failure(t)
            }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onSuccess { task ->
                val latest = _state.value
                val remaining = if (editingDraftId != null) {
                    latest.drafts.filterNot { it.id == editingDraftId }.also { prefs.setDrafts(it) }
                } else {
                    latest.drafts
                }
                _state.value = latest.copy(
                    draft = latest.draft.onCreateSuccess().freshAfterLeaving(),
                    drafts = remaining,
                    editingDraftId = null,
                    message = "任务「${task.name}」已保存",
                    operationError = null,
                )
                refreshNow()
                onDone()
            }.onFailure { err ->
                when {
                    isDefiniteCreateFailure(err) -> {
                        // 服务端明确 4xx 拒绝：确认未创建，才清除在途/待核对标记恢复普通草稿。
                        val latest = _state.value
                        val cleared = editingDraftId?.let { id ->
                            val next = latest.drafts.map {
                                if (it.id == id) it.copy(needsReview = false, updatedAt = System.currentTimeMillis()) else it
                            }.sortedByDescending { it.updatedAt }
                            prefs.setDrafts(next, immediate = true)
                            next
                        } ?: latest.drafts
                        _state.value = latest.copy(
                            drafts = cleared,
                            draft = latest.draft.onCreateFailure(),
                            operationError = err.toUserMessage("任务保存失败，请重试"),
                        )
                    }
                    err is SocketTimeoutException || err is IOException -> {
                        handleUnknownCreate(baseTaskIds, expectation, "网络异常，创建结果未知")
                    }
                    else -> {
                        // 5xx/其他异常无法确认服务端是否已创建：保留待核对，禁止直接重提。
                        handleUnknownCreate(baseTaskIds, expectation, "服务异常，创建结果未确认")
                    }
                }
            }
        }
    }

    fun selectRoom(id: Int?) = editDraft { it.selectRoom(id) }

    fun addRoom() {
        val current = _state.value
        val draft = current.draft
        if (draft.busy) return
        if (draft.mode != RoomMode.NEW) {
            _state.value = current.copy(operationError = "请切换到「新建直播间」后再保存")
            return
        }
        val parsed = draft.parsedRoomInput
        if (parsed !is RoomInput.Number && parsed !is RoomInput.Link) {
            _state.value = current.copy(
                operationError = when (parsed) {
                    RoomInput.Empty -> "请填写直播间编号，或粘贴完整的抖音直播链接"
                    else -> "请粘贴含一条抖音直播链接的分享文字、直播间链接，或直接填直播间编号"
                },
            )
            return
        }
        val saving = draft.requestSave() ?: return
        _state.value = current.copy(draft = saving, operationError = null, message = null)
        val title = saving.roomTitle.trim()
        val anchorName = saving.roomAnchor.trim()
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = runCatching {
                val confirmedId = saving.roomPreviewId
                when {
                    confirmedId != null -> api.createRoomManual(confirmedId, title, anchorName, IdentityTag(epoch))
                    parsed is RoomInput.Number -> api.createRoomManual(parsed.id, title, anchorName, IdentityTag(epoch))
                    parsed is RoomInput.Link -> api.createRoom(RoomLinkCreate(parsed.shareUrl, title, anchorName), IdentityTag(epoch))
                    else -> error("unreachable")
                }
            }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onSuccess { room ->
                _state.value = _state.value.copy(
                    draft = _state.value.draft.onSaveSuccess(room.id),
                    message = "直播间已保存并选中",
                    operationError = null,
                )
                refreshNow()
            }.onFailure {
                _state.value = _state.value.copy(
                    draft = _state.value.draft.onSaveFailure(),
                    operationError = it.toUserMessage("直播间保存失败，请检查链接或编号"),
                )
            }
        }
    }

    /** 没有明确回包时保留/写回待核对标记，且只允许提交之后发起的刷新来核对，避免旧刷新或列表延迟误判。 */
    private fun handleUnknownCreate(
        baseTaskIds: Set<Int>,
        expectation: TaskCreateExpectation,
        prefix: String,
    ) {
        unknownResolveAfterSeq = refreshSeq
        val saved = persistCurrentDraft(_state.value, needsReview = true, immediate = true)
        _state.value = saved.copy(
            draft = saved.draft.onCreateUnknown(baseTaskIds, expectation),
            operationError = "$prefix：已保留本地草稿，正在核对任务列表；草稿不会自动删除，核对确认前不能重新提交",
        )
        refreshNow()
    }

    private fun LocalTaskDraft.toForm(stage: SubmitStage): CreateDraft {
        val mode = if (this.mode == RoomMode.NEW.name) RoomMode.NEW else RoomMode.EXISTING
        return CreateDraft(
            mode = mode,
            selectedRoomId = if (mode == RoomMode.EXISTING) selectedRoomId else null,
            roomInput = if (mode == RoomMode.NEW) roomInput else "",
            roomTitle = if (mode == RoomMode.NEW) roomTitle else "",
            roomAnchor = if (mode == RoomMode.NEW) roomAnchor else "",
            name = name,
            anchorVoiceId = anchorVoiceId,
            assistantVoiceId = assistantVoiceId,
            danmakuSource = danmakuSource.ifBlank { HomePolicy.DANMAKU_MANUAL },
            stage = stage,
        )
    }

    /** 把当前表单写入本地草稿并绑定 editingDraftId；待核对标记随草稿一起持久化。 */
    private fun persistCurrentDraft(
        current: TaskUiState,
        needsReview: Boolean = false,
        immediate: Boolean = false,
    ): TaskUiState = persistCurrentDraftResult(current, needsReview, immediate).first

    /** 返回落盘结果；发创建请求前必须检查 `persisted`，commit 失败时不得继续提交。 */
    private fun persistCurrentDraftResult(
        current: TaskUiState,
        needsReview: Boolean = false,
        immediate: Boolean = false,
    ): Pair<TaskUiState, Boolean> {
        val draft = current.draft
        val id = current.editingDraftId ?: UUID.randomUUID().toString()
        val local = LocalTaskDraft(
            id = id,
            name = draft.name.trim(),
            mode = draft.mode.name,
            roomInput = if (draft.mode == RoomMode.NEW) draft.roomInput.trim() else "",
            roomTitle = if (draft.mode == RoomMode.NEW) draft.roomTitle.trim() else "",
            roomAnchor = if (draft.mode == RoomMode.NEW) draft.roomAnchor.trim() else "",
            selectedRoomId = if (draft.mode == RoomMode.EXISTING) draft.selectedRoomId else null,
            anchorVoiceId = draft.anchorVoiceId,
            assistantVoiceId = draft.assistantVoiceId,
            danmakuSource = draft.danmakuSource,
            updatedAt = System.currentTimeMillis(),
            needsReview = needsReview,
        )
        val next = (current.drafts.filterNot { it.id == id } + local).sortedByDescending { it.updatedAt }
        val persisted = prefs.setDrafts(next, immediate = immediate)
        return current.copy(drafts = next, editingDraftId = id) to persisted
    }

    /** 保存当前新建表单到本地草稿；待核对草稿允许改字段但仍保持 needsReview，不能被当作普通草稿重提。 */
    fun saveDraftFromForm() {
        val current = _state.value
        if (!current.draft.inputsEnabled) return
        val pending = current.draft.stage is SubmitStage.NeedsReview
        val saved = persistCurrentDraft(current, needsReview = pending)
        _state.value = saved.copy(
            message = if (pending) "已更新待核对草稿，核对确认前仍不能重新提交" else "已保存到本地草稿",
            operationError = null,
        )
    }

    /** 把本地草稿回填到新建表单；待核对草稿恢复为 NeedsReview，须人工确认后才能转为可提交。 */
    fun openDraft(draftId: String): Boolean {
        val current = _state.value
        val stage = current.draft.stage
        if (stage is SubmitStage.Unknown || stage is SubmitStage.Saving || stage is SubmitStage.Creating) {
            _state.value = current.copy(
                operationError = if (stage is SubmitStage.Unknown) {
                    "上一项创建结果尚未确认，请先刷新核对任务列表"
                } else {
                    "当前任务操作进行中，请稍后再试"
                },
            )
            return false
        }
        val local = current.drafts.firstOrNull { it.id == draftId } ?: return false
        if (local.needsReview) {
            val review = local.toForm(SubmitStage.NeedsReview(restored = true))
            _state.value = current.copy(draft = review, editingDraftId = draftId, operationError = null, message = null)
            return true
        }
        if (current.drafts.any { it.needsReview } || stage is SubmitStage.NeedsReview) {
            _state.value = current.copy(operationError = "还有待核对的本地草稿，请先核对并确认处理")
            return false
        }
        val form = local.toForm(SubmitStage.Idle)
        _state.value = current.copy(draft = form, editingDraftId = draftId, operationError = null, message = null)
        return true
    }

    /** 用户已人工核对任务列表并确认没有重复任务后，才把待核对草稿转为普通可提交草稿。 */
    fun confirmReviewAndRetry(draftId: String): Boolean {
        val current = _state.value
        val stage = current.draft.stage
        if (stage is SubmitStage.Unknown || stage is SubmitStage.Saving || stage is SubmitStage.Creating) return false
        val local = current.drafts.firstOrNull { it.id == draftId && it.needsReview } ?: return false
        val updated = local.copy(needsReview = false, updatedAt = System.currentTimeMillis())
        val nextDrafts = current.drafts.map { if (it.id == draftId) updated else it }.sortedByDescending { it.updatedAt }
        prefs.setDrafts(nextDrafts)
        val form = updated.toForm(SubmitStage.Idle)
        _state.value = current.copy(
            draft = form,
            drafts = nextDrafts,
            editingDraftId = draftId,
            operationError = null,
            message = null,
        )
        return true
    }

    fun deleteDraft(draftId: String) {
        val current = _state.value
        val removed = current.drafts.firstOrNull { it.id == draftId }
        val next = current.drafts.filterNot { it.id == draftId }
        prefs.setDrafts(next)
        val deletingActivePending = current.editingDraftId == draftId &&
            (removed?.needsReview == true || current.draft.stage is SubmitStage.NeedsReview)
        _state.value = current.copy(
            drafts = next,
            draft = if (deletingActivePending) current.draft.freshAfterLeaving() else current.draft,
            editingDraftId = if (current.editingDraftId == draftId) null else current.editingDraftId,
            operationError = if (deletingActivePending) null else current.operationError,
            message = "草稿已删除",
        )
    }

    fun updateTask(
        task: LiveTaskOut,
        name: String,
        anchor: Int?,
        assistant: Int?,
        danmakuSource: String,
        onDone: () -> Unit,
    ) {
        if (name.isBlank()) {
            _state.value = _state.value.copy(operationError = "任务名称不能为空")
            return
        }
        if (_state.value.actionTaskId != null) {
            _state.value = _state.value.copy(operationError = "另一项任务操作正在处理，请完成后重试")
            return
        }
        _state.value = _state.value.copy(actionTaskId = task.id, operationError = null, message = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = runCatching {
                api.updateTask(
                    task.id,
                    LiveTaskUpdate(
                        name = name.trim(),
                        anchor_voice_id = anchor,
                        assistant_voice_id = assistant,
                        schedule_config = task.schedule_config.copy(danmaku_source = danmakuSource),
                    ),
                    IdentityTag(epoch),
                )
            }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onSuccess { updated ->
                val activeOrPaused = updated.status == "running" || updated.status == "paused"
                val sourceChanged = updated.schedule_config.danmaku_source != task.schedule_config.danmaku_source
                if (activeOrPaused && sourceChanged) {
                    // 暂停中 runtime 仍在，切人工/真实来源也要立即收敛采集；继续播报时不会恢复旧采集。
                    live.updateConfiguredSource(updated)
                }
                _state.value = _state.value.copy(
                    tasks = _state.value.tasks.map { if (it.id == updated.id) updated else it },
                    message = if (activeOrPaused && sourceChanged) {
                        "任务配置已保存；已按新弹幕来源重新核对采集"
                    } else {
                        "任务配置已保存"
                    },
                )
                onDone()
            }.onFailure {
                _state.value = _state.value.copy(operationError = it.toUserMessage("任务配置保存失败，请重试"))
            }
            _state.value = _state.value.copy(actionTaskId = null)
            refreshNow()
        }
    }

    /** 复制任务：保留房间/音色/全部播报配置与行业/风险通道开关，名称加「副本」，不改变当前选中。 */
    fun duplicateTask(task: LiveTaskOut, onDone: () -> Unit) {
        if (_state.value.actionTaskId != null) {
            _state.value = _state.value.copy(operationError = "另一项任务操作正在处理，请完成后重试")
            return
        }
        _state.value = _state.value.copy(actionTaskId = task.id, operationError = null, message = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = runCatching {
                api.createTask(HomePolicy.duplicateTaskCreate(task), IdentityTag(epoch))
            }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onSuccess { copied ->
                _state.value = _state.value.copy(message = "已复制为「${copied.name}」")
                onDone()
            }.onFailure {
                _state.value = _state.value.copy(operationError = it.toUserMessage("复制任务失败，请重试"))
            }
            _state.value = _state.value.copy(actionTaskId = null)
            refreshNow()
        }
    }

    /** 删除任务：先向服务端核对最新状态，运行中/本机活动播报中的任务一律拒绝。 */
    fun deleteTask(task: LiveTaskOut, onDone: () -> Unit) {
        if (_state.value.actionTaskId != null) {
            _state.value = _state.value.copy(operationError = "另一项任务操作正在处理，请完成后重试")
            return
        }
        _state.value = _state.value.copy(actionTaskId = task.id, operationError = null, message = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val latest = runCatching { api.listTasks(IdentityTag(epoch)) }
            if (currentIdentityEpoch() != epoch) return@launch
            val latestFailure = latest.exceptionOrNull()
            if (latestFailure != null) {
                _state.value = _state.value.copy(
                    actionTaskId = null,
                    operationError = latestFailure.toUserMessage("无法核对任务状态，删除已取消"),
                )
                return@launch
            }
            val latestTask = latest.getOrNull()?.firstOrNull { it.id == task.id }
            if (latestTask == null) {
                purgeLocalTask(task.id)
                _state.value = _state.value.copy(
                    actionTaskId = null,
                    tasks = _state.value.tasks.filterNot { it.id == task.id },
                    message = "任务已不在服务器，已从本机列表移除",
                )
                refreshNow()
                return@launch
            }
            val session = live.session.value
            if (!HomePolicy.canDeleteTask(latestTask, session.taskId, sessionActive(session))) {
                _state.value = _state.value.copy(
                    actionTaskId = null,
                    operationError = "正在运行的任务不能删除，请先结束播报",
                )
                refreshNow()
                return@launch
            }
            if (currentIdentityEpoch() != epoch) return@launch
            val deleted = live.deleteTask(task.id, expectedEpoch = epoch)
            if (currentIdentityEpoch() != epoch) return@launch
            deleted
                .onSuccess {
                    purgeLocalTask(task.id)
                    _state.value = _state.value.copy(
                        tasks = _state.value.tasks.filterNot { it.id == task.id },
                        message = "任务「${task.name}」已删除",
                    )
                    onDone()
                }
                .onFailure { _state.value = _state.value.copy(operationError = it.toUserMessage("任务删除失败，请重试")) }
            _state.value = _state.value.copy(actionTaskId = null)
            refreshNow()
        }
    }

    private fun purgeLocalTask(id: Int) {
        val current = _state.value
        val nextRecent = current.recentTaskIds.filterNot { it == id }
        val nextSelected = if (current.selectedTaskId == id) null else current.selectedTaskId
        if (live.prepared.state.value?.key?.taskId == id) live.prepared.invalidate()
        _state.value = current.copy(selectedTaskId = nextSelected, recentTaskIds = nextRecent)
        persistSelection(nextSelected, nextRecent)
    }

    fun consumeMessage() { _state.value = _state.value.copy(message = null) }

    internal fun openOverlay(key: SessionKey): OverlayOpenDecision = live.openOverlay(key)

    internal fun reportOverlayPermissionUnavailable(key: SessionKey) {
        live.updateOverlay(key, false, "无法打开系统授权页，请在系统设置中允许 Liora 显示悬浮窗。")
    }

    fun pause() = live.pause()
    fun resume() = live.resume()
    fun skip() = live.skip()

    private fun runTaskAction(taskId: Int, failureFallback: String, action: suspend (Long) -> LiveTaskOut) {
        if (_state.value.actionTaskId != null) return
        _state.value = _state.value.copy(actionTaskId = taskId, operationError = null, message = null)
        viewModelScope.launch {
            val epoch = currentIdentityEpoch()
            val result = runCatching { action(epoch) }
            if (currentIdentityEpoch() != epoch) return@launch
            result.onFailure { err ->
                val reason = (err as? LiveAttachFailure)?.reason ?: err.toUserMessage(failureFallback)
                _state.value = _state.value.copy(operationError = reason)
            }
            _state.value = _state.value.copy(actionTaskId = null)
            refreshNow()
        }
    }
}