package app.liora.selfhost.update

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import app.liora.selfhost.BuildConfig
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.ClientUpdate
import app.liora.selfhost.player.KeepAlive
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.TimeUnit
import javax.inject.Inject
import javax.inject.Singleton

/** 更新过程中的可预期失败：界面直接显示 [reason]，不再套一层「稍后重试」。 */
class UpdateFailure(val reason: String) : Exception(reason)

/**
 * 应用内更新：查版本 → 下载 → 校验 → 拉起系统安装器。
 *
 * 为什么不是「热更新」：原生 Kotlin + Compose 的界面在编译期就定死了，没有改文本就生效的路径；
 * 而天天变的东西（话术、音色、任务、配置）都在服务端，本来就不需要重装。
 * 所以这里只解决「不用每次手动找文件、下载、再去文件管理器里点安装」这一件事。
 *
 * 两条 Android 硬限制（不是实现偷懒）：
 * 1. 系统安装界面必须有人点「安装」，普通应用做不到静默安装；
 * 2. 新包必须与已装应用**同一签名且版本号更大**，否则系统直接报「应用未安装」。
 */
@Singleton
class UpdateManager @Inject constructor(
    private val api: AiliveApi,
    private val store: app.liora.selfhost.data.TokenStore,
    @ApplicationContext private val context: Context,
) {
    // 下载走独立客户端：主客户端的拦截器会把所有请求重写到 /api/v1 下，装包地址不在那个前缀里
    private val http = OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .build()

    /** 查更新失败返回 null：查不到版本不该打断正在进行的直播。 */
    suspend fun check(): ClientUpdate? = runCatching { api.clientLatest() }.getOrNull()

    fun isNewer(update: ClientUpdate): Boolean =
        update.available && UpdatePolicy.isNewer(update.version_code, BuildConfig.VERSION_CODE)

    /** 下载并校验；成功返回可安装的文件，失败抛 [UpdateFailure]（原因已是中文）。 */
    suspend fun download(update: ClientUpdate, onProgress: (Int) -> Unit = {}): File =
        withContext(Dispatchers.IO) {
            val snapshot = store.snapshot()
            val url = UpdatePolicy.ownPackageUrl(update.download_url, snapshot.root) ?: throw UpdateFailure("安装包不在当前自建服务上，已取消更新")
            val dir = File(context.filesDir, UPDATE_DIR).apply { mkdirs() }
            // 每次只留一个包：旧版本留着只会占空间，还容易装错
            dir.listFiles()?.forEach { it.delete() }
            val target = File(dir, UpdatePolicy.safeFileName(url, "app-${update.version_code}.apk"))

            val bytes = try {
                http.newCall(Request.Builder().url(url).build()).execute().use { response ->
                    if (!response.isSuccessful) throw UpdateFailure("安装包下载失败，状态码 ${response.code}")
                    val body = response.body ?: throw UpdateFailure("安装包下载内容为空")
                    val total = body.contentLength().takeIf { it > 0 } ?: update.size_bytes
                    val out = ByteArrayOutputStream()
                    val buffer = ByteArray(64 * 1024)
                    var read = 0L
                    body.byteStream().use { input ->
                        while (true) {
                            val n = input.read(buffer)
                            if (n < 0) break
                            out.write(buffer, 0, n)
                            read += n
                            if (total > 0) onProgress(((read * 100) / total).toInt().coerceIn(0, 100))
                        }
                    }
                    out.toByteArray()
                }
            } catch (failure: UpdateFailure) {
                throw failure
            } catch (error: Exception) {
                throw UpdateFailure("安装包下载失败，请检查网络后重试")
            }

            UpdatePolicy.verify(bytes, update.sha256)?.let { reason ->
                target.delete()
                throw UpdateFailure(reason)
            }
            target.writeBytes(bytes)
            target
        }

    /** Android 8+ 需要用户在设置里开「安装未知应用」，没开时先引导过去。 */
    fun canInstall(): Boolean =
        Build.VERSION.SDK_INT < Build.VERSION_CODES.O || context.packageManager.canRequestPackageInstalls()

    fun installIntent(file: File): Intent {
        val uri = FileProvider.getUriForFile(context, "${BuildConfig.APPLICATION_ID}.fileprovider", file)
        return Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
    }

    fun installPermissionIntent(): Intent =
        Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    /** 后台保活状态：是否已被系统排除在省电优化之外（单机开播时播报服务要长期活着）。 */
    fun isIgnoringBatteryOptimizations(): Boolean = KeepAlive.isIgnoringBatteryOptimizations(context)

    private companion object {
        const val UPDATE_DIR = "update"
    }
}
