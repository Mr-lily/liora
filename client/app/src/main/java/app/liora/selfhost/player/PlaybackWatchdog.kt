package app.liora.selfhost.player

/**
 * 播放看门狗的纯逻辑（放这里是为了能在 JVM 单测里直接验）。
 *
 * 两条规则：
 * 1. **单句超时按字数算**，对齐伴听页的 `max(20000, 字数×500+12000)`。
 *    固定上限要么把长句截断（观众听到半句话），要么放得太宽让卡死的那一句把整场拖哑。
 * 2. **停滞检测**：位置不再前进、播放器却仍认为自己在播，就是卡住了（例如音频焦点被抢后
 *    播放器表面还在播、实际不出声）。这种情况靠超时兜底太慢，要单独判。
 */
object PlaybackWatchdog {

    /** 最短 20 秒：再短的话术也不该被误判。 */
    const val MIN_TIMEOUT_MS = 20_000L

    /** 最长 10 分钟：超长句也不该让看门狗永远不响。 */
    const val MAX_TIMEOUT_MS = 600_000L

    /** 位置连续这么久没动就判卡死。 */
    const val DEFAULT_STALL_MS = 10_000L

    private const val MS_PER_CHAR = 500L
    private const val BASE_MS = 12_000L

    fun timeoutMsFor(text: String): Long =
        (text.length * MS_PER_CHAR + BASE_MS).coerceIn(MIN_TIMEOUT_MS, MAX_TIMEOUT_MS)

    /**
     * 位置在 [elapsedMs] 毫秒内没有前进（`current <= previous`）即判卡死。
     *
     * 调用方负责只在本句「应该正在播」时调用（暂停中、已播完不判）。
     */
    fun isStalled(
        previousPositionMs: Long,
        currentPositionMs: Long,
        elapsedMs: Long,
        stallMs: Long = DEFAULT_STALL_MS,
    ): Boolean = elapsedMs >= stallMs && currentPositionMs <= previousPositionMs
}
