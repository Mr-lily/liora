package app.liora.selfhost.ui.screen

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.BroadcastLogOut
import app.liora.selfhost.network.ClientErrorOut
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.PlaybackMetrics
import app.liora.selfhost.network.toUserMessage
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class RecordsUiState(
    val loading: Boolean = true,
    val tasks: List<LiveTaskOut> = emptyList(),
    val selectedTaskId: Int? = null,
    val sinceMinutes: Int = 60,
    val metrics: PlaybackMetrics? = null,
    val logs: List<BroadcastLogOut> = emptyList(),
    val errors: List<ClientErrorOut> = emptyList(),
    val error: String? = null,
)

@HiltViewModel
class RecordsViewModel @Inject constructor(private val api: AiliveApi) : ViewModel() {
    private val _state = MutableStateFlow(RecordsUiState())
    val state: StateFlow<RecordsUiState> = _state

    private var recordsRequest = 0L

    init { refreshTasks() }

    fun refreshTasks() {
        _state.value = _state.value.copy(loading = _state.value.tasks.isEmpty(), error = null)
        viewModelScope.launch {
            runCatching { api.listTasks() }
                .onSuccess { tasks ->
                    val selected = _state.value.selectedTaskId
                        ?.takeIf { id -> tasks.any { it.id == id } }
                        ?: tasks.firstOrNull { it.status == "running" }?.id
                        ?: tasks.firstOrNull()?.id
                    val current = _state.value
                    _state.value = if (selected == current.selectedTaskId) current.copy(tasks = tasks)
                    else RecordsUiState(tasks = tasks, selectedTaskId = selected, sinceMinutes = current.sinceMinutes)
                    refreshRecords()
                }
                .onFailure { _state.value = _state.value.copy(loading = false, error = it.toUserMessage("任务加载失败，请重试")) }
        }
    }

    fun selectTask(id: Int) {
        _state.value = _state.value.copy(selectedTaskId = id, metrics = null, logs = emptyList(), errors = emptyList(), loading = true)
        refreshRecords()
    }

    fun setRange(minutes: Int) {
        _state.value = _state.value.copy(sinceMinutes = minutes, metrics = null, loading = true)
        refreshRecords()
    }

    fun refreshRecords() {
        val request = ++recordsRequest
        val minutes = _state.value.sinceMinutes
        val taskId = _state.value.selectedTaskId
        if (taskId == null) {
            _state.value = _state.value.copy(loading = false)
            return
        }
        _state.value = _state.value.copy(error = null)
        viewModelScope.launch {
            val (metricsResult, logsResult, errorsResult) = coroutineScope {
                val metrics = async { runCatching { api.playbackMetrics(taskId, minutes) } }
                val logs = async { runCatching { api.listBroadcastLogs(taskId) } }
                val errors = async { runCatching { api.listClientErrors(taskId) } }
                Triple(metrics.await(), logs.await(), errors.await())
            }
            if (request != recordsRequest) return@launch
            val failure = metricsResult.exceptionOrNull() ?: logsResult.exceptionOrNull() ?: errorsResult.exceptionOrNull()
            _state.value = _state.value.copy(
                loading = false,
                metrics = metricsResult.getOrElse { _state.value.metrics },
                logs = logsResult.getOrElse { _state.value.logs },
                errors = errorsResult.getOrElse { _state.value.errors },
                error = failure?.toUserMessage("播报记录加载失败，请重试"),
            )
        }
    }
}
