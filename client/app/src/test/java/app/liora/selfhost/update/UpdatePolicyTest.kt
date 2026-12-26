package app.liora.selfhost.update

import app.liora.selfhost.network.ClientUpdate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdatePolicyTest {

    @Test
    fun `检查更新结果区分失败 未发布 有更新 已是最新`() {
        assertEquals(UpdateCheckOutcome.FAILED, UpdatePolicy.evaluate(null, 7))
        assertEquals(
            UpdateCheckOutcome.NOT_PUBLISHED,
            UpdatePolicy.evaluate(ClientUpdate(available = false, version_code = 0), 7),
        )
        assertEquals(
            UpdateCheckOutcome.NOT_PUBLISHED,
            UpdatePolicy.evaluate(ClientUpdate(available = true, version_code = 0), 7),
        )
        assertEquals(
            UpdateCheckOutcome.UPDATE_AVAILABLE,
            UpdatePolicy.evaluate(ClientUpdate(available = true, version_code = 8, version_name = "0.3.5"), 7),
        )
        assertEquals(
            UpdateCheckOutcome.UP_TO_DATE,
            UpdatePolicy.evaluate(ClientUpdate(available = true, version_code = 7, version_name = "0.3.4"), 7),
        )
        assertEquals(
            UpdateCheckOutcome.UP_TO_DATE,
            UpdatePolicy.evaluate(ClientUpdate(available = true, version_code = 6, version_name = "0.3.3"), 7),
        )
    }

    @Test
    fun `检查结果映射到界面状态`() {
        assertEquals(UpdateCheckState.FAILED, UpdatePolicy.checkStateOf(UpdateCheckOutcome.FAILED))
        assertEquals(UpdateCheckState.NOT_PUBLISHED, UpdatePolicy.checkStateOf(UpdateCheckOutcome.NOT_PUBLISHED))
        assertEquals(UpdateCheckState.UPDATE_AVAILABLE, UpdatePolicy.checkStateOf(UpdateCheckOutcome.UPDATE_AVAILABLE))
        assertEquals(UpdateCheckState.UP_TO_DATE, UpdatePolicy.checkStateOf(UpdateCheckOutcome.UP_TO_DATE))
    }

    @Test
    fun `远端版本号更大才算有更新`() {
        assertTrue(UpdatePolicy.isNewer(remoteVersionCode = 2, localVersionCode = 1))
        assertFalse(UpdatePolicy.isNewer(remoteVersionCode = 1, localVersionCode = 1))
        assertFalse(UpdatePolicy.isNewer(remoteVersionCode = 1, localVersionCode = 2))
    }

    @Test
    fun `服务端没给版本号时一律不更新`() {
        // 清单缺失或坏掉时服务端返回 0，绝不能因此把手机当成「该升级」
        assertFalse(UpdatePolicy.isNewer(remoteVersionCode = 0, localVersionCode = 1))
        assertFalse(UpdatePolicy.isNewer(remoteVersionCode = -3, localVersionCode = 1))
    }

    @Test
    fun `same version code with replaced package is treated as different release`() {
        fun update(sha: String = "a".repeat(64), url: String = "https://host/app.apk", size: Long = 100) = ClientUpdate(
            available = true,
            version_code = 8,
            version_name = "0.3.5",
            sha256 = sha,
            download_url = url,
            size_bytes = size,
        )
        assertTrue(UpdatePolicy.sameRelease(update(), update(sha = "a".repeat(64).uppercase())))
        assertFalse(UpdatePolicy.sameRelease(update(), update(sha = "b".repeat(64))))
        assertFalse(UpdatePolicy.sameRelease(update(), update(url = "https://host/replaced.apk")))
        assertFalse(UpdatePolicy.sameRelease(update(), update(size = 101)))
        assertTrue(UpdatePolicy.sameRelease(null, null))
        assertFalse(UpdatePolicy.sameRelease(null, update()))
        assertFalse(UpdatePolicy.sameRelease(update(), null))
    }

    @Test
    fun `sha256 与标准值一致且大小写不敏感`() {
        val bytes = "智能直播语音".toByteArray()
        val hex = UpdatePolicy.sha256Hex(bytes)
        assertEquals(64, hex.length)
        assertNull(UpdatePolicy.verify(bytes, hex))
        assertNull(UpdatePolicy.verify(bytes, hex.uppercase()))
    }

    @Test
    fun `校验不通过与校验信息缺失都要拒绝安装`() {
        val bytes = "fake-apk".toByteArray()
        val mismatch = UpdatePolicy.verify(bytes, "ab".repeat(32))
        assertNotNull(mismatch)
        assertTrue(mismatch!!.contains("校验失败"))
        // 没有校验信息等于来源不明，必须拒绝
        val missing = UpdatePolicy.verify(bytes, "   ")
        assertNotNull(missing)
        assertTrue(missing!!.contains("校验信息缺失"))
    }

    @Test
    fun `文件名只取最后一段且必须是安装包`() {
        assertEquals("app-0.2.0.apk", UpdatePolicy.safeFileName("https://host/static/client/app-0.2.0.apk", "fallback.apk"))
        assertEquals("app.apk", UpdatePolicy.safeFileName("/static/client/app.apk", "fallback.apk"))
        assertEquals("fallback.apk", UpdatePolicy.safeFileName("https://host/static/client/evil.sh", "fallback.apk"))
        assertEquals("fallback.apk", UpdatePolicy.safeFileName("", "fallback.apk"))
        assertEquals("fallback.apk", UpdatePolicy.safeFileName("https://host/.hidden.apk", "fallback.apk"))
    }

    @Test
    fun `下载地址必须是 http 或 https`() {
        assertTrue(UpdatePolicy.isDownloadable("https://live.example.com/static/client/app.apk"))
        assertTrue(UpdatePolicy.isDownloadable("  http://192.0.2.5:8000/static/client/app.apk "))
        assertFalse(UpdatePolicy.isDownloadable("file:///data/local/tmp/app.apk"))
        assertFalse(UpdatePolicy.isDownloadable("content://media/external/app.apk"))
        assertFalse(UpdatePolicy.isDownloadable(""))
    }
}
