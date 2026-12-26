package app.liora.selfhost.ui.screen

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.live.CollectorActionOutcome
import app.liora.selfhost.live.CollectorCoordinator
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.live.SessionPhase
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.DanmakuBatch
import app.liora.selfhost.network.DanmakuEventOut
import app.liora.selfhost.network.DanmakuItem
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.TaskStats
import app.liora.selfhost.network.toUserMessage
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

data class DanmakuUiState(
    val loading: Boolean = true,
    val tasks: List<LiveTaskOut> = emptyList(),
    val selectedTaskId: Int? = null,
    val stats: TaskStats = TaskStats(),
    val messages: List<DanmakuEventOut> = emptyList(),
    val error: String? = null,
    val notice: String? = null,
    val connecting: Boolean = false,
    val nickname: String = "测试观众",
    val content: String = "",
    val msgType: String = "chat",
    val sending: Boolean = false,
)

@HiltViewModel
class DanmakuViewModel @Inject constructor(
    private val api: AiliveApi,
    private val collector: CollectorCoordinator,
    private val live: LiveManager,
    private val store: TokenStore,
    savedStateHandle: SavedStateHandle,
) : ViewModel() {
    private val initialTaskId: Int? = savedStateHandle.get<String>("taskId")?.toIntOrNull()
    private val _state = MutableStateFlow(DanmakuUiState(selectedTaskId = initialTaskId))
    val state: StateFlow<DanmakuUiState> = _state
    private var selectedRequestSeq = 0L

    init {
        refresh()
        viewModelScope.launch {
            live.session.collect { session ->
                val selected = _state.value.selectedTaskId
                val active = session.phase == SessionPhase.CONNECTING ||
                    session.phase == SessionPhase.LIVE ||
                    session.phase == SessionPhase.PAUSED
                if (active && selected != null && session.taskId == selected && session.key != null) {
                    session.lastStats?.let { stats ->
                        _state.value = _state.value.copy(stats = stats)
                    }
                }
            }
        }
        viewModelScope.launch {
            while (isActive) {
                delay(8000)
                refreshSelected(quiet = true)
            }
        }
    }

    fun refresh() {
        _state.value = _state.value.copy(loading = _state.value.tasks.isEmpty(), error = null)
        viewModelScope.launch {
            runCatching { api.listTasks() }
                .onSuccess { tasks ->
                    val selected = _state.value.selectedTaskId
                        ?.takeIf { id -> tasks.any { it.id == id } }
                        ?: tasks.firstOrNull { it.status == "running" }?.id
                        ?: tasks.firstOrNull()?.id
                    _state.value = _state.value.copy(loading = false, tasks = tasks, selectedTaskId = selected)
                    refreshSelected()
                }
                .onFailure {
                    _state.value = _state.value.copy(loading = false, error = it.toUserMessage("任务加载失败，请重试"))
                }
        }
    }

    fun selectTask(id: Int) {
        if (id == _state.value.selectedTaskId) return
        _state.value = _state.value.copy(selectedTaskId = id, messages = emptyList(), stats = TaskStats(), error = null, notice = null)
        selectedRequestSeq += 1
        refreshSelected()
    }

    fun startCollector() = collectorAction(start = true)
    fun stopCollector() = collectorAction(start = false)

    fun onNickname(value: String) { _state.value = _state.value.copy(nickname = value) }
    fun onContent(value: String) { _state.value = _state.value.copy(content = value, error = null) }
    fun onMsgType(value: String) { _state.value = _state.value.copy(msgType = value) }

    fun sendManual() {
        val current = _state.value
        val taskId = current.selectedTaskId ?: return
        if (current.content.isBlank() || current.sending) return
        _state.value = current.copy(sending = true, error = null, notice = null)
        viewModelScope.launch {
            val epoch = store.snapshot().identityEpoch
            val now = System.currentTimeMillis()
            val tag = IdentityTag(epoch)
            val result = runCatching {
                api.uploadMessages(
                    taskId,
                    DanmakuBatch(
                        listOf(
                            DanmakuItem(
                                msg_id = "android-$now",
                                msg_type = _state.value.msgType,
                                nickname = _state.value.nickname.trim().ifBlank { "测试观众" },
                                content = _state.value.content.trim(),
                                ts = now / 1000.0,
                                meta = mapOf("source" to "android_manual"),
                            ),
                        ),
                    ),
                    tag,
                )
            }
            if (store.snapshot().identityEpoch != epoch) return@launch
            result.onSuccess {
                _state.value = _state.value.copy(content = "", sending = false, notice = "已上报，弹幕记录和自动回复会按任务配置处理")
                refreshSelected(quiet = true)
            }.onFailure {
                _state.value = _state.value.copy(sending = false, error = it.toUserMessage("弹幕上报失败，请重试"))
            }
        }
    }

    fun consumeNotice() { _state.value = _state.value.copy(notice = null) }

    private fun collectorAction(start: Boolean) {
        val taskId = _state.value.selectedTaskId ?: return
        if (_state.value.connecting) return
        _state.value = _state.value.copy(connecting = true, error = null, notice = null)
        viewModelScope.launch {
            val epoch = store.snapshot().identityEpoch
            val outcome = if (start) {
                collector.startCollector(taskId, expectedEpoch = epoch)
            } else {
                collector.stopCollector(taskId, expectedEpoch = epoch)
            }
            if (store.snapshot().identityEpoch != epoch) return@launch
            when (outcome) {
                is CollectorActionOutcome.Success -> _state.value = _state.value.copy(
                    connecting = false, notice = outcome.message, error = null,
                )
                is CollectorActionOutcome.Failed -> _state.value = _state.value.copy(
                    connecting = false, error = outcome.message, notice = null,
                )
            }
            refreshSelected(quiet = true)
        }
    }

    private fun refreshSelected(quiet: Boolean = false) {
        val taskId = _state.value.selectedTaskId ?: return
        val seq = ++selectedRequestSeq
        viewModelScope.launch {
            val epoch = store.snapshot().identityEpoch
            val tag = IdentityTag(epoch)
            val session = live.session.value
            val activePhases = setOf(SessionPhase.CONNECTING, SessionPhase.LIVE, SessionPhase.PAUSED)
            val useShared = session.key?.identityEpoch == epoch && session.taskId == taskId &&
                session.phase in activePhases
            val (statsResult, messagesResult) = coroutineScope {
                // 活动会话已由 LiveManager 每 3 秒采样并推送，弹幕页不重复请求同一任务；
                // 仅查看非活动任务时才做这一步独立只读查询。
                val stats = async {
                    if (useShared) Result.success(session.lastStats) else runCatching { api.taskStats(taskId, tag) }
                }
                val messages = async { runCatching { api.listDanmaku(taskId, tag = tag) } }
                stats.await() to messages.await()
            }
            // 身份、所选任务或请求序号变化后，旧响应不得写回。
            if (seq != selectedRequestSeq || _state.value.selectedTaskId != taskId) return@launch
            if (store.snapshot().identityEpoch != epoch) return@launch
            val failure = statsResult.exceptionOrNull() ?: messagesResult.exceptionOrNull()
            _state.value = _state.value.copy(
                loading = false,
                stats = statsResult.getOrNull() ?: _state.value.stats,
                messages = messagesResult.getOrElse { _state.value.messages },
                error = if (failure != null && !quiet) failure.toUserMessage("弹幕加载失败，请重试") else _state.value.error,
            )
        }
    }
}
