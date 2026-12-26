package app.liora.selfhost.update

import app.liora.selfhost.network.ClientReleaseNote
import app.liora.selfhost.network.ClientUpdate
import kotlinx.serialization.json.Json
import org.junit.Assert.*
import org.junit.Test

class ReleaseNotesTest {
    @Test fun currentVersionNotesStillShowAfterUpgrade() {
        val found = ClientUpdate(available = true, version_code = 23, version_name = "测试版",
            notes = "弹幕：保留回答\n语速：后续生效", published_on = "2026-12-25")
        assertFalse(UpdatePolicy.isNewer(found.version_code, 23))
        val only = ReleaseNotes.entries(found, 23).single()
        assertEquals("测试版 · 本机已安装 · 最新发布", only.heading)
        assertEquals("2026-12-25", only.date)
        assertEquals(listOf("弹幕：保留回答", "语速：后续生效"), only.lines)
    }
    @Test fun olderInstalledBuildIsNotLabelledLatest() {
        val found = ClientUpdate(available = true, version_code = 23, version_name = "新版",
            history = listOf(ClientReleaseNote(22, "旧版", "旧说明"), ClientReleaseNote(23, "重复")))
        val entries = ReleaseNotes.entries(found, 22)
        assertEquals(listOf("新版 · 最新发布", "旧版 · 本机已安装"), entries.map { it.heading })
        assertEquals(listOf("旧说明"), entries.last().lines)
    }
    @Test fun olderServerPayloadStillReadableWithoutGuessingDate() {
        val found = Json.decodeFromString<ClientUpdate>("""{"available":true,"version_code":18,"version_name":"旧版","notes":"普通说明"}""")
        val entry = ReleaseNotes.entries(found, 20).single()
        assertEquals("", entry.date)
        assertEquals(listOf("普通说明"), entry.lines)
        assertFalse(entry.heading.contains("已安装"))
        assertTrue(ReleaseNotes.entries(found.copy(available = false), 20).isEmpty())
        assertTrue(ReleaseNotes.entries(null, 20).isEmpty())
    }
}
