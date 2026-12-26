package app.liora.selfhost.update

import app.liora.selfhost.network.ClientUpdate
import java.security.MessageDigest

/** 手动检查更新的结果分类。 */
enum class UpdateCheckOutcome { FAILED, NOT_PUBLISHED, UPDATE_AVAILABLE, UP_TO_DATE }

/** 界面显示的更新检查状态（含进行中与初始态）。 */
enum class UpdateCheckState { IDLE, CHECKING, UPDATE_AVAILABLE, UP_TO_DATE, NOT_PUBLISHED, FAILED }

/**
 * 应用内更新的纯逻辑：版本比较、校验和、文件名清洗。
 *
 * 单独抽出来是为了能在 JVM 单测里直接验——下载与安装要真机，装包逻辑不该只靠人肉点。
 */
object UpdatePolicy {

    /** 远端版本号更大才算有更新；服务端没给版本号（0）时一律不更新。 */
    fun isNewer(remoteVersionCode: Int, localVersionCode: Int): Boolean =
        remoteVersionCode > 0 && remoteVersionCode > localVersionCode

    /**
     * 把一次检查结果归到四类：失败、服务器未发布、有更新、已是最新。
     * available=false 或 version_code<=0 表示服务端尚未放置更新清单/安装包。
     */
    fun evaluate(found: ClientUpdate?, localVersionCode: Int): UpdateCheckOutcome {
        if (found == null) return UpdateCheckOutcome.FAILED
        if (!found.available || found.version_code <= 0) return UpdateCheckOutcome.NOT_PUBLISHED
        return if (isNewer(found.version_code, localVersionCode)) {
            UpdateCheckOutcome.UPDATE_AVAILABLE
        } else {
            UpdateCheckOutcome.UP_TO_DATE
        }
    }

    /** 两次检查返回的是同一个已下载安装包（版本号相同但哈希/地址/大小被替换时不能复用旧文件）。 */
    fun sameRelease(previous: ClientUpdate?, next: ClientUpdate?): Boolean {
        if (previous == null || next == null) return previous == null && next == null
        return previous.version_code == next.version_code &&
            previous.sha256.trim().equals(next.sha256.trim(), ignoreCase = true) &&
            previous.download_url.trim() == next.download_url.trim() &&
            previous.size_bytes == next.size_bytes
    }

    fun checkStateOf(outcome: UpdateCheckOutcome): UpdateCheckState = when (outcome) {
        UpdateCheckOutcome.FAILED -> UpdateCheckState.FAILED
        UpdateCheckOutcome.NOT_PUBLISHED -> UpdateCheckState.NOT_PUBLISHED
        UpdateCheckOutcome.UPDATE_AVAILABLE -> UpdateCheckState.UPDATE_AVAILABLE
        UpdateCheckOutcome.UP_TO_DATE -> UpdateCheckState.UP_TO_DATE
    }

    fun sha256Hex(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    /**
     * 校验通过返回 null，否则返回中文原因。
     *
     * sha256 为空一律拒绝安装：这是从网络下载回来、直接装进手机的包，
     * 没有校验信息就等于装一个来源不明的包。
     */
    fun verify(bytes: ByteArray, expectedSha256: String): String? {
        val expected = expectedSha256.trim().lowercase()
        if (expected.isEmpty()) return "安装包校验信息缺失，已取消安装"
        return if (sha256Hex(bytes) == expected) null else "安装包校验失败，已删除下载文件"
    }

    /** 只取纯文件名，且必须是 .apk；下载地址被改坏时不至于写到目录外或写成别的文件。 */
    fun safeFileName(raw: String, fallback: String): String {
        val name = raw.substringAfterLast('/').substringAfterLast('\\').trim()
        val ok = name.isNotEmpty() && !name.startsWith(".") && name.endsWith(".apk", ignoreCase = true)
        return if (ok) name else fallback
    }

    /** Never fetch an APK from another host. Only the self-hosted update directory is accepted. */
    fun ownPackageUrl(raw: String, root: String): String? = runCatching {
        val home = java.net.URI(root)
        val target = home.resolve(raw.trim())
        fun port(uri: java.net.URI) = if (uri.port != -1) uri.port else if (uri.scheme == "https") 443 else 80
        require(target.scheme in setOf("https", "http") && target.scheme == home.scheme && target.host != null &&
            target.host.equals(home.host, ignoreCase = true) && port(target) == port(home) &&
            target.rawUserInfo == null && target.rawQuery == null && target.rawFragment == null &&
            target.rawPath.matches(Regex("/static/client/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,180}[.]apk")))
        target.toASCIIString()
    }.getOrNull()

    /** 下载地址必须是 http(s)：别的协议（file://、content://）不该被拿来装包。 */
    fun isDownloadable(url: String): Boolean {
        val value = url.trim().lowercase()
        return value.startsWith("http://") || value.startsWith("https://")
    }
}
