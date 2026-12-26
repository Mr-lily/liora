package app.liora.selfhost.live

import app.liora.selfhost.network.ServerCommand

/** 互动消息策略：纯数据，最多保留 50 条、截断控制字符与超长文本，不直出原始载荷。 */
object InteractionPolicy {
    const val MAX_ITEMS = 50
    private const val MAX_TEXT = 120
    private const val MAX_NICKNAME = 24

    fun append(current: List<Interaction>, item: Interaction): List<Interaction> =
        (current + item).takeLast(MAX_ITEMS)

    fun sanitize(raw: String, max: Int): String = raw
        .map { ch -> if (ch.isISOControl()) ' ' else ch }
        .joinToString("")
        .trim()
        .take(max)

    fun sourceLabel(source: String?): String = when {
        source.isNullOrBlank() -> "人工"
        source == "authorized_push" -> "已授权"
        source == "android_manual" || source == "manual" -> "人工"
        else -> "人工"
    }

    fun fromCommand(command: ServerCommand, nowMs: Long, fallbackSource: String): Interaction? {
        if (command.type.uppercase() != "DANMAKU" && command.type.uppercase() != "CHAT") return null
        val content = sanitize(command.payload["content"] ?: command.payload["text"] ?: "", MAX_TEXT)
        if (content.isBlank()) return null
        val nickname = sanitize(command.payload["nickname"] ?: command.payload["user"] ?: "观众", MAX_NICKNAME)
        val type = command.payload["msg_type"] ?: command.payload["danmaku_type"] ?: "chat"
        val source = command.payload["source"]?.takeIf { it.isNotBlank() } ?: fallbackSource
        return Interaction(
            cmdId = command.cmd_id,
            type = sanitize(type, 16),
            nickname = nickname.ifBlank { "观众" },
            content = content,
            source = sourceLabel(source),
            receivedAtMs = nowMs,
        )
    }
}