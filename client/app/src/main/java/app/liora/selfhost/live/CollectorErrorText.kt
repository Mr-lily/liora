package app.liora.selfhost.live

/** 采集错误统一转为固定中文，不直接展示异常类名、URL 或浏览器原始报错。 */
object CollectorErrorText {
    private val URL = Regex("""https?://\S+""")
    private val EXCEPTION = Regex("""[A-Za-z]+(?:Exception|Error)\b""")
    private val STACK = Regex("""\bat\s+[\w.$]+\(.*?\)""")

    fun map(raw: String?): String {
        val text = raw.orEmpty().trim()
        if (text.isEmpty()) return "采集失败，可点击重试"
        if (text.contains("超时") || text.contains("timeout", ignoreCase = true)) return "采集启动超时，请确认直播伴侣在前台后重试"
        if (text.contains("权限") || text.contains("denied", ignoreCase = true)) return "缺少采集所需权限，请检查设置后重试"
        if (text.contains("端口") || text.contains("9222") || text.contains("连不上")) return "未连接到直播伴侣调试端口，请先开启开发者调试后重试"
        if (text.contains("未挂载") || text.contains("页面已关闭") || text.contains("target closed", ignoreCase = true)) return "采集页面已关闭，可点击重试"
        if (text.contains("无帧") || text.contains("no frame", ignoreCase = true)) return "采集长时间没有收到画面，请重试"
        if (text.contains("登录") || text.contains("未开播")) return "请先在直播伴侣中登录并开播"
        return "采集异常，可点击重试"
    }

    /** 去除异常名、URL 与堆栈，仅用于日志，不作为界面文案。 */
    fun scrubForLog(raw: String): String = STACK.replace(URL.replace(EXCEPTION.replace(raw, "错误"), "[链接]"), "[堆栈]").take(300)
}