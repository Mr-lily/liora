package app.liora.selfhost.live

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull

/** SKIP 反馈结果：HTTP skip 只做反馈与刷新，本地停播唯一路径是 WS SKIP / STOP_AUDIO。 */
sealed interface SkipOutcome {
    data class Delivered(val message: String? = null) : SkipOutcome
    data object TaskNotStarted : SkipOutcome
    data class AutoStopped(val safeText: String) : SkipOutcome
    data class NotConfirmed(val message: String = "跳过指令未确认送达") : SkipOutcome
    data class Error(val message: String) : SkipOutcome

    val text: String
        get() = when (this) {
            is Delivered -> message ?: "已发送跳过指令"
            TaskNotStarted -> "任务未启动"
            is AutoStopped -> safeText
            is NotConfirmed -> message
            is Error -> message
        }

    /** 浏览器/页面是否应显示为失败色。 */
    val isFailure: Boolean
        get() = this is TaskNotStarted || this is NotConfirmed || this is Error
}

object SkipPolicy {
    private val json = Json { ignoreUnknownKeys = true }

    /**
     * 解析 HTTP skip 响应：
     * - 409 → 任务未启动
     * - 2xx delivered=true → 已送达
     * - 2xx delivered=false 且带自动停止原因 → 自动停止原因（后续通过 stats 再核对）
     * - 2xx delivered=false 无原因 → 跳过指令未确认送达
     */
    fun parse(httpCode: Int, body: String?, fallbackError: String = "跳过失败，请稍后重试"): SkipOutcome {
        if (httpCode == 409) return SkipOutcome.TaskNotStarted
        if (httpCode !in 200..299) return SkipOutcome.Error(fallbackError)
        val obj: JsonObject? = runCatching { json.parseToJsonElement(body.orEmpty()) as? JsonObject }.getOrNull()
        val delivered = obj?.string("delivered")?.lowercase()?.toBooleanStrictOrNull()
            ?: (obj?.get("delivered") as? JsonPrimitive)?.booleanOrNull
            ?: false
        if (delivered) return SkipOutcome.Delivered(obj?.string("message"))
        val reason = obj?.string("auto_stopped_reason")
        if (!reason.isNullOrBlank()) return SkipOutcome.AutoStopped(autoStopSafeText(reason))
        return SkipOutcome.NotConfirmed()
    }

    private fun JsonObject.string(key: String): String? =
        (get(key) as? JsonPrimitive)?.contentOrNull?.takeIf { it.isNotBlank() }
}