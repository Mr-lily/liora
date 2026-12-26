package app.liora.selfhost.player

/** 仅在上一句已退出、下一句尚未提交给播放器时重建。失败的句子不会再次入队。 */
internal class PlayerRecovery {
    private var lastAttempt: Long? = null
    private var pending = false

    fun reset() {
        pending = false
        lastAttempt = null
    }

    fun failed() { pending = true }
    fun completed() { pending = false }

    fun beginIfNeeded(now: Long): Boolean {
        val last = lastAttempt
        if (!pending || (last != null && now - last < 30_000L)) return false
        lastAttempt = now
        pending = false
        return true
    }
}
