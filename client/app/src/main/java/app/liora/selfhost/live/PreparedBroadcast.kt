package app.liora.selfhost.live

import app.liora.selfhost.network.LiveTaskOut
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** In-memory capability. Neither a remembered task ID nor an Android service intent can arm it. */
internal data class ReadyKey(val token: String, val taskId: Int, val identityEpoch: Long)
internal enum class ReadyStage { READY, STARTING, CHECK }
internal data class ReadyBroadcast(
    val key: ReadyKey,
    val name: String,
    val stage: ReadyStage = ReadyStage.READY,
    val visible: Boolean = false,
    val opening: Boolean = false,
    val message: String? = null,
)

/** Single main-thread owner for the home screen and the overlay. No work runs merely because the state is collected. */
internal class PreparedBroadcast(
    private val scope: CoroutineScope,
    private val currentEpoch: suspend () -> Long?,
    private val hasLocalSession: () -> Boolean,
    private val lookup: suspend (ReadyKey) -> LiveTaskOut?,
    private val start: suspend (LiveTaskOut, Long, Boolean) -> LiveTaskOut,
    private val attach: suspend (LiveTaskOut, ReadyKey) -> Unit,
) {
    private val mutable = MutableStateFlow<ReadyBroadcast?>(null)
    val state = mutable.asStateFlow()
    private var revision = 0L
    fun revision() = revision

    fun prepare(task: LiveTaskOut, epoch: Long, expectedRevision: Long, showWindow: (ReadyKey) -> Unit): ReadyKey? {
        val key = arm(task, epoch, expectedRevision) ?: return null
        showWindow(key)
        return key
    }

    private fun arm(task: LiveTaskOut, epoch: Long, expectedRevision: Long): ReadyKey? {
        if (expectedRevision != revision || hasLocalSession() || task.status in setOf("running", "paused") ||
            state.value?.stage == ReadyStage.STARTING) return null
        revision++
        val key = ReadyKey(UUID.randomUUID().toString(), task.id, epoch)
        mutable.value = ReadyBroadcast(key, task.name)
        return key
    }

    fun invalidate() {
        revision++
        mutable.value = null
    }

    fun cancel(key: ReadyKey) {
        if (state.value?.key == key && state.value?.stage != ReadyStage.STARTING) invalidate()
    }

    fun update(key: ReadyKey, change: (ReadyBroadcast) -> ReadyBroadcast) {
        state.value?.takeIf { it.key == key }?.let { mutable.value = change(it) }
    }

    fun beginOverlay(key: ReadyKey): Boolean {
        val s = state.value ?: return false
        if (s.key != key || s.visible || s.opening) return false
        update(key) { it.copy(opening = true) }
        return true
    }

    fun takeOverlay(key: ReadyKey): Boolean {
        if (state.value?.takeIf { it.key == key }?.opening != true) return false
        update(key) { it.copy(opening = false) }
        return true
    }

    private suspend fun stillOwned(key: ReadyKey): Boolean {
        val epoch = currentEpoch()
        if (state.value?.key != key) return false
        if (epoch != key.identityEpoch) {
            invalidate()
            return false
        }
        return true
    }

    fun startFromOverlay(key: ReadyKey) {
        if (state.value?.visible == true) press(key)
    }

    fun startFromPage(key: ReadyKey) {
        if (state.value?.visible == false) press(key)
    }

    /** Only a user action reaches here. A lost start response goes to status-only reconciliation, never an automatic retry. */
    private fun press(key: ReadyKey) {
        val before = state.value ?: return
        if (before.key != key || before.stage == ReadyStage.STARTING || hasLocalSession()) return
        update(key) { it.copy(stage = ReadyStage.STARTING, message = null) }
        scope.launch {
            var mayHaveStarted = before.stage == ReadyStage.CHECK
            try {
                if (!stillOwned(key)) return@launch
                val task = lookup(key)
                if (!stillOwned(key)) return@launch
                if (task == null || task.id != key.taskId || hasLocalSession()) {
                    invalidate()
                    return@launch
                }
                val running = task.status == "running" || task.status == "paused"
                if (!running && before.stage == ReadyStage.CHECK) {
                    update(key) { it.copy(stage = ReadyStage.READY, message = "已核对：任务未运行。需要播报时再次点开始。") }
                    return@launch
                }
                mayHaveStarted = true
                val confirmed = if (running) task else start(task, key.identityEpoch, false)
                if (!stillOwned(key) || confirmed.id != key.taskId || hasLocalSession()) return@launch
                attach(confirmed, key)
                if (state.value?.key == key) invalidate()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                // Not safe to send start again until a fresh server read has settled the first attempt.
                update(key) { it.copy(stage = if (mayHaveStarted) ReadyStage.CHECK else ReadyStage.READY,
                    message = if (mayHaveStarted) "启动或接入结果未确认，点核对状态；不会重复开播。"
                    else "暂时读不到任务状态，本机未开始播报。请重试。") }
            } finally {
                if (state.value?.key == key && state.value?.stage == ReadyStage.STARTING)
                    update(key) { it.copy(stage = ReadyStage.CHECK, message = "请先核对任务状态。") }
            }
        }
    }
}
