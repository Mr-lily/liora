package app.liora.selfhost.ui.screen

import android.media.MediaDataSource
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.SynthesizeResponse
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.util.concurrent.TimeUnit
import javax.inject.Inject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import retrofit2.Retrofit
import retrofit2.http.POST
import retrofit2.http.Query
import retrofit2.http.Tag

internal fun audioModeHint(mode: String) = when (mode) {
    "mock" -> "模拟语音：只验证流程，不能试听真实音色。"
    "configured" -> "服务端已选择外部语音服务；实际是否可用以本次合成为准。"
    else -> "服务端未报告语音模式，暂不能确认真实音色。"
}

interface VoicePreviewRequests {
    @POST("/api/v1/audio/synthesize")
    suspend fun preview(@Query("text") text: String, @Query("voice_id") voiceId: Int,
        @Query("preview") strict: Boolean, @Tag identity: IdentityTag): SynthesizeResponse
}

/** Return a path on the selected server only; a loopback PUBLIC_BASE_URL is common behind a proxy. */
internal fun previewAudioUrl(root: String, raw: String): String {
    val base = root.toHttpUrl()
    val target = base.resolve(raw) ?: throw IOException("试听地址无效")
    val same = target.scheme == base.scheme && target.host == base.host && target.port == base.port
    require(same || target.host in setOf("127.0.0.1", "localhost", "::1")) { "试听地址不是自建服务器" }
    require(target.username.isEmpty() && target.password.isEmpty() && target.query == null && target.fragment == null)
    require(target.encodedPath.matches(Regex("/static/audio/[A-Za-z0-9_-]{1,160}[.](mp3|wav|ogg|m4a|aac)"))) { "试听音频路径无效" }
    return base.newBuilder().encodedPath(target.encodedPath).query(null).fragment(null).build().toString()
}

class VoicePreviewGateway @Inject constructor(retrofit: Retrofit) {
    private val api = retrofit.create(VoicePreviewRequests::class.java)
    private val download = OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
        .callTimeout(12, TimeUnit.SECONDS).build()
    suspend fun sample(voiceId: Int, root: String, epoch: Long): ByteArray {
        val audio = api.preview("你好，欢迎来到直播间。这是所选音色的试听。", voiceId, true, IdentityTag(epoch))
        val url = previewAudioUrl(root, audio.url)
        return withContext(Dispatchers.IO) {
            download.newCall(Request.Builder().url(url).build()).execute().use { response ->
                if (!response.isSuccessful) throw IOException("试听音频下载失败")
                val body = response.body ?: throw IOException("没有试听音频")
                val type = body.contentType()
                if (type != null && type.type != "audio" && type.toString().substringBefore(';') != "application/octet-stream")
                    throw IOException("试听服务未返回音频")
                val max = 2 * 1024 * 1024
                if (body.contentLength() > max) throw IOException("试听音频过大")
                body.byteStream().use { input ->
                    val out = ByteArrayOutputStream()
                    val buffer = ByteArray(8192)
                    while (true) {
                        val n = input.read(buffer)
                        if (n < 0) break
                        if (out.size() + n > max) throw IOException("试听音频过大")
                        out.write(buffer, 0, n)
                    }
                    if (out.size() == 0) throw IOException("没有试听音频")
                    out.toByteArray()
                }
            }
        }
    }
}

/** Already-downloaded audio, never a URL: no OS/cloud speech fallback or additional network access. */
internal class PreviewBuffer(private var audio: ByteArray?) : MediaDataSource() {
    @Synchronized override fun getSize(): Long = audio?.size?.toLong() ?: 0L
    @Synchronized override fun readAt(position: Long, target: ByteArray, offset: Int, size: Int): Int {
        val bytes = audio ?: return -1
        if (position < 0 || position >= bytes.size) return -1
        val n = minOf(size, bytes.size - position.toInt())
        bytes.copyInto(target, offset, position.toInt(), position.toInt() + n)
        return n
    }
    @Synchronized override fun close() { audio = null }
}
