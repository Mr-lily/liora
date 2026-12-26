package app.liora.selfhost

import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.BroadcastLogOut
import app.liora.selfhost.network.ClientErrorOut
import app.liora.selfhost.network.DanmakuEventOut
import app.liora.selfhost.network.LiveTaskUpdate
import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.network.PlaybackMetrics
import app.liora.selfhost.network.RoomLinkCreate
import app.liora.selfhost.network.ScheduleConfig
import app.liora.selfhost.network.TaskStats
import app.liora.selfhost.ui.screen.parseServerInstant
import java.time.Instant
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.Query

class MobileApiContractTest {
    private val json = Json { ignoreUnknownKeys = true; explicitNulls = false }

    @Test
    fun `task control endpoints match server routes`() {
        assertEquals("/api/v1/live/tasks/{id}/speak", AiliveApi::class.java.declaredMethods.single { it.name == "manualSpeak" }.annotations.filterIsInstance<POST>().single().value)
        assertEquals("/api/v1/live/tasks/{id}/playback/metrics", AiliveApi::class.java.declaredMethods.single { it.name == "playbackMetrics" }.annotations.filterIsInstance<GET>().single().value)
        assertEquals("/api/v1/client-errors", AiliveApi::class.java.declaredMethods.single { it.name == "listClientErrors" }.annotations.filterIsInstance<GET>().single().value)
        assertEquals("/api/v1/live/tasks/{id}/logs", AiliveApi::class.java.declaredMethods.single { it.name == "listBroadcastLogs" }.annotations.filterIsInstance<GET>().single().value)
        assertEquals("/api/v1/live/tasks/{id}", AiliveApi::class.java.declaredMethods.single { it.name == "updateTask" }.annotations.filterIsInstance<PATCH>().single().value)
        assertEquals("/api/v1/live/tasks/{id}", AiliveApi::class.java.declaredMethods.single { it.name == "deleteTask" }.annotations.filterIsInstance<DELETE>().single().value)
        assertEquals("/api/v1/client/latest", AiliveApi::class.java.declaredMethods.single { it.name == "probeClientLatest" }.annotations.filterIsInstance<GET>().single().value)
    }

    @Test
    fun `task update keeps schedule fields and omits unset nullable voices`() {
        val body = json.encodeToString(
            LiveTaskUpdate.serializer(),
            LiveTaskUpdate(name = "管理验收", schedule_config = ScheduleConfig(danmaku_source = "authorized_push")),
        )
        assertTrue(body.contains("\"name\":\"管理验收\""))
        assertTrue(body.contains("\"danmaku_source\":\"authorized_push\""))
        assertTrue(!body.contains("assistant_voice_id"))
    }

    @Test
    fun `schedule config roundtrip preserves fields not shown in editor`() {
        val serverJson = """
            {
              "assistant_switch_probability": 0.25,
              "min_same_text_interval_seconds": 35,
              "report_time_interval_seconds": 240,
              "welcome_cooldown_seconds": 25,
              "welcome_min_interval_seconds": 9.5,
              "like_min_interval_seconds": 21.0,
              "chat_repeat_window_seconds": 130.0,
              "max_queue_size": 60,
              "order_min_interval_seconds": 31.0,
              "audio_prefetch_count": 4,
              "main_loop_interval_seconds": 1.3,
              "sentence_gap_seconds": 0.2,
              "segment_join_max_chars": 180,
              "segment_join_max_scripts": 5,
              "max_consecutive_skips": 80,
              "danmaku_source": "manual",
              "danmaku_off_library_seconds": 12.5,
              "danmaku_websearch": false
            }
        """.trimIndent()
        val parsed = json.decodeFromString<ScheduleConfig>(serverJson)
        val task = json.decodeFromString<app.liora.selfhost.network.LiveTaskOut>(
            """{"id":5,"room_id":3,"name":"直播","status":"idle","anchor_voice_id":1,"assistant_voice_id":2,"schedule_config":$serverJson,"industry":"文旅","created_at":""}""",
        )
        assertEquals(12.5, parsed.danmaku_off_library_seconds, 0.0)
        assertEquals(false, parsed.danmaku_websearch)
        val copied = json.encodeToString(ScheduleConfig.serializer(), task.schedule_config.copy())
        assertTrue(copied.contains("\"welcome_min_interval_seconds\":9.5"))
        assertTrue(copied.contains("\"danmaku_websearch\":false"))


        assertEquals("文旅", task.industry)
    }

    @Test
    fun `query names match server metrics and client errors`() {
        val metrics = AiliveApi::class.java.declaredMethods.single { it.name == "playbackMetrics" }
        val errors = AiliveApi::class.java.declaredMethods.single { it.name == "listClientErrors" }
        assertTrue(metrics.parameterAnnotations.flatten().filterIsInstance<Query>().any { it.value == "minutes" })
        assertTrue(errors.parameterAnnotations.flatten().filterIsInstance<Query>().any { it.value == "task_id" })
    }

    @Test
    fun `room creation endpoints and payloads match server contract`() {
        val create = AiliveApi::class.java.declaredMethods.single { it.name == "createRoom" }
        assertEquals("/api/v1/live/rooms", create.annotations.filterIsInstance<POST>().single().value)
        assertTrue(create.parameterTypes.any { it == RoomLinkCreate::class.java })
        val manual = AiliveApi::class.java.declaredMethods.single { it.name == "createRoomManual" }
        assertEquals("/api/v1/live/rooms/manual", manual.annotations.filterIsInstance<POST>().single().value)
        val queryNames = manual.parameterAnnotations.flatten().filterIsInstance<Query>().map { it.value }.toSet()
        assertEquals(setOf("room_id", "title", "anchor_name"), queryNames)
        val body = json.encodeToString(RoomLinkCreate.serializer(), RoomLinkCreate("https://live.douyin.com/123", "名", "主播"))
        assertTrue(body.contains("\"share_url\":\"https://live.douyin.com/123\""))
        assertTrue(body.contains("\"title\":\"名\""))
        assertTrue(body.contains("\"anchor_name\":\"主播\""))
        val room = json.decodeFromString<LiveRoomOut>("""{"id":3,"platform":"douyin","room_id":"123","title":"名","anchor_name":"主播","share_url":"https://live.douyin.com/123"}""")
        assertEquals("https://live.douyin.com/123", room.share_url)
        // 缺 share_url 默认空串，老服务端响应不崩
        val old = json.decodeFromString<LiveRoomOut>("""{"id":3,"room_id":"123"}""")
        assertEquals("", old.share_url)
    }

    @Test
    fun `task stats decodes collector observation fields`() {
        val stats = json.decodeFromString<TaskStats>(
            """{"running":true,"paused":false,"role":"anchor","danmaku_source":{"kind":"authorized_push","running":true,"alive":false,"reconnects":2,"live_ended":true,"last_frame_ago":null},"auto_stopped_reason":null}""",
        )
        assertEquals(true, stats.running)
        assertEquals(true, stats.danmaku_source?.running)
        assertEquals(false, stats.danmaku_source?.alive)
        assertEquals(null, stats.danmaku_source?.last_frame_ago)
        assertEquals(true, stats.danmaku_source?.live_ended)
        assertEquals(2, stats.danmaku_source?.reconnects)
        val missing = json.decodeFromString<TaskStats>("""{}""")
        assertEquals(null, missing.running)
        assertEquals(null, missing.danmaku_source)
    }

    @Test
    fun `danmaku payload keeps ISO timestamp`() {
        val event = json.decodeFromString<DanmakuEventOut>("""{"id":7,"msg_id":"m1","msg_type":"chat","nickname":"观众","content":"怎么买","ts":"2026-12-12T09:23:45.123456"}""")
        assertEquals("怎么买", event.content)
        assertEquals(Instant.parse("2026-12-12T09:23:45.123456Z"), parseServerInstant(event.ts))
    }

    @Test
    fun `playback metrics payload uses local completion fields`() {
        val metrics = json.decodeFromString<PlaybackMetrics>("""{"task_id":5,"scope":"local_playback_completion","window_minutes":60,"dispatched":12,"local_completed":10,"incomplete":2,"local_completion_rate":0.8333,"latency_ms":{"samples":10,"min":120,"p50":400,"p90":900,"p99":1200,"max":1300,"mean":455.5},"by_trigger":{"time":{"dispatched":12,"completed":10}}}""")
        assertEquals(10, metrics.local_completed)
        assertEquals(0.8333, metrics.local_completion_rate!!, 0.0001)
        assertEquals(900.0, metrics.latency_ms.p90!!, 0.0)
        assertEquals(10, metrics.latency_ms.samples)
    }

    @Test
    fun `broadcast logs and client errors decode server field names`() {
        val log = json.decodeFromString<BroadcastLogOut>("""{"id":3,"role":"anchor","trigger":"danmaku","text":"欢迎光临","cmd_id":"cmd-3","latency_ms":321,"played":true,"played_at":"2026-12-12T09:24:00","created_at":"2026-12-12T09:23:58"}""")
        val error = json.decodeFromString<ClientErrorOut>("""{"id":4,"task_id":5,"kind":"playback","message":"播放失败","detail":"网络中断","source":"android","cmd_id":"cmd-4","count":2,"created_at":"2026-12-12T09:20:00+00:00","updated_at":"2026-12-12T09:21:00+00:00"}""")
        assertEquals("欢迎光临", log.text)
        assertEquals("danmaku", log.trigger)
        assertTrue(log.played)
        assertEquals("播放失败", error.message)
        assertEquals(2, error.count)
        assertEquals(Instant.parse("2026-12-12T09:21:00Z"), parseServerInstant(error.updated_at))
    }
}
