package app.liora.selfhost.ui.screen

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.network.ScriptCreate
import app.liora.selfhost.network.ScriptOut
import app.liora.selfhost.network.toUserMessage
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class ScriptUiState(
    val loading: Boolean = true,
    val scripts: List<ScriptOut> = emptyList(),
    val rooms: List<LiveRoomOut> = emptyList(),
    val error: String? = null,
    val saving: Boolean = false,
    val busyScriptId: Int? = null,
    val message: String? = null,
)

@HiltViewModel
class ScriptViewModel @Inject constructor(private val api: AiliveApi) : ViewModel() {
    private val _state = MutableStateFlow(ScriptUiState())
    val state: StateFlow<ScriptUiState> = _state

    init { refresh() }

    fun refresh() {
        _state.value = _state.value.copy(loading = _state.value.scripts.isEmpty(), error = null)
        viewModelScope.launch {
            val (scriptsResult, roomsResult) = coroutineScope {
                val scripts = async { runCatching { api.listScripts(null) } }
                val rooms = async { runCatching { api.listRooms() } }
                scripts.await() to rooms.await()
            }
            _state.value = _state.value.copy(
                loading = false,
                scripts = scriptsResult.getOrElse { _state.value.scripts },
                rooms = roomsResult.getOrElse { _state.value.rooms },
                error = (scriptsResult.exceptionOrNull() ?: roomsResult.exceptionOrNull())?.toUserMessage("话术加载失败，请重试"),
            )
        }
    }

    fun create(roomId: Int?, role: String, trigger: String, text: String, keywords: String, onDone: () -> Unit) {
        if (text.isBlank()) {
            _state.value = _state.value.copy(error = "请填写话术内容")
            return
        }
        if (trigger == "keyword" && keywords.isBlank()) {
            _state.value = _state.value.copy(error = "关键词触发需要填写至少一个关键词")
            return
        }
        if (_state.value.saving) return
        _state.value = _state.value.copy(saving = true, error = null)
        viewModelScope.launch {
            runCatching {
                api.createScript(
                    ScriptCreate(
                        room_id = roomId,
                        role = role,
                        trigger = trigger,
                        text = text.trim(),
                        keywords = keywords.split(',', '，').map { it.trim() }.filter { it.isNotBlank() },
                    ),
                )
            }.onSuccess {
                _state.value = _state.value.copy(saving = false, message = "话术已保存")
                refresh()
                onDone()
            }.onFailure {
                _state.value = _state.value.copy(saving = false, error = it.toUserMessage("话术保存失败，请重试"))
            }
        }
    }

    fun toggle(script: ScriptOut) {
        if (_state.value.busyScriptId != null) return
        _state.value = _state.value.copy(busyScriptId = script.id, error = null)
        viewModelScope.launch {
            runCatching { api.updateScript(script.id, mapOf("enabled" to (!script.enabled).toString())) }
                .onSuccess { updated ->
                    _state.value = _state.value.copy(
                        scripts = _state.value.scripts.map { if (it.id == updated.id) updated else it },
                        message = if (updated.enabled) "话术已启用" else "话术已停用",
                    )
                }
                .onFailure { _state.value = _state.value.copy(error = it.toUserMessage("状态更新失败，请重试")) }
            _state.value = _state.value.copy(busyScriptId = null)
        }
    }

    fun delete(script: ScriptOut) {
        if (_state.value.busyScriptId != null) return
        _state.value = _state.value.copy(busyScriptId = script.id, error = null)
        viewModelScope.launch {
            runCatching { api.deleteScript(script.id) }
                .onSuccess {
                    _state.value = _state.value.copy(
                        scripts = _state.value.scripts.filterNot { it.id == script.id },
                        message = "话术已删除",
                    )
                }
                .onFailure { _state.value = _state.value.copy(error = it.toUserMessage("删除失败，请重试")) }
            _state.value = _state.value.copy(busyScriptId = null)
        }
    }

    fun consumeMessage() { _state.value = _state.value.copy(message = null) }
}
