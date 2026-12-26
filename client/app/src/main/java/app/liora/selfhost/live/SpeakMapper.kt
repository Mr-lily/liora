package app.liora.selfhost.live

import app.liora.selfhost.network.ServerCommand

/**
 * 把服务端 SPEAK 指令翻译成队列条目。
 *
 * 纯粹的数据映射，不碰 Android，便于在 JVM 单测里覆盖；四个容易错的点都在这里：
 * 1. `audio_url` 有值时必须带着走 —— 服务端已预合成，客户端再调一次 TTS 是白等一次网络往返
 * 2. `piece=true` 表示同一段话的后续分句，不能按积压丢弃
 * 3. `voice_id` 由服务端按角色下发，缺省才退回任务配置
 * 4. `trigger` 决定优先级：欢迎/关注/报时/关键词/礼物/点赞会打断主循环
 */
internal object SpeakMapper {

    data class Spec(
        val text: String,
        val role: String,
        val trigger: String,
        val priority: Int,
        val voiceId: Int?,
        val cmdId: String,
        val audioUrl: String?,
        val piece: Boolean,
        val taskId: Int,
        val traceId: String = "",
        val protectedLine: Boolean = false,
        val audioRevision: String = "",
    )

    fun map(cmd: ServerCommand, anchorVoiceId: Int?, assistantVoiceId: Int?): Spec? {
        val p = cmd.payload
        val text = p["text"]?.takeIf { it.isNotBlank() } ?: return null
        val role = p["role"] ?: "anchor"
        val trigger = p["trigger"] ?: "always"
        val voiceId = p["voice_id"]?.toIntOrNull()
            ?: if (role == "assistant") assistantVoiceId else anchorVoiceId
        return Spec(
            text = text,
            role = role,
            trigger = trigger,
            priority = priorityOf(trigger, role),
            voiceId = voiceId,
            cmdId = cmd.cmd_id,
            audioUrl = p["audio_url"]?.takeIf { it.isNotBlank() },
            piece = p["piece"]?.equals("true", ignoreCase = true) == true,
            taskId = cmd.task_id,
            traceId = p["trace_id"].orEmpty(),
            audioRevision = p["tts_revision"].orEmpty(),
            protectedLine = trigger == "manual" || (trigger == "keyword" &&
                (!p["trace_id"].isNullOrBlank() || !p["answer_to"].isNullOrBlank())),
        )
    }

    fun priorityOf(trigger: String, role: String): Int = when (trigger) {
        "welcome", "follow", "report_time", "keyword", "gift", "like" -> AudioQueue.PRIORITY_INTERRUPT
        "manual" -> AudioQueue.PRIORITY_MANUAL
        else -> if (role == "assistant") AudioQueue.PRIORITY_ASSISTANT else AudioQueue.PRIORITY_ANCHOR
    }
}
