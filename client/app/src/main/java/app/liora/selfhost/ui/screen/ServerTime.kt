package app.liora.selfhost.ui.screen

import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter

/** 服务端无时区时间按 UTC 解释；带 offset/Z 的 ISO 时间保留其真实时区。 */
internal fun parseServerInstant(raw: String): Instant? {
    val value = raw.trim()
    if (value.isEmpty()) return null
    runCatching { return OffsetDateTime.parse(value).toInstant() }
    runCatching { return LocalDateTime.parse(value).toInstant(ZoneOffset.UTC) }
    return null
}

internal fun formatServerTime(raw: String, pattern: String = "MM-dd HH:mm:ss", fallback: String = "时间未知"): String {
    val instant = parseServerInstant(raw) ?: return fallback
    return DateTimeFormatter.ofPattern(pattern).withZone(ZoneId.systemDefault()).format(instant)
}
