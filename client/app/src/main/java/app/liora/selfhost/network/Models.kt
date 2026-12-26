package app.liora.selfhost.network

import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.builtins.MapSerializer
import kotlinx.serialization.builtins.serializer
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive

@Serializable
class LoginRequest(val phone: String, val password: String)

@Serializable
data class LoginResponse(
    val access_token: String,
    val token_type: String = "bearer",
    val expires_in: Int,
    val nickname: String = "",
)

@Serializable
data class ClientConfig(
    val audio_mode: String = "unknown",


    val ws_heartbeat_seconds: Int = 30,
    val danmaku_batch_window_ms: Int = 800,
    val version: String = "",
)

@Serializable
data class ClientReleaseNote(
    val version_code: Int = 0,
    val version_name: String = "",
    val notes: String = "",
    val published_on: String = "",
)

/** 旧服务端可不提供发布日期和历史记录。 */
@Serializable
data class ClientUpdate(
    val available: Boolean = false,
    val version_code: Int = 0,
    val version_name: String = "",
    val download_url: String = "",
    val sha256: String = "",
    val size_bytes: Long = 0,
    val notes: String = "",
    val force: Boolean = false,
    val published_on: String = "",
    val history: List<ClientReleaseNote> = emptyList(),
)

@Serializable
data class RoomLinkCreate(
    val share_url: String,
    val title: String = "",
    val anchor_name: String = "",
)

@Serializable
data class RoomPreviewRequest(val input: String)

@Serializable
data class RoomPreview(val room_id: String, val title: String = "", val anchor_name: String = "")

@Serializable
data class LiveRoomOut(
    val id: Int,
    val platform: String = "douyin",
    val room_id: String,
    val title: String = "",
    val anchor_name: String = "",
    val share_url: String = "",
)

@Serializable
data class VoiceOut(
    val id: Int,
    val name: String,
    val provider_voice_id: String,
    val category: String = "classic",
    val is_cloned: Boolean = false,
    val status: String = "ready",
    val group: String = "",
    val model: String = "",
)

/** 与服务端 `ScheduleConfig` 对齐；复制/更新任务时完整回传，避免把未展示的播报参数重置为默认值。 */
@Serializable
data class ScheduleConfig(
    val assistant_switch_probability: Double = 0.10,
    val min_same_text_interval_seconds: Int = 30,
    val report_time_interval_seconds: Int = 300,
    val welcome_cooldown_seconds: Int = 20,
    val welcome_min_interval_seconds: Double = 8.0,
    val like_min_interval_seconds: Double = 20.0,
    val chat_repeat_window_seconds: Double = 120.0,
    val max_queue_size: Int = 50,
    val order_min_interval_seconds: Double = 30.0,
    val audio_prefetch_count: Int = 3,
    val main_loop_interval_seconds: Double = 1.2,
    val sentence_gap_seconds: Double = 0.18,
    val segment_join_max_chars: Int = 200,
    val segment_join_max_scripts: Int = 4,
    val max_consecutive_skips: Int = 100,
    val danmaku_source: String = "",
    val danmaku_off_library_seconds: Double = 0.0,
    val danmaku_websearch: Boolean = true,
)

@Serializable
data class LiveTaskCreate(
    val room_id: Int,
    val name: String = "",
    val anchor_voice_id: Int? = null,
    val assistant_voice_id: Int? = null,
    val schedule_config: ScheduleConfig = ScheduleConfig(),


    val industry: String = "通用",
)

@Serializable
data class LiveTaskUpdate(
    val name: String? = null,
    val anchor_voice_id: Int? = null,
    val assistant_voice_id: Int? = null,
    val schedule_config: ScheduleConfig? = null,
)

@Serializable
data class LiveTaskOut(
    val id: Int,
    val room_id: Int,
    val name: String,
    val status: String,
    val anchor_voice_id: Int?,
    val assistant_voice_id: Int?,
    val schedule_config: ScheduleConfig,


    val industry: String = "通用",
    @SerialName("created_at") val createdAt: String,
    @SerialName("started_at") val startedAt: String? = null,
    @SerialName("effective_danmaku_source") val effectiveDanmakuSource: String? = null,
    @SerialName("collector_stopped_generation") val collectorStoppedGeneration: Int? = null,
)

@Serializable
data class ScriptCreate(
    val room_id: Int? = null,
    val role: String = "anchor",
    val trigger: String = "always",
    val text: String,
    val keywords: List<String> = emptyList(),
    val variables: List<String> = emptyList(),
    val priority: Int = 0,
    val enabled: Boolean = true,
)

@Serializable
data class ScriptOut(
    val id: Int,
    val room_id: Int?,
    val role: String,
    val trigger: String,
    val text: String,
    val keywords: List<String>,
    val variables: List<String>,
    val priority: Int,
    val enabled: Boolean,
    @SerialName("created_at") val createdAt: String,
)

@Serializable
data class DanmakuItem(
    val msg_id: String,
    val msg_type: String = "chat",
    val nickname: String = "",
    val content: String = "",
    val ts: Double = 0.0,
    val meta: Map<String, String> = emptyMap(),
)

@Serializable
data class DanmakuBatch(val items: List<DanmakuItem>)

@Serializable
data class GenerateRequest(
    val industry: String = "通用",
    val role: String = "anchor",
    val trigger: String = "always",
    val context: List<String> = emptyList(),
    val variables: Map<String, String> = emptyMap(),
    val max_candidates: Int = 3,
)

@Serializable
data class GenerateResponse(val candidates: List<String>, val provider: String, val degraded: Boolean = false)

@Serializable
data class SynthesizeResponse(val url: String, val duration_ms: Int, val sha256: String, val cached: Boolean = false)

/**
 * 保留 `payload["text"]` 的字符串读取方式，同时通过 [values] 保留服务端原始 JSON 类型。
 * 这样 int/bool/null/float 不会再被强制按 String 解码，也无需改动 LiveManager。
 */
@Serializable(with = CommandPayloadSerializer::class)
data class CommandPayload(val values: Map<String, JsonElement> = emptyMap()) {
    operator fun get(key: String): String? = when (val value = values[key]) {
        null, JsonNull -> null
        is JsonPrimitive -> value.content
        else -> value.toString()
    }

    fun element(key: String): JsonElement? = values[key]
}

object CommandPayloadSerializer : KSerializer<CommandPayload> {
    private val delegate = MapSerializer(String.serializer(), JsonElement.serializer())
    override val descriptor: SerialDescriptor = delegate.descriptor

    override fun serialize(encoder: Encoder, value: CommandPayload) {
        delegate.serialize(encoder, value.values)
    }

    override fun deserialize(decoder: Decoder): CommandPayload = CommandPayload(delegate.deserialize(decoder))
}

/** 服务端下发指令：解耦「服务端决策」与「本地播放」。 */
@Serializable
data class ServerCommand(
    val cmd_id: String,
    val task_id: Int,
    val type: String,  // SPEAK | SKIP | SWITCH_VOICE | REPORT | PAUSE | RESUME
    val payload: CommandPayload = CommandPayload(),
    val ts: Double,
)

@Serializable
data class ClientMessage(val type: String, val payload: Map<String, String> = emptyMap())

/** 客户端异常上报，字段全部有默认值：出错时不该因为参数不全再抛一次。 */
@Serializable
data class ClientErrorIn(
    val kind: String = "other",
    val message: String = "",
    val detail: String = "",
    val source: String = "android",
    @SerialName("cmd_id") val cmdId: String = "",
    @SerialName("task_id") val taskId: Int? = null,
    @SerialName("terminal_playback_failure") val terminalPlaybackFailure: Boolean = false,
)

@Serializable
data class ClientErrorOut(
    val id: Int,
    val task_id: Int? = null,
    val kind: String,
    val message: String = "",
    val detail: String = "",
    val source: String = "android",
    val cmd_id: String = "",
    val count: Int = 1,
    val created_at: String = "",
    val updated_at: String = "",
)

@Serializable
data class DanmakuEventOut(
    val id: Int,
    val msg_id: String = "",
    val msg_type: String = "chat",
    val nickname: String = "观众",
    val content: String = "",
    val ts: String = "",
)

@Serializable
data class ManualSpeakRequest(val text: String)

@Serializable
data class ManualSpeakResult(val delivered: Boolean = false, val cmd_id: String? = null, val reason: String? = null)

@Serializable
data class CollectorStats(
    val kind: String? = null,
    val running: Boolean? = null,
    val alive: Boolean? = null,
    val reconnects: Int? = null,
    val live_ended: Boolean? = null,
    val last_frame_ago: Double? = null,
)

@Serializable
data class TaskStats(
    val waiting_for_live: Boolean = false,
    val running: Boolean? = null,
    val paused: Boolean? = null,
    val role: String? = null,
    val answered_from_library: Int = 0,
    val answered_realtime: Int = 0,
    val answered_from_web: Int = 0,
    val unanswerable: Int = 0,
    val danmaku_source: CollectorStats? = null,
    val auto_stopped_reason: String? = null,
)

@Serializable
data class CollectorActionResponse(
    val ok: Boolean,
    val message: String = "",
    val collecting: Boolean = false,
    val generation: Int? = null,
    /** 本次启动是否真正创建了新采集；重复启动“已经在采集”为 false，不获得定向取消权。 */
    val created: Boolean? = null,
)

@Serializable
data class LatencyMetrics(
    val samples: Int = 0,
    val min: Double? = null,
    val p50: Double? = null,
    val p90: Double? = null,
    val p99: Double? = null,
    val max: Double? = null,
    val mean: Double? = null,
)

@Serializable
data class PlaybackMetrics(
    val task_id: Int = 0,
    val scope: String = "local_playback_completion",
    val description: String = "",
    val window_minutes: Int = 60,
    val dispatched: Int = 0,
    val local_completed: Int = 0,
    val incomplete: Int = 0,
    val local_completion_rate: Double? = null,
    val latency_ms: LatencyMetrics = LatencyMetrics(),
    val latency_hint: String = "",
    val outage_hint: String = "",
)

@Serializable
data class BroadcastLogOut(
    val id: Int,
    val role: String = "anchor",
    val trigger: String = "time",
    val text: String = "",
    val cmd_id: String = "",
    val latency_ms: Long? = null,
    val played: Boolean = false,
    val played_at: String? = null,
    val created_at: String = "",
)
