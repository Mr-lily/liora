package app.liora.selfhost.live

/** 采集启停收敛规则（纯 Kotlin，可在 JVM 单测覆盖连接中换源与强制重试边界）。 */
object CollectorReconcilePolicy {
    /** 只接收显式配置的授权来源。旧响应/待播状态不能隐式启用。 */
    fun resolveSource(configured: String?, effective: String?, waitingForLive: Boolean = false): String =
        effective?.trim()?.takeIf { it.isNotEmpty() }?.lowercase()
            ?: configured?.trim()?.takeIf { it.isNotEmpty() }?.lowercase()
            ?: ""

    fun isCollectorSource(source: String): Boolean =
        source == "authorized_push"

    /** 只有已连接（LIVE/PAUSED）后才能标记「本会话已确保采集」，连接中换真实来源不能提前占坑。 */
    fun shouldMarkEnsuredSource(phase: SessionPhase, source: String): Boolean =
        isCollectorSource(source) && (phase == SessionPhase.LIVE || phase == SessionPhase.PAUSED)

    /** 用户明确点重试时即使本机仍记着 startRequested=true 也强制发一次启动，纠正陈旧状态。 */
    fun shouldStartCollector(wantsCollector: Boolean, startRequested: Boolean, forceStart: Boolean): Boolean =
        wantsCollector && (!startRequested || forceStart)

    /** 来源切回人工时必须停止：不仅看 startRequested，还要看上次停止失败后遗留的 stopUnconfirmed。 */
    fun shouldStopCollector(wantsCollector: Boolean, startRequested: Boolean, stopUnconfirmed: Boolean): Boolean =
        !wantsCollector && (startRequested || stopUnconfirmed)
}