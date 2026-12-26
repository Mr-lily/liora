package app.liora.selfhost.player

import app.liora.selfhost.audio.AudioUnderruns
import java.time.LocalTime

/** 只累计当前会话的音频输出事件。暂停、跳句、重建播放器都不清空本场计数。 */
internal class UnderrunTracker {
    private var target = PlaybackTarget()
    var stats: AudioUnderruns? = null
        private set

    fun update(next: PlaybackTarget) {
        if (!next.enabled || next.key != target.key) stats = null
        target = next
    }

    fun record(live: PlaybackTarget, currentId: String, eventId: String, now: LocalTime): Boolean {
        if (live != target || live.key == null || !live.enabled || live.paused) return false
        if (currentId.isEmpty() || eventId != currentId) return false
        stats = stats?.next(now) ?: AudioUnderruns(1, now)
        return true
    }
}
