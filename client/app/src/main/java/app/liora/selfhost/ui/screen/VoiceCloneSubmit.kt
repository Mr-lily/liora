package app.liora.selfhost.ui.screen

import app.liora.selfhost.data.VoiceCloneClaim
import app.liora.selfhost.data.VoiceCloneJournal
import app.liora.selfhost.network.VoiceOut
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import retrofit2.HttpException

internal sealed interface VoiceCloneResult {
    data object Stale : VoiceCloneResult
    data object Unresolved : VoiceCloneResult
    data object RecordFailed : VoiceCloneResult
    data class Created(val voice: VoiceOut, val needsReview: Boolean) : VoiceCloneResult
    data class Rejected(val message: String, val needsReview: Boolean) : VoiceCloneResult
}

private fun cloneNotCreated(error: Exception): String? = when ((error as? HttpException)?.code()) {
    400 -> "音色名称或文件无效，请修改后重试"
    401 -> "登录已失效，请重新登录"
    403 -> "没有创建音色的权限，请联系管理员"
    404, 405 -> "当前服务端未提供音色克隆，请联系管理员"
    413 -> "音频不能超过 8 MB，请更换文件"
    415 -> "音频格式不受支持，请更换文件"
    422 -> "音频或名称不符合要求。请检查名称，或换一段不超过 60 秒、采样率至少 16 kHz 的清晰录音"
    429 -> "请求太频繁，请稍后重试"
    else -> null
}

/** 先同步记本地回执再请求。取消、断网、5xx 和不能确认的回包都不能自动放行重提。 */
internal suspend fun submitVoiceCloneOnce(
    journal: VoiceCloneJournal,
    owner: String,
    isCurrent: suspend () -> Boolean,
    send: suspend () -> VoiceOut,
): VoiceCloneResult {
    val attempt = UUID.randomUUID().toString()
    var marked = false
    var sent = false
    var clear = false
    var cleared = false
    var created: VoiceOut? = null
    var rejected: String? = null
    try {
        if (!isCurrent()) return VoiceCloneResult.Stale
        val claim = withContext(NonCancellable + Dispatchers.IO) {
            val value = try { journal.claim(owner, attempt) } catch (_: Exception) { VoiceCloneClaim.FAILED }
            marked = value == VoiceCloneClaim.SAVED
            value
        }
        when (claim) {
            VoiceCloneClaim.EXISTS -> return VoiceCloneResult.Unresolved
            VoiceCloneClaim.FAILED -> return VoiceCloneResult.RecordFailed
            VoiceCloneClaim.SAVED -> Unit
        }
        if (!isCurrent()) return VoiceCloneResult.Stale
        currentCoroutineContext().ensureActive()
        sent = true
        try {
            val voice = send()
            if (voice.id <= 0 || !voice.is_cloned) throw IOException("Incomplete clone receipt")
            created = voice
            clear = true
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            rejected = cloneNotCreated(e)
            clear = rejected != null
        }
    } finally {
        if (marked && (!sent || clear)) {
            cleared = withContext(NonCancellable + Dispatchers.IO) {
                try { journal.clear(owner, attempt) } catch (_: Exception) { false }
            }
        }
    }
    val newVoice = created
    return when {
        newVoice != null -> VoiceCloneResult.Created(newVoice, !cleared)
        rejected != null -> VoiceCloneResult.Rejected(rejected, !cleared)
        else -> VoiceCloneResult.Unresolved
    }
}
