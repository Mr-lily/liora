package app.liora.selfhost.live

/** 采集展示快照：参数缺失与 false 语义不同，所有可空值保持可空。 */
data class CollectorSnapshot(
    val configuredSource: String?,
    val configuredRunning: Boolean?,
    val remoteKind: String? = null,
    val remoteRunning: Boolean? = null,
    val alive: Boolean? = null,
    val reconnects: Int? = null,
    val liveEnded: Boolean? = null,
    val lastFrameAgoMs: Long? = null,
    val localMounted: Boolean? = null,
    val localFinished: Boolean = false,
    val localError: String? = null,
    val actionBusy: Boolean = false,
    val nowMs: Long = 0,
    val firstFrameWaitMs: Long = 25_000,
    val noFrameTimeoutMs: Long = 40_000,
)

sealed interface CollectorPresentation {
    data object Manual : CollectorPresentation
    data object NotCollecting : CollectorPresentation
    data class Ended(val message: String) : CollectorPresentation
    data object WaitingFirstFrame : CollectorPresentation
    data object NoFrameTimeout : CollectorPresentation
    data class Running(val reconnects: Int) : CollectorPresentation
    data class Retry(val message: String) : CollectorPresentation
    data object Starting : CollectorPresentation

    val text: String
        get() = when (this) {
            Manual -> "人工弹幕"
            NotCollecting -> "未采集"
            is Ended -> message
            WaitingFirstFrame -> "等待首条事件"
            NoFrameTimeout -> "长时未收到授权事件"
            is Running -> if (reconnects > 0) "采集中（已重连 $reconnects 次）" else "采集中"
            is Retry -> message
            Starting -> "正在启动采集"
        }

    /** 只有明确本地未挂载 / 报错才给重试入口，不能把 alive=false 或暂时无帧当浏览器已退。 */
    val canRetry: Boolean
        get() = this is Retry
}

/**
 * 采集状态优先级：人工 / 未采集 / 已结束 / 启动中 / 等待首条事件 / 无帧超时 / 正常。
 * 真实采集必须显式配置 authorized_push；默认 manual 永远不显示为真实采集中。
 */
object CollectorPresentationPolicy {
    fun present(snapshot: CollectorSnapshot): CollectorPresentation {
        val source = snapshot.configuredSource?.trim().orEmpty()
        if (source != "authorized_push") {
            return CollectorPresentation.Manual
        }
        if (snapshot.localFinished || snapshot.liveEnded == true) {
            return CollectorPresentation.Ended("直播已结束")
        }
        if (!snapshot.localError.isNullOrBlank()) {
            val message = CollectorErrorText.map(snapshot.localError)
            return CollectorPresentation.Retry(message)
        }
        val configured = snapshot.configuredRunning == true || snapshot.localMounted == true
        val remote = snapshot.remoteRunning == true
        if (!configured && !remote) {
            if (snapshot.localMounted == false) return CollectorPresentation.Retry("采集未启动，可点击重试")
            return CollectorPresentation.NotCollecting
        }
        if (snapshot.actionBusy) return CollectorPresentation.Starting
        if (snapshot.lastFrameAgoMs == null) {
            return CollectorPresentation.WaitingFirstFrame
        }
        if (snapshot.lastFrameAgoMs > snapshot.noFrameTimeoutMs) {
            return if (snapshot.localMounted == false) {
                CollectorPresentation.Retry("长时间未收到授权事件，请检查上游并重试")
            } else {
                CollectorPresentation.NoFrameTimeout
            }
        }
        if (snapshot.localMounted == false && snapshot.alive != true) {
            return CollectorPresentation.Retry("授权事件接收未就绪，可点击重试")
        }
        return CollectorPresentation.Running(snapshot.reconnects ?: 0)
    }
}