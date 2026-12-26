package app.liora.selfhost.audio

import java.time.LocalTime
import java.time.format.DateTimeFormatter

data class AudioUnderruns(val count: Int, val latest: LocalTime, val earlier: List<LocalTime> = emptyList()) {
    fun next(at: LocalTime) = AudioUnderruns(count + 1, at, (earlier + latest).takeLast(4))

    val timeline: String
        get() = (earlier + latest).joinToString("、") { it.format(clock) }

    val summary: String
        get() = "本机音频缓冲耗尽 $count 次 · 最近 ${latest.format(clock)}"

    private companion object {
        val clock = DateTimeFormatter.ofPattern("HH:mm:ss")
    }
}

/** 系统设置与本机播放是两类观测。设备可用不代表实际路由，更不能据此推断推流结果。 */
data class OutputStatus(
    val mediaStep: Int?,
    val mediaMax: Int?,
    val muted: Boolean?,
    val settings: AudioOutputSettings,
    val available: Set<AudioRoute>?,
    val underruns: AudioUnderruns? = null,
) {
    val warning: String?
        get() = when {
            muted == true || mediaStep == 0 -> "媒体已静音，请检查本机音频和直播回放"
            mediaStep == null || available == null -> "无法读取系统音频状态"
            settings.route !in available -> "首选设备不可用，请检查系统输出"
            else -> null
        }

    val summary: String
        get() {
            val level = if (mediaStep != null && mediaMax != null) "$mediaStep/$mediaMax" else "未知"
            val percent = kotlin.math.round(settings.volume * 100).toInt()
            val line = "媒体 $level · 播报 $percent% · 首选${settings.route.label}"
            return underruns?.let { "$line\n${it.summary}" } ?: line
        }
}
