package app.liora.selfhost.player

import android.util.Log
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.ClientErrorIn
import app.liora.selfhost.network.IdentityTag
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import javax.inject.Inject
import javax.inject.Singleton

/**
 * 播报完成回报与客户端异常上报；回报绑定发起时的身份修订号，
 * 身份已切换则放弃发送。/played 只代表「本机播完」，不代表观众听到。
 */
@Singleton
class PlaybackReporter @Inject constructor(
    private val api: AiliveApi,
    private val store: TokenStore,
) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    fun firstFrame(taskId: Int, cmdId: String, latencyMs: Long, identityEpoch: Long = 0L) {
        if (taskId <= 0 || cmdId.isBlank()) return
        scope.launch {
            val snap = store.snapshot()
            if (identityEpoch != 0L && snap.identityEpoch != identityEpoch) return@launch
            val tag = identityEpoch.takeIf { it != 0L }?.let { IdentityTag(it) }
            runCatching { api.reportFirstFrame(taskId, cmdId, latencyMs.coerceAtLeast(0), tag) }
                .onFailure { Log.w(TAG, "首帧播放回报失败 task=$taskId cmd=$cmdId") }
        }
    }

    fun played(taskId: Int, cmdId: String, latencyMs: Long, identityEpoch: Long = 0L) {
        if (taskId <= 0 || cmdId.isBlank()) return
        scope.launch {
            val snap = store.snapshot()
            if (identityEpoch != 0L && snap.identityEpoch != identityEpoch) return@launch
            val tag = identityEpoch.takeIf { it != 0L }?.let { IdentityTag(it) }
            runCatching { api.reportPlayed(taskId, cmdId, latencyMs.coerceAtLeast(0), tag) }
                .onFailure { Log.w(TAG, "播报完成回报失败 task=$taskId cmd=$cmdId") }
        }
    }

    fun error(
        taskId: Int?,
        kind: String,
        message: String,
        detail: String = "",
        cmdId: String = "",
        identityEpoch: Long = 0L,
        terminal: Boolean = false,
    ) {
        scope.launch {
            val snap = store.snapshot()
            if (snap.token.isNullOrBlank()) return@launch
            if (identityEpoch != 0L && snap.identityEpoch != identityEpoch) return@launch
            val tag = identityEpoch.takeIf { it != 0L }?.let { IdentityTag(it) }
            val body = ClientErrorIn(kind, message, detail.take(300), "android", cmdId, terminalPlaybackFailure = terminal)
            runCatching {
                if (taskId != null && taskId > 0) {
                    api.reportTaskError(taskId, body, tag)
                } else {
                    api.reportError(body, tag)
                }
            }.onFailure { Log.w(TAG, "客户端异常上报失败 kind=$kind") }
        }
    }

    private companion object {
        const val TAG = "PlaybackReporter"
    }
}