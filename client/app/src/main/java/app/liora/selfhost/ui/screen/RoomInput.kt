package app.liora.selfhost.ui.screen

import java.net.URI

/** 直播间输入归一化：只提取已支持平台的唯一链接；不要把整段分享口令或无关地址交给服务端。 */
sealed interface RoomInput {
    data object Empty : RoomInput
    data class Number(val id: String) : RoomInput
    data class Link(val shareUrl: String) : RoomInput
    data object Invalid : RoomInput

    companion object {
        private val NUMBER_REGEX = Regex("^[0-9]+(?:\\.[0-9]+)?$")
        private const val MAX_ID_LENGTH = 64

        private val LINK = Regex("""https?://[^\s<>"'（）()【】《》，。；！？]+""", RegexOption.IGNORE_CASE)
        private val hosts = setOf("live.douyin.com", "www.douyin.com", "douyin.com", "m.douyin.com",
            "v.douyin.com", "vdouyin.com", "webcast.amemv.com")

        private fun supportedLink(value: String): String? = runCatching {
            val uri = URI(value)
            val scheme = uri.scheme?.lowercase()
            val standardPort = if (scheme == "https") 443 else 80
            value.takeIf {
                scheme in setOf("http", "https") && uri.host?.lowercase() in hosts &&
                    uri.rawUserInfo == null && uri.port in listOf(-1, standardPort) &&
                    uri.rawPath.orEmpty().length > 1
            }
        }.getOrNull()

        /** 全角数字与全角点转半角，去首尾空白和零宽字符。 */
        fun normalize(raw: String): String {
            val sb = StringBuilder(raw.length)
            for (ch in raw) {
                when (ch) {
                    in '\uFF10'..'\uFF19' -> sb.append(('0' + (ch - '\uFF10')))
                    '\uFF0E', '\u3002' -> sb.append('.')
                    0xFEFF.toChar(), '\u200B', '\u200C', '\u200D' -> Unit
                    '\u3000' -> sb.append(' ')
                    else -> sb.append(ch)
                }
            }
            return sb.toString().trim()
        }

        fun parse(raw: String): RoomInput {
            val value = normalize(raw)
            if (value.isEmpty()) return Empty
            if (value.length <= MAX_ID_LENGTH && NUMBER_REGEX.matches(value)) return Number(value)
            if (value.length > 4096) return Invalid
            val links = LINK.findAll(raw.trim())
                .mapNotNull { supportedLink(it.value.trimEnd('.', ',', ';', '!', '?', '、')) }
                .distinct().take(2).toList()
            return links.singleOrNull()?.let(::Link) ?: Invalid
        }
    }
}