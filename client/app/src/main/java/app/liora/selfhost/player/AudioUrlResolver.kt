package app.liora.selfhost.player

import android.content.Context
import android.util.Log
import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.live.QueueItem
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.net.URI
import java.security.MessageDigest
import javax.inject.Inject
import javax.inject.Singleton

/**
 * 音频 URL 解析：合成、下载与缓存全部绑定一次授权快照。
 * 会话所属身份修订号与当前快照不一致时直接拒绝，不把旧任务的合成请求发到新服务器。
 */
@Singleton
class AudioUrlResolver internal constructor(
    private val readSnapshot: suspend () -> AuthSnapshot,
    private val synthesizeUrl: suspend (String, Int?, IdentityTag) -> String,
    private val cacheDir: () -> File,
    private val warn: (String) -> Unit,
    private val currentRevision: suspend (IdentityTag) -> String? = { null },
) {
    @Inject constructor(
        @ApplicationContext ctx: Context,
        api: AiliveApi,
        store: TokenStore,
    ) : this(
        store::snapshot,
        { text, voiceId, tag -> api.synthesize(text, voiceId, tag).url },
        { File(ctx.cacheDir, "audio").apply { mkdirs() } },
        { message -> Log.w(TAG, message) },
        { tag -> api.audioRevision(tag)["tts_revision"] },
    )

    suspend fun resolve(item: QueueItem, sessionKey: SessionKey): String? {
        val snapshot = readSnapshot()
        if (snapshot.identityEpoch != sessionKey.identityEpoch || snapshot.token.isNullOrBlank()) return null
        if (item.sessionKey != null && item.sessionKey != sessionKey) return null
        return withContext(Dispatchers.IO) {
            resolveWithSnapshot(item, snapshot)
        }
    }

    /** 仅当服务端已给出预合成地址时后台预下载到本地版本化缓存，不触发额外合成计费。 */
    suspend fun prefetch(item: QueueItem, sessionKey: SessionKey): Boolean {
        val prepared = item.audioUrl?.takeIf { it.isNotBlank() } ?: return false
        val snapshot = readSnapshot()
        if (snapshot.identityEpoch != sessionKey.identityEpoch || snapshot.token.isNullOrBlank()) return false
        if (item.sessionKey != null && item.sessionKey != sessionKey) return false
        return withContext(Dispatchers.IO) {
            try {
                resolveVersionedUrl(prepared, snapshot.root)
                true
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                false
            }
        }
    }

    /** 兼容旧入口：只使用当下快照；不用于新会话链路。 */
    suspend fun resolve(item: QueueItem): String? {
        val snapshot = readSnapshot()
        if (snapshot.token.isNullOrBlank()) return null
        return withContext(Dispatchers.IO) { resolveWithSnapshot(item, snapshot) }
    }

    private suspend fun resolveWithSnapshot(item: QueueItem, snapshot: AuthSnapshot): String? {
        val canUsePrepared = item.audioUrl != null && (item.audioRevision.isBlank() || try {
            currentRevision(IdentityTag(snapshot.identityEpoch)) == item.audioRevision
        } catch (c: CancellationException) {
            throw c
        } catch (_: Exception) {
            false // resolve again with current authenticated settings; never label the old clip as new
        })
        item.audioUrl?.takeIf { it.isNotBlank() && canUsePrepared }?.let { prepared ->
            try {
                return resolveVersionedUrl(prepared, snapshot.root)
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                warn("预合成音频不可用，退回实时合成")
            }
        }

        // 没有预合成地址时，只有服务端知道当前语速、齿音处理、厂商等参数对应的版本。
        // 必须先取得本次合成地址，不能读取旧版仅按文字和音色存放的文件。
        return try {
            val tag = IdentityTag(snapshot.identityEpoch)
            val url = try {
                synthesizeUrl(item.text, item.voiceId, tag)
            } catch (e: retrofit2.HttpException) {
                if (e.code() != 409) throw e
                // An earlier render finished while settings changed; retry exactly once.
                synthesizeUrl(item.text, item.voiceId, tag)
            }
            resolveVersionedUrl(url, snapshot.root)
        } catch (c: CancellationException) {
            throw c
        } catch (e: Exception) {
            warn("音频合成或下载失败：${e.javaClass.simpleName}")
            null
        }
    }

    private fun resolveVersionedUrl(raw: String, root: String): String {
        require(raw.isNotBlank()) { "音频地址为空" }
        val downloadUrl = AudioUrlPolicy.rewriteDownloadUrl(raw, root)
        val dest = File(cacheDir(), AudioUrlPolicy.cacheFileName(root, downloadUrl))
        if (dest.isFile && dest.length() > 0L) return dest.toURI().toString()

        // Do not hand an unverified URL to the media player. Otherwise it could follow a
        // redirect or switch endpoints when a prefetch fails. Render failures remain retryable.
        download(downloadUrl, dest)
        return dest.toURI().toString()
    }

    private fun download(url: String, dest: File) {
        val connection = (java.net.URL(url).openConnection() as java.net.HttpURLConnection).apply {
            instanceFollowRedirects = false
            connectTimeout = 5_000
            readTimeout = 10_000
        }
        try {
            if (connection.responseCode !in 200..299) throw java.io.IOException("无法下载本服务的音频")
            connection.getInputStream().use { input ->
                AudioCacheWrite.commit(dest, connection.contentLengthLong, input)
            }
        } finally {
            connection.disconnect()
        }
    }

    private companion object {
        const val TAG = "AudioUrlResolver"
    }
}

/** 与 Android 运行时无关的地址和缓存规则，便于 JVM 单测直接覆盖。 */
internal object AudioUrlPolicy {
    fun rewriteDownloadUrl(rawUrl: String, baseUrl: String): String {
        val base = URI(ensureTrailingSlash(baseUrl.trim()))
        require(base.scheme in setOf("http", "https") && !base.host.isNullOrBlank() && base.userInfo == null)
        val value = rawUrl.trim()
        val raw = URI(if (value.matches(Regex("[A-Za-z0-9_-][A-Za-z0-9_.-]+"))) "/static/audio/" + value else value)
        val resolved = base.resolve(raw)
        require(resolved.scheme in setOf("http","https") && resolved.rawUserInfo == null && resolved.rawFragment == null)
        fun port(uri: URI) = if (uri.port != -1) uri.port else if (uri.scheme == "https") 443 else 80
        val same = base.scheme == resolved.scheme && base.host.equals(resolved.host, ignoreCase = true) && port(base) == port(resolved)
        val local = resolved.host.orEmpty().trim('[',']').lowercase() in setOf("localhost","::1","127.0.0.1")
        require(same || local) { "音频不在自建服务器" }
        require(resolved.rawPath.matches(Regex("/static/audio/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,200}"))) { "音频路径无效" }
        // Always use the authorized origin; a server may have constructed its public URL with loopback.
        return URI(base.scheme, null, base.host, base.port, resolved.path, resolved.query, null).toString()
    }

    fun extensionOf(url: String): String {
        val path = URI(url).path.orEmpty()
        val name = path.substringAfterLast('/')
        val ext = name.substringAfterLast('.', "")
        return ext.lowercase().takeIf { it.matches(Regex("[a-z0-9]{1,8}")) } ?: "mp3"
    }

    /** 只认当前服务端给出的完整音频地址（含查询参数）和格式，不扫描旧文字键或临时文件。 */
    fun cacheFileName(root: String, resolvedUrl: String): String {
        val identity = "server-url|$root|$resolvedUrl"
        val key = MessageDigest.getInstance("SHA-256").digest(identity.toByteArray())
            .joinToString("") { "%02x".format(it) }
        return "$key.${extensionOf(resolvedUrl)}"
    }

    private fun ensureTrailingSlash(url: String): String = if (url.endsWith('/')) url else "$url/"
}

/** 临时文件与目标同目录，只有完整下载才能进入可播放缓存。 */
internal object AudioCacheWrite {
    fun commit(dest: File, expected: Long, input: java.io.InputStream) {
        val staging = File.createTempFile("incoming-", ".part", dest.parentFile)
        try {
            val limit = 32L * 1024 * 1024
            if (expected > limit) throw java.io.IOException("音频超过本地缓存上限")
            var bytes = 0L
            staging.outputStream().use { out ->
                val buffer = ByteArray(8192)
                while (true) {
                    val n = input.read(buffer)
                    if (n < 0) break
                    bytes += n
                    if (bytes > limit) throw java.io.IOException("音频超过本地缓存上限")
                    out.write(buffer, 0, n)
                }
            }
            if (bytes == 0L || (expected >= 0 && bytes != expected)) {
                throw java.io.IOException("音频下载不完整")
            }
            java.nio.file.Files.move(
                staging.toPath(), dest.toPath(),
                java.nio.file.StandardCopyOption.ATOMIC_MOVE,
                java.nio.file.StandardCopyOption.REPLACE_EXISTING,
            )
        } finally {
            staging.delete()
        }
    }
}
