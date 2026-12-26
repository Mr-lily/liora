package app.liora.selfhost.ui.screen

import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.util.Locale
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink

internal const val MAX_VOICE_SAMPLE_BYTES = 8 * 1024 * 1024
internal const val MIN_VOICE_SAMPLE_BYTES = 1024

class VoiceInputException(message: String) : IllegalArgumentException(message)

class VoiceSampleInfo internal constructor(val displayName: String, internal val format: String) {
    override fun toString() = "VoiceSampleInfo(format=$format)"
}

private val voiceAudioTypes = mapOf("wav" to "audio/wav", "mp3" to "audio/mpeg", "m4a" to "audio/mp4")

internal fun voiceCloneName(name: String): String? = name.trim().takeIf {
    it.isNotEmpty() && it.codePointCount(0, it.length) <= 40 && it.none(Char::isISOControl)
}

internal fun describeVoiceSample(label: String?, size: Long?): VoiceSampleInfo {
    val display = label.orEmpty().trim()
    val format = display.substringAfterLast('.', "").lowercase(Locale.ROOT)
    if (format !in voiceAudioTypes) throw VoiceInputException("请选择 WAV、MP3 或 M4A 音频文件")
    if (size != null && size > MAX_VOICE_SAMPLE_BYTES) throw VoiceInputException("音频不能超过 8 MB")
    if (size != null && size in 0L until MIN_VOICE_SAMPLE_BYTES.toLong()) {
        throw VoiceInputException("音频为空或太短，请换一个文件")
    }
    return VoiceSampleInfo(display.filterNot(Char::isISOControl).take(160), format)
}

internal fun readVoiceSample(stream: InputStream, checkActive: () -> Unit = {}): ByteArray {
    val output = ByteArrayOutputStream()
    val chunk = ByteArray(16_384)
    while (true) {
        checkActive()
        // 即使提供方未报告大小，超限也只多读一个字节，不把文件保存在磁盘。
        val read = stream.read(chunk, 0, minOf(chunk.size, MAX_VOICE_SAMPLE_BYTES - output.size() + 1))
        if (read < 0) break
        if (read == 0) throw VoiceInputException("无法读取音频，请重新选择")
        if (output.size() + read > MAX_VOICE_SAMPLE_BYTES) throw VoiceInputException("音频不能超过 8 MB")
        output.write(chunk, 0, read)
    }
    if (output.size() < MIN_VOICE_SAMPLE_BYTES) throw VoiceInputException("音频为空或太短，请换一个文件")
    return output.toByteArray()
}

internal fun makeVoiceCloneUpload(info: VoiceSampleInfo, audio: ByteArray): RequestBody {
    require(audio.size in MIN_VOICE_SAMPLE_BYTES..MAX_VOICE_SAMPLE_BYTES)
    val type = requireNotNull(voiceAudioTypes[info.format]).toMediaType()
    val multipart = MultipartBody.Builder().setType(MultipartBody.FORM)
        .addFormDataPart("file", "reference.${info.format}", audio.toRequestBody(type))
        .build()
    // 整个请求体只发送一次，防止 OkHttp 透明重发一次结果未知的非幂等创建。
    return object : RequestBody() {
        override fun contentType(): MediaType = multipart.contentType()
        override fun contentLength(): Long = multipart.contentLength()
        override fun writeTo(sink: BufferedSink) = multipart.writeTo(sink)
        override fun isOneShot(): Boolean = true
    }
}
