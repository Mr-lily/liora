package app.liora.selfhost.update

import app.liora.selfhost.network.ClientReleaseNote
import app.liora.selfhost.network.ClientUpdate

/** 只读展示模型，没有地址、安装动作或强制升级选项。 */
data class ReleaseNotesEntry(val heading: String, val date: String, val lines: List<String>)

object ReleaseNotes {
    fun entries(found: ClientUpdate?, installedCode: Int): List<ReleaseNotesEntry> {
        if (found == null || !found.available || found.version_code <= 0) return emptyList()
        val latest = ClientReleaseNote(found.version_code, found.version_name, found.notes, found.published_on)
        val older = found.history.filter { it.version_code in 1 until found.version_code }
            .distinctBy { it.version_code }.sortedByDescending { it.version_code }.take(12)
        return (listOf(latest) + older).map { row ->
            val tag = when {
                row.version_code == installedCode && row.version_code == found.version_code -> "本机已安装 · 最新发布"
                row.version_code == installedCode -> "本机已安装"
                row.version_code == found.version_code -> "最新发布"
                else -> "历史版本"
            }
            val name = row.version_name.trim().ifEmpty { "构建 " + row.version_code }
            val lines = row.notes.trim().take(6000).lineSequence().map(String::trim).filter(String::isNotEmpty).toList()
            ReleaseNotesEntry("$name · $tag", row.published_on, lines.ifEmpty { listOf("这次发布没有附上文字说明。") })
        }
    }
}
