package app.liora.selfhost.live

/** 占位符替换工具：与原 APK 的 VariableTextUtils 对应，支持 {nickname} {time} 等内置变量。 */
object VariableTextUtils {

    private val pattern = Regex("\\{(\\w+)}")

    /**
     * @param template  含占位符的模板，如 "欢迎 {nickname} 来到直播间"
     * @param variables  运行时变量，如 mapOf("nickname" to "小明")
     * @param keepUnknown 未提供的占位符是否原样保留（true）或替换为空串
     */
    fun render(template: String, variables: Map<String, String>, keepUnknown: Boolean = false): String {
        val builtin = mapOf(
            "time" to java.text.SimpleDateFormat("HH:mm", java.util.Locale.CHINA).format(java.util.Date()),
            "date" to java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.CHINA).format(java.util.Date()),
            "weekday" to listOf("星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六")[java.util.Calendar.getInstance().get(java.util.Calendar.DAY_OF_WEEK) - 1],
        )
        val all = builtin + variables
        return pattern.replace(template) { m ->
            val key = m.groupValues[1]
            when {
                all.containsKey(key) -> all[key]!!
                keepUnknown -> m.value
                else -> ""
            }
        }
    }

    fun extract(template: String): List<String> = pattern.findAll(template).map { it.groupValues[1] }.toList()
}
