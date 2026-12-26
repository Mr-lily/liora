package app.liora.selfhost.player

import app.liora.selfhost.live.LiveSessionStore
import app.liora.selfhost.live.QueueItem
import app.liora.selfhost.live.SessionKey
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.StateFlow
import javax.inject.Inject
import javax.inject.Singleton

/** 可重放目标状态：播放服务晚于会话启动也能看到暂停目标，不再依赖一次性 SharedFlow。 */
data class PlaybackTarget(
    val key: SessionKey? = null,
    val enabled: Boolean = false,
    val paused: Boolean = true,
    val stopGeneration: Long = 0,
    val pauseGeneration: Long = 0,
)

/** 播放观测状态：只描述当前本机真实在播的句子。 */
data class PlaybackState(
    val key: SessionKey? = null,
    val playing: Boolean = false,
    val paused: Boolean = false,
    val startedAtMs: Long = 0,
    val currentCmdId: String = "",
    val currentText: String = "",
    val currentRole: String = "",
)

data class PlaybackStamp(
    val key: SessionKey?,
    val stopGeneration: Long,
) {
    fun matches(target: PlaybackTarget): Boolean =
        target.key == key && target.stopGeneration == stopGeneration
}

@Singleton
class PlaybackControl @Inject constructor() {
    private val lock = Any()
    private val _target = MutableStateFlow(PlaybackTarget())
    val target: StateFlow<PlaybackTarget> = _target
    private val _state = MutableStateFlow(PlaybackState())
    val state: StateFlow<PlaybackState> = _state

    fun begin(key: SessionKey) {
        synchronized(lock) {
            val generation = _target.value.stopGeneration + 1
            _target.value = PlaybackTarget(key = key, enabled = true, paused = true, stopGeneration = generation)
            _state.value = PlaybackState(key = key, paused = true)
        }
    }

    fun setPaused(key: SessionKey, paused: Boolean) {
        synchronized(lock) {
            val target = _target.value
            if (target.key != key || !target.enabled) return
            if (target.paused == paused) return
            _target.value = target.copy(paused = paused, pauseGeneration = target.pauseGeneration + if (paused) 1 else 0)
            val state = _state.value
            if (state.key == key) _state.value = state.copy(paused = paused)
        }
    }

    /** 推进停止代次、保持当前暂停目标；用于 SKIP 与 STOP_AUDIO。 */
    fun stopCurrent(key: SessionKey) {
        synchronized(lock) {
            val target = _target.value
            if (target.key != key) return
            _target.value = target.copy(stopGeneration = target.stopGeneration + 1)
            _state.value = PlaybackState(key = key, paused = target.paused)
        }
    }

    fun end(key: SessionKey) {
        synchronized(lock) {
            val target = _target.value
            if (target.key != key) return
            _target.value = target.copy(enabled = false, paused = true, stopGeneration = target.stopGeneration + 1)
            _state.value = PlaybackState(key = key, paused = true)
        }
    }

    /** A not-yet-started item kept through a pause must resolve the *current* settings on resume. */
    suspend fun <T> resolveForPlayback(stamp: PlaybackStamp, fresh: () -> Boolean, resolve: suspend () -> T?): T? {
        while (true) {
            val start = target.first { !stamp.matches(it) || !it.enabled || !it.paused }
            if (!stamp.matches(start) || !start.enabled || !fresh()) return null
            val value = resolve()
            val end = target.value
            if (!stamp.matches(end) || !end.enabled) return null
            if (end.paused || start.pauseGeneration != end.pauseGeneration) continue
            return value
        }
    }

    fun canStart(stamp: PlaybackStamp): Boolean {
        val target = _target.value
        return stamp.matches(target) && target.enabled && !target.paused
    }

    fun reportPlaying(key: SessionKey, generation: Long, item: QueueItem, startedAtMs: Long) {
        synchronized(lock) {
            val target = _target.value
            if (target.key != key || target.stopGeneration != generation || !target.enabled) return
            _state.value = PlaybackState(
                key = key,
                playing = true,
                paused = target.paused,
                startedAtMs = startedAtMs,
                currentCmdId = item.cmdId,
                currentText = item.text,
                currentRole = item.role,
            )
        }
    }

    fun reportIdle(key: SessionKey, generation: Long) {
        synchronized(lock) {
            val target = _target.value
            if (target.key != key || target.stopGeneration != generation) return
            _state.value = PlaybackState(key = key, paused = target.paused)
        }
    }

    /** 测试与旧调用兼容的查询。 */
    fun snapshot(): PlaybackState = _state.value

    companion object {
        const val STALE_MS = 45_000L
        fun freshWindowMs(): Long = LiveSessionStore.FRESH_WINDOW_MS
    }
}