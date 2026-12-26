package app.liora.selfhost.network

import okhttp3.HttpUrl
import okhttp3.RequestBody
import okhttp3.HttpUrl.Companion.toHttpUrl
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.Query
import retrofit2.http.Tag

/** 统一规范化服务器根地址、REST 前缀与 WebSocket 地址，供 REST、WS 和音频地址解析共用。 */
object ServerUrls {
    const val API_PREFIX = "/api/v1"

    /** 返回只含 scheme/host/port 且以 `/` 结尾的根地址；允许输入带或不带 `/api/v1`。 */
    fun root(raw: String): String {
        val value = raw.trim()
        require(value.isNotEmpty()) { "服务器地址不能为空" }
        val parsed = try {
            value.toHttpUrl()
        } catch (error: IllegalArgumentException) {
            throw IllegalArgumentException("服务器地址无效", error)
        }
        require(app.liora.selfhost.BuildConfig.DEBUG || parsed.isHttps) { "正式版需要安全的服务器地址" }
        require(parsed.username.isEmpty() && parsed.password.isEmpty()) { "服务器地址不能包含用户信息" }
        require(parsed.query == null && parsed.fragment == null) { "服务器地址不能包含查询参数或片段" }
        val path = parsed.encodedPath.trimEnd('/')
        require(path.isEmpty() || path == API_PREFIX) { "服务器地址路径只能是 / 或 $API_PREFIX" }
        return parsed.newBuilder()
            .encodedPath("/")
            .build()
            .toString()
    }

    fun rootOrNull(raw: String?): String? = raw?.let { runCatching { root(it) }.getOrNull() }

    /** 已保存地址为空或无效时，以构建默认地址作为实际生效根地址。 */
    fun effectiveRoot(stored: String?, fallback: String): String =
        rootOrNull(stored) ?: rootOrNull(fallback) ?: fallback.trim()

    /** 输入地址规范化后是否与当前实际生效地址相同；非法输入不算同址。 */
    fun isSameRoot(stored: String?, input: String, fallback: String): Boolean {
        val target = rootOrNull(input) ?: return false
        return target == effectiveRoot(stored, fallback)
    }

    fun apiRoot(raw: String): HttpUrl = root(raw).toHttpUrl().newBuilder()
        .encodedPath("$API_PREFIX/")
        .build()

    /** 将 Retrofit 已生成的 `/api/v1/...` 请求重写到当前保存的服务器。 */
    fun rewriteApi(request: HttpUrl, currentRoot: String): HttpUrl {
        val prefix = "$API_PREFIX/"
        val path = request.encodedPath
        require(path.startsWith(prefix)) { "REST 请求必须位于 $API_PREFIX 下：$path" }
        return apiRoot(currentRoot).newBuilder()
            .addEncodedPathSegments(path.removePrefix(prefix))
            .encodedQuery(request.encodedQuery)
            .build()
    }

    /**
     * 实时指令 WebSocket。`role=monitor` 表示这是「带到现场的出声端」：
     * 服务端只把 SPEAK 发给 monitor，PC 控制台退回只看不播。
     * 不带 role 时服务端按 console 处理，两端会同时出声（回声）。
     */
    fun webSocket(raw: String, taskId: Int, token: String, role: String? = null): String {
        val builder = apiRoot(raw).newBuilder()
            .addPathSegments("ws/live")
            .addPathSegment(taskId.toString())
        if (role != null) builder.addQueryParameter("role", role)
        val http = builder
            .addQueryParameter("token", token)
            .build()
            .toString()
        return when {
            http.startsWith("https://") -> "wss://${http.removePrefix("https://")}"
            else -> "ws://${http.removePrefix("http://")}"
        }
    }
}

/** 与服务端 `/api/v1` 对齐的 REST 接口。 */
interface AiliveApi {
    @POST("/api/v1/auth/login")
    suspend fun login(@Body body: LoginRequest, @Tag target: LoginTarget): LoginResponse

    @GET("/api/v1/config")
    suspend fun config(): ClientConfig

    /** 检查更新：服务端不要求登录，令牌过期时也要能升级。 */
    @GET("/api/v1/client/latest")
    suspend fun clientLatest(): ClientUpdate

    /** 匿名探测目标服务器是否可达；拦截器按 ServerProbeTag 定向且不带当前令牌。 */
    @GET("/api/v1/client/latest")
    suspend fun probeClientLatest(@Tag probe: ServerProbeTag): ClientUpdate

    /** Read-only even for rooms not yet saved. Older servers may return 404. */
    @POST("/api/v1/live/rooms/preview")
    suspend fun previewRoom(@Body body: RoomPreviewRequest, @Tag tag: IdentityTag): RoomPreview

    @POST("/api/v1/live/rooms")
    suspend fun createRoom(@Body body: RoomLinkCreate, @Tag tag: IdentityTag? = null): LiveRoomOut

    /** 纯编号（含带点编号）走 Query 契约，旧调用只传 room_id 仍兼容。 */
    @POST("/api/v1/live/rooms/manual")
    suspend fun createRoomManual(
        @Query("room_id") roomId: String,
        @Query("title") title: String = "",
        @Query("anchor_name") anchorName: String = "",
        @Tag tag: IdentityTag? = null,
    ): LiveRoomOut

    @GET("/api/v1/live/rooms")
    suspend fun listRooms(@Tag tag: IdentityTag? = null): List<LiveRoomOut>

    @GET("/api/v1/voice/list")
    suspend fun listVoices(@Tag identity: IdentityTag? = null): List<VoiceOut>

    @POST("/api/v1/voice/clone")
    suspend fun createVoiceClone(
        @Query("name") name: String,
        @Body audio: RequestBody,
        @Tag identity: IdentityTag,
    ): VoiceOut

    @POST("/api/v1/voice/{id}/refresh")
    suspend fun refreshVoiceClone(@retrofit2.http.Path("id") id: Int, @Tag identity: IdentityTag): VoiceOut

    @POST("/api/v1/scripts")
    suspend fun createScript(@Body body: ScriptCreate): ScriptOut

    @GET("/api/v1/scripts")
    suspend fun listScripts(@Query("room_id") roomId: Int?): List<ScriptOut>

    @retrofit2.http.Multipart
    @POST("/api/v1/scripts/import/preview")
    suspend fun previewScripts(
        @retrofit2.http.Part file: okhttp3.MultipartBody.Part,
        @Query("room_id") room: Int?,
        @Query("ai_review") ai: Boolean,
        @Tag identity: IdentityTag,
    ): ScriptPreview

    @POST("/api/v1/scripts/import/commit")
    suspend fun commitScripts(@Body body: ScriptImport, @Tag identity: IdentityTag): ImportResult

    @POST("/api/v1/scripts/spoken/preview")
    suspend fun spokenPreview(@Body body: SpokenRequest, @Tag identity: IdentityTag): SpokenPreview

    @POST("/api/v1/scripts/spoken/apply")
    suspend fun spokenApply(@Body body: SpokenApply, @Tag identity: IdentityTag): SpokenReceipt

    @PATCH("/api/v1/scripts/{id}")
    suspend fun updateScript(@retrofit2.http.Path("id") id: Int, @Body body: Map<String, String>): ScriptOut

    @DELETE("/api/v1/scripts/{id}")
    suspend fun deleteScript(@retrofit2.http.Path("id") id: Int)

    @POST("/api/v1/live/tasks")
    suspend fun createTask(@Body body: LiveTaskCreate, @Tag tag: IdentityTag? = null): LiveTaskOut

    @GET("/api/v1/live/tasks")
    suspend fun listTasks(@Tag tag: IdentityTag? = null): List<LiveTaskOut>

    @PATCH("/api/v1/live/tasks/{id}")
    suspend fun updateTask(
        @retrofit2.http.Path("id") id: Int,
        @Body body: LiveTaskUpdate,
        @Tag tag: IdentityTag? = null,
    ): LiveTaskOut

    @DELETE("/api/v1/live/tasks/{id}")
    suspend fun deleteTask(@retrofit2.http.Path("id") id: Int, @Tag tag: IdentityTag? = null)

    @GET("/api/v1/live/tasks/{id}/stats")
    suspend fun taskStats(@retrofit2.http.Path("id") id: Int, @Tag tag: IdentityTag? = null): TaskStats

    @POST("/api/v1/live/tasks/{id}/collector/start")
    suspend fun startCollector(
        @retrofit2.http.Path("id") id: Int,
        @retrofit2.http.Query("client_token") clientToken: String? = null,
        @Tag tag: IdentityTag? = null,
    ): CollectorActionResponse

    @POST("/api/v1/live/tasks/{id}/collector/stop")
    suspend fun stopCollector(
        @retrofit2.http.Path("id") id: Int,
        @Tag tag: IdentityTag? = null,
    ): CollectorActionResponse

    /** 定向取消某次启动的补偿路由；旧服务端没有此路由会返回 404，不会退化成普通停止误停新采集。 */
    @POST("/api/v1/live/tasks/{id}/collector/cancel-start")
    suspend fun cancelCollectorStart(
        @retrofit2.http.Path("id") id: Int,
        @retrofit2.http.Query("client_token") clientToken: String,
        @Tag tag: IdentityTag? = null,
    ): CollectorActionResponse

    @POST("/api/v1/live/tasks/{id}/speak")
    suspend fun manualSpeak(
        @retrofit2.http.Path("id") id: Int,
        @Body body: ManualSpeakRequest,
        @Tag tag: IdentityTag? = null,
    ): ManualSpeakResult

    @GET("/api/v1/live/tasks/{id}/danmaku")
    suspend fun listDanmaku(
        @retrofit2.http.Path("id") id: Int,
        @Query("limit") limit: Int = 100,
        @Tag tag: IdentityTag? = null,
    ): List<DanmakuEventOut>

    @GET("/api/v1/live/tasks/{id}/playback/metrics")
    suspend fun playbackMetrics(
        @retrofit2.http.Path("id") id: Int,
        @Query("minutes") minutes: Int = 60,
    ): PlaybackMetrics

    @GET("/api/v1/client-errors")
    suspend fun listClientErrors(
        @Query("task_id") taskId: Int,
        @Query("limit") limit: Int = 30,
    ): List<ClientErrorOut>

    @GET("/api/v1/live/tasks/{id}/logs")
    suspend fun listBroadcastLogs(
        @retrofit2.http.Path("id") id: Int,
        @Query("limit") limit: Int = 100,
    ): List<BroadcastLogOut>

    @POST("/api/v1/live/tasks/{id}/start")
    suspend fun startTask(
        @retrofit2.http.Path("id") id: Int,
        @Tag tag: IdentityTag? = null,
        @Query("wait_for_live") waitForLive: Boolean = false,
    ): LiveTaskOut

    @POST("/api/v1/live/tasks/{id}/stop")
    suspend fun stopTask(@retrofit2.http.Path("id") id: Int, @Tag tag: IdentityTag? = null): LiveTaskOut

    @POST("/api/v1/live/tasks/{id}/pause")
    suspend fun pauseTask(@retrofit2.http.Path("id") id: Int, @Tag tag: IdentityTag? = null): LiveTaskOut

    @POST("/api/v1/live/tasks/{id}/resume")
    suspend fun resumeTask(@retrofit2.http.Path("id") id: Int, @Tag tag: IdentityTag? = null): LiveTaskOut

    @POST("/api/v1/live/tasks/{id}/messages")
    suspend fun uploadMessages(@retrofit2.http.Path("id") id: Int, @Body body: DanmakuBatch, @Tag tag: IdentityTag? = null)

    @POST("/api/v1/ai/live-copy/generate")
    suspend fun generate(@Body body: GenerateRequest): GenerateResponse

    @GET("/api/v1/tts/revision")
    suspend fun audioRevision(@Tag tag: IdentityTag): Map<String, String>

    @POST("/api/v1/audio/synthesize")
    suspend fun synthesize(@Query("text") text: String, @Query("voice_id") voiceId: Int?, @Tag tag: IdentityTag? = null): SynthesizeResponse

    /** 本地首帧开始播放回报（与已下发、已播完严格区分，不代表观众已听到）。 */
    @POST("/api/v1/live/tasks/{id}/first-frame")
    suspend fun reportFirstFrame(
        @retrofit2.http.Path("id") id: Int,
        @Query("cmd_id") cmdId: String,
        @Query("latency_ms") latencyMs: Long,
        @Tag tag: IdentityTag? = null,
    ): retrofit2.Response<okhttp3.ResponseBody>

    /** 本地播放完成回报。404 表示这条 cmd 已经不在待播列表里，属正常情况。 */
    @POST("/api/v1/live/tasks/{id}/played")
    suspend fun reportPlayed(
        @retrofit2.http.Path("id") id: Int,
        @Query("cmd_id") cmdId: String,
        @Query("latency_ms") latencyMs: Long,
        @Tag tag: IdentityTag? = null,
    ): retrofit2.Response<okhttp3.ResponseBody>

    @POST("/api/v1/live/tasks/{id}/client-error")
    suspend fun reportTaskError(
        @retrofit2.http.Path("id") id: Int,
        @Body body: ClientErrorIn,
        @Tag tag: IdentityTag? = null,
    ): retrofit2.Response<okhttp3.ResponseBody>

    @POST("/api/v1/client-errors")
    suspend fun reportError(@Body body: ClientErrorIn, @Tag tag: IdentityTag? = null): retrofit2.Response<okhttp3.ResponseBody>

    @POST("/api/v1/live/tasks/{id}/skip")
    suspend fun skipTask(@retrofit2.http.Path("id") id: Int, @Tag tag: IdentityTag? = null): retrofit2.Response<okhttp3.ResponseBody>
}
