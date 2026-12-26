package app.liora.selfhost.live

import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.core.content.ContextCompat
import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.danmaku.DanmakuSource
import app.liora.selfhost.danmaku.DanmakuSourceFactory
import app.liora.selfhost.danmaku.impl.ManualDanmakuSource
import app.liora.selfhost.floating.FloatingWindowService
import app.liora.selfhost.floating.OverlayLaunchGate
import app.liora.selfhost.floating.OverlayOpenDecision
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.DanmakuItem
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.ServerCommand
import app.liora.selfhost.network.toUserMessage
import app.liora.selfhost.player.AudioPlayerService
import app.liora.selfhost.player.PlaybackControl
import app.liora.selfhost.player.PlaybackReporter
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.retryWhen
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.io.IOException
import java.net.SocketTimeoutException
import javax.inject.Inject
import javax.inject.Singleton

/** 本机接入失败（登录失效、身份切换、前台播放服务起不来）时携带可直接展示的中文原因。 */
class LiveAttachFailure(val reason: String) : Exception(reason)

/**
 * LiveManager：直播会话总控。
 *
 * 关键边界：
 * - 本地状态只认服务端有效 /stats 快照校准，WS 的 PAUSE/RESUME 不直接解锁出声；
 * - 暂停目标写入可重放 PlaybackControl，播放服务随时可见；
 * - SKIP 的唯一本地停播路径是 WS SKIP / STOP_AUDIO，HTTP skip 只做反馈与刷新；
 * - 终态清理幂等，报告停止保留泛化原因并延迟补取一次自动停止原因。
 */
@Singleton
class LiveManager @Inject constructor(
    private val queue: AudioQueue,
    private val wsClient: CommandWsClient,
    private val uploader: DanmakuUploader,
    private val sources: DanmakuSourceFactory,
    private val api: AiliveApi,
    private val control: PlaybackControl,
    private val reporter: PlaybackReporter,
    private val tokenStore: TokenStore,
    private val collectorCoordinator: CollectorCoordinator,
    private val interruption: PlaybackInterruption,
    @ApplicationContext private val context: Context,
) {
    private val stateStore = LiveSessionStore()
    private val overlayLaunch = OverlayLaunchGate()
    val session: StateFlow<LiveSession> get() = stateStore.session
    val queueSize: StateFlow<Int> = queue.size
    val playbackState = control.state
    val collectorStates = collectorCoordinator.states

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    internal val prepared = PreparedBroadcast(
        scope = scope,
        currentEpoch = { tokenStore.snapshot().let { if (it.token.isNullOrBlank()) null else it.identityEpoch } },
        hasLocalSession = { overlayStop != null || session.value.key?.let(stateStore::isActive) == true },
        lookup = { key -> api.listTasks(IdentityTag(key.identityEpoch)).firstOrNull { it.id == key.taskId } },
        start = { task, epoch, wait -> collectorCoordinator.startTask(task, epoch, waitForLive = wait).getOrThrow() },
        attach = { task, key -> attachLocal(task, key.identityEpoch, key).getOrThrow() },
    )

    /** Window launch is independent of audio: authorization and service delivery can never call press(). */
    internal fun openPreparedOverlay(key: ReadyKey): OverlayOpenDecision {
        if (prepared.state.value?.key != key) return OverlayOpenDecision.IGNORE
        if (!runCatching { Settings.canDrawOverlays(context) }.getOrDefault(false)) {
            prepared.update(key) { it.copy(visible = false, opening = false, message = "未开启悬浮窗权限。可以授权，或在本页手动开始播报。") }
            return OverlayOpenDecision.NEED_PERMISSION
        }
        if (!prepared.beginOverlay(key)) return OverlayOpenDecision.IGNORE
        val sent = runCatching { context.startService(FloatingWindowService.intentForPrepared(context, key)) != null }.getOrDefault(false)
        if (!sent) {
            prepared.update(key) { it.copy(opening = false, visible = false, message = "悬浮窗未打开。可重试，或在本页手动开始。") }
            return OverlayOpenDecision.FAILED
        }
        return OverlayOpenDecision.START
    }

    private var wsJob: Job? = null
    private var statsJob: Job? = null
    private var freshnessJob: Job? = null
    private var sourceJob: Job? = null
    private var finalReasonJob: Job? = null
    private var source: DanmakuSource? = null
    private var statsSignal: Channel<Unit>? = null
    private var cleanedKey: SessionKey? = null
    private var statsUnhealthySince: Long? = null
    private var collectorEnsuredForKey: SessionKey? = null
    private var collectorReconcileJob: Job? = null
    private val pendingCancelJobs = mutableMapOf<Int, Job>()
    private var restorePendingJob: Job? = null
    private var sourceConfigVersion = 0L
    private var activeTask: LiveTaskOut? = null

    init {
        scope.launch {
            tokenStore.gate.retryWhen { cause, _ ->
                if (cause is CancellationException) throw cause
                prepared.invalidate()
                delay(1_000)
                true
            }.collect { (epoch, loggedIn) ->
                prepared.state.value?.key?.let { if (!loggedIn || epoch != it.identityEpoch) prepared.invalidate() }
            }
        }
        scope.launch {
            collectorCoordinator.states.collect { states ->
                // 待取消的旧启动令牌必须能脱离播放会话处理：结束播报/离开页面后网络恢复也要继续按令牌补取消。
                states.forEach { (taskId, state) ->
                    if (state.pendingCancelTokens.isNotEmpty() && !state.pendingCancelAuthPaused) {
                        ensurePendingCancelDrain(taskId, state.identityEpoch)
                    }
                }
                val key = stateStore.session.value.key ?: return@collect
                if (!stateStore.isActive(key)) return@collect
                val state = states[key.taskId] ?: return@collect
                if (state.pendingCancelTokens.isNotEmpty() && !state.pendingCancelAuthPaused && collectorReconcileJob?.isActive != true) {
                    // 直接手点启动等不在原协调任务里的迟到补偿失败，也要触发按令牌补取消与后续状态收敛。
                    scheduleCollectorReconcile(key)
                }
            }
        }
    }

    /** 独立于播放会话的待取消令牌清理循环：断网/5xx 时每 3 秒重试，404 明确降级或全部确认后退出。 */
    private fun ensurePendingCancelDrain(taskId: Int, epoch: Long) {
        val initial = collectorCoordinator.stateOf(taskId)
        if (initial == null || initial.pendingCancelAuthPaused) return
        if (pendingCancelJobs[taskId]?.isActive == true) return
        var jobRef: Job? = null
        jobRef = scope.launch {
            try {
                while (isActive) {
                    try {
                        val state = collectorCoordinator.stateOf(taskId) ?: break
                        if (state.pendingCancelTokens.isEmpty() || state.pendingCancelAuthPaused) break
                        val currentEpoch = try {
                            tokenStore.snapshot().identityEpoch
                        } catch (c: CancellationException) {
                            throw c
                        } catch (t: Throwable) {
                            null
                        }
                        if (currentEpoch == null) {
                            // 身份存储暂时读取失败：不发送任何取消请求，也不退出，退避后重试等待恢复。
                            delay(3000)
                            continue
                        }
                        if (epoch != 0L && epoch != currentEpoch) break
                        if (state.identityEpoch != 0L && state.identityEpoch != currentEpoch) break
                        val cleared = try {
                            collectorCoordinator.retryPendingStartCancels(taskId, currentEpoch)
                        } catch (c: CancellationException) {
                            throw c
                        } catch (t: Throwable) {
                            false
                        }
                        val latest = collectorCoordinator.stateOf(taskId)
                        val key = stateStore.session.value.key
                        if (key != null && key.taskId == taskId && stateStore.isCurrent(key)) {
                            val latestError = latest?.lastError
                            when {
                                latest?.pendingCancelAuthPaused == true -> stateStore.update(key) {
                                    it.copy(collectorError = latestError ?: "登录已失效，请重新登录")
                                }
                                cleared && latestError?.contains("不支持按令牌取消") == true -> stateStore.update(key) {
                                    it.copy(collectorError = latestError)
                                }
                                cleared && stateStore.session.value.collectorError == "正在取消未确认的旧采集启动，请稍候" ->
                                    stateStore.update(key) { it.copy(collectorError = null) }
                            }
                        }
                        if (latest?.pendingCancelAuthPaused == true) break
                        if (cleared && latest?.pendingCancelTokens.isNullOrEmpty()) break
                        if (!cleared) delay(3000)
                    } catch (c: CancellationException) {
                        throw c
                    } catch (t: Throwable) {
                        // 任何暂时异常都不得让清理循环退出；退避后按原队列继续。
                        delay(3000)
                    }
                }
            } finally {
                if (pendingCancelJobs[taskId] === jobRef) pendingCancelJobs.remove(taskId)
                val latest = collectorCoordinator.stateOf(taskId)
                if (scope.isActive && latest != null && latest.pendingCancelTokens.isNotEmpty() && !latest.pendingCancelAuthPaused) {
                    val currentEpoch = runCatching { tokenStore.snapshot().identityEpoch }.getOrNull()
                    if (currentEpoch == null || latest.identityEpoch == 0L || latest.identityEpoch == currentEpoch) {
                        ensurePendingCancelDrain(taskId, latest.identityEpoch)
                    }
                }
            }
        }
        pendingCancelJobs[taskId] = jobRef
    }

    suspend fun start(task: LiveTaskOut): Result<Unit> = attach(task)

    /** 附着到已在运行的任务，不重复开播，也不自动打开悬浮窗。 */
    suspend fun attach(task: LiveTaskOut, expectedEpoch: Long? = null): Result<Unit> {
        prepared.invalidate()
        return attachLocal(task, expectedEpoch, readyKey = null)
    }

    private suspend fun attachLocal(task: LiveTaskOut, expectedEpoch: Long?, readyKey: ReadyKey?): Result<Unit> {
        val snapshot = tokenStore.snapshot()
        if (readyKey != null && prepared.state.value?.key != readyKey)
            return Result.failure(LiveAttachFailure("本次准备已失效，请回首页重新开播"))
        if (expectedEpoch != null && snapshot.identityEpoch != expectedEpoch) {
            return Result.failure(LiveAttachFailure("登录身份已切换，请重新登录后再接入"))
        }
        val existing = stateStore.session.value
        if (existing.key != null && stateStore.isActive(existing.key)) {
            if (existing.taskId == task.id) return Result.success(Unit)
            localTerminateCurrent(TerminalReason.Detached)
        }
        val token = snapshot.token
        if (token.isNullOrBlank()) {
            stateStore.updateCurrent { it.copy(lastError = "登录已失效，请重新登录") }
            return Result.failure(LiveAttachFailure("登录已失效，请重新登录"))
        }
        val configured = CollectorReconcilePolicy.resolveSource(
            task.schedule_config.danmaku_source, task.effectiveDanmakuSource,
        )
        val key = stateStore.beginSession(
            SessionSpec(
                identityEpoch = snapshot.identityEpoch,
                taskId = task.id,
                taskName = task.name,
                roomId = task.room_id.toString(),
                anchorVoiceId = task.anchor_voice_id,
                assistantVoiceId = task.assistant_voice_id,
                configuredSource = configured,
            )
        )
        cleanedKey = null
        statsUnhealthySince = null
        collectorEnsuredForKey = null
        sourceConfigVersion++
        collectorReconcileJob?.cancel()
        collectorReconcileJob = null
        activeTask = task
        collectorCoordinator.onSessionAttached(snapshot.identityEpoch)
        queue.resetSession()
        control.begin(key)

        runCatching {
            ContextCompat.startForegroundService(context, Intent(context, AudioPlayerService::class.java))
        }.onFailure {
            val transition = stateStore.terminate(key, TerminalReason.PlayerUnavailable)
            if (transition.cleanupOwner) cleanupSession(key, transition.reason)
            return Result.failure(LiveAttachFailure("无法启动本机播放，请检查权限后重试"))
        }
        stateStore.setPlayerReady(key, true)
        interruption.rememberAttached(key, snapshot)

        val uploadGeneration = uploader.startLoop(task.id)
        val newSource = sources.create()
        source = newSource
        if (configured.isBlank()) {
            stateStore.update(key) { it.copy(danmakuSource = newSource.name) }
        }
        sourceJob = scope.launch {
            try {
                newSource.start(stateStore.session.value.roomId)
            } catch (c: CancellationException) {
                throw c
            } catch (t: Throwable) {
                if (stateStore.isCurrent(key)) {
                    collectorCoordinator.reportLocalMount(
                        key.taskId, mounted = false, error = "弹幕源启动失败", expectedEpoch = key.identityEpoch,
                    )
                    stateStore.update(key) { s -> s.copy(collectorError = CollectorErrorText.map("弹幕源启动失败")) }
                }
            }
            newSource.events().collect { event ->
                if (stateStore.isCurrent(key)) uploader.enqueue(uploadGeneration, event)
            }
        }

        val endpoint = SessionEndpoint(snapshot.identityEpoch, snapshot.root, token)
        val signal = Channel<Unit>(Channel.CONFLATED)
        statsSignal = signal
        wsJob = scope.launch {
            runCatching {
                wsClient.connect(key, endpoint, role = "monitor").collect { event -> handleWsEvent(key, event) }
            }.onFailure {
                stateStore.markWs(key, WsState.RECONNECTING)
                stateStore.update(key) { s -> s.copy(wsError = "直播控制连接已断开，正在重连") }
            }
        }
        startStatsLoop(key, signal)
        startFreshnessLoop(key)
        // 首次快照立即发出，不必等第一个定时周期。
        signal.trySend(Unit)
        // 不等待页面重组，也不随会话阶段变化重开；服务启动前会再验证这个 key。
        return Result.success(Unit)
    }

    private fun startStatsLoop(key: SessionKey, signal: Channel<Unit>) {
        statsJob?.cancel()
        statsJob = scope.launch {
            while (isActive && stateStore.isCurrent(key) && stateStore.session.value.phase != SessionPhase.STOPPED) {
                val ticket = stateStore.issueStats(key) ?: break
                val tag = IdentityTag(key.identityEpoch)
                val result = try {
                    val stats = api.taskStats(key.taskId, tag)
                    val valid = stats.running != null && (!stats.running || stats.paused != null)
                    if (valid) StatsResult.Snapshot(stats) else StatsResult.Invalid
                } catch (c: CancellationException) {
                    throw c
                } catch (t: Throwable) {
                    StatsResult.Failed("获取任务状态失败")
                }
                val transition = stateStore.acceptStats(ticket, result)
                applyTransition(key, transition)
                if (!stateStore.isCurrent(key) || stateStore.session.value.phase == SessionPhase.STOPPED) break
                withTimeoutOrNull(STATS_INTERVAL_MS) { signal.receive() }
            }
        }
    }

    private fun startFreshnessLoop(key: SessionKey) {
        freshnessJob?.cancel()
        statsUnhealthySince = null
        freshnessJob = scope.launch {
            while (isActive && stateStore.isCurrent(key)) {
                delay(1_000)
                val s = stateStore.tickFreshness()
                if (s.key != key || s.phase == SessionPhase.STOPPED) break
                if (s.statsHealth == StatsHealth.FRESH) {
                    statsUnhealthySince = null
                } else if (s.phase != SessionPhase.CONNECTING) {
                    val now = System.currentTimeMillis()
                    val since = statsUnhealthySince ?: now.also { statsUnhealthySince = it }
                    if (now - since >= STATS_UNHEALTHY_MS && s.lastError != STATS_UNHEALTHY_ALARM) {
                        stateStore.update(key) { it.copy(lastError = STATS_UNHEALTHY_ALARM) }
                        control.setPaused(key, true)
                    }
                }
            }
        }
    }

    private suspend fun handleWsEvent(key: SessionKey, event: WsEvent) {
        when (event) {
            is WsEvent.Open -> {
                stateStore.markWs(key, WsState.CONNECTED, event.generation)
                requestStatsRefresh()
            }
            is WsEvent.Disconnected -> {
                val current = stateStore.session.value
                if (event.generation < current.socketGeneration) return
                stateStore.markWs(key, WsState.RECONNECTING, event.generation)
                stateStore.update(key) { it.copy(wsError = "直播控制连接已断开，正在重连") }
                requestStatsRefresh()
            }
            is WsEvent.Message -> {
                val current = stateStore.session.value
                if (event.generation < current.socketGeneration) return
                if (!stateStore.isActive(key)) return
                if (event.command.task_id != 0 && event.command.task_id != key.taskId) return
                handleCommand(key, event.command)
            }
        }
    }

    private fun handleCommand(key: SessionKey, cmd: ServerCommand) {
        val s = stateStore.session.value
        if (s.key != key || !stateStore.isActive(key)) return
        when (cmd.type.uppercase()) {
            "SPEAK" -> {
                // 首次校准完成之前不接话，避免未核对运行状态就出声。
                if (s.phase == SessionPhase.CONNECTING) return
                val spec = SpeakMapper.map(cmd, s.anchorVoiceId, s.assistantVoiceId) ?: return
                // A dispatched opening sentence can arrive before the next stats sample.
                // The server owns this gate; don't drop that sentence on a stale UI hint.
                if (s.waitingForLive) requestStatsRefresh()
                val admission = queue.admit(QueueItem(
                    seq = 0,
                    text = spec.text,
                    role = spec.role,
                    trigger = spec.trigger,
                    priority = spec.priority,
                    voiceId = spec.voiceId,
                    cmdId = spec.cmdId,
                    audioUrl = spec.audioUrl,
                    piece = spec.piece,
                    taskId = spec.taskId,
                    sessionKey = key,
                    identityEpoch = key.identityEpoch,
                    traceId = spec.traceId,
                    protectedLine = spec.protectedLine,
                    audioRevision = spec.audioRevision,
                ))
                admission.drops.forEach { drop ->
                    val item = drop.item
                    val reason = if (drop.reason == "queue_expired") "已过期" else "队列已满"
                    val what = if (item.trigger == "manual") "人工插播" else if (item.protectedLine) "回答" else "普通播报"
                    val notice = "$what$reason，未在本机播放"
                    if (item.protectedLine) stateStore.update(key) { it.copy(controlMessage = notice) }
                    reporter.error(item.taskId, "report", notice, drop.reason, item.cmdId, item.identityEpoch)
                }
            }
            "SKIP" -> {
                queue.clear()
                control.stopCurrent(key)
                stateStore.update(key) { it.copy(controlMessage = "已跳过当前一句") }
            }
            "STOP_AUDIO" -> {
                // 出声权已移交其他设备：立即停本地播放，防止与新设备叠成回声。
                queue.clear()
                control.stopCurrent(key)
            }
            "PAUSE" -> onRemotePauseState(key, paused = true)
            "RESUME" -> onRemotePauseState(key, paused = false)
            "SWITCH_VOICE" -> {
                val role = cmd.payload["role"]?.takeIf { it == "anchor" || it == "assistant" } ?: "anchor"
                stateStore.update(key) { it.copy(currentRole = role) }
            }
            "REPORT" -> handleReport(key, cmd)
            "DANMAKU", "CHAT" -> {
                val fallback = s.configuredSource.ifBlank { s.danmakuSource }
                val item = InteractionPolicy.fromCommand(cmd, System.currentTimeMillis(), fallback) ?: return
                stateStore.update(key) {
                    it.copy(messages = InteractionPolicy.append(it.messages, item), messageCount = it.messageCount + 1)
                }
            }
        }
    }

    private fun onRemotePauseState(key: SessionKey, paused: Boolean) {
        val s = stateStore.session.value
        if (s.key != key || !stateStore.isActive(key)) return
        // CONNECTING 阶段只记刷新信号，由有效 /stats 快照完成解锁。
        if (s.phase == SessionPhase.CONNECTING) {
            requestStatsRefresh()
            return
        }
        val tr = stateStore.acceptRemoteState(key, s.socketGeneration, paused)
        applyTransition(key, tr)
        requestStatsRefresh()
    }

    private fun handleReport(key: SessionKey, cmd: ServerCommand) {
        when (cmd.payload["event"]) {
            "paused" -> onRemotePauseState(key, paused = true)
            "resumed" -> onRemotePauseState(key, paused = false)
            "stopped" -> {
                val payloadReason = cmd.payload["auto_stopped_reason"]?.takeIf { it.isNotBlank() }
                val reason = payloadReason?.let { TerminalReason.AutoStopped(autoStopSafeText(it)) }
                    ?: TerminalReason.ReportStopped
                val tr = stateStore.terminate(key, reason)
                if (tr.cleanupOwner) {
                    cleanupSession(key, tr.reason)
                    if (reason is TerminalReason.ReportStopped) scheduleFinalReasonFetch(key)
                }
            }
        }
    }

    /** REPORT stopped 原因可能滞后写入：1.5 秒后补取一次 /stats 升级终态原因。 */
    private fun scheduleFinalReasonFetch(key: SessionKey) {
        finalReasonJob?.cancel()
        finalReasonJob = scope.launch {
            delay(FINAL_REASON_DELAY_MS)
            if (!stateStore.isCurrent(key)) return@launch
            if (stateStore.session.value.phase != SessionPhase.STOPPED) return@launch
            val raw = runCatching { api.taskStats(key.taskId, IdentityTag(key.identityEpoch)).auto_stopped_reason }.getOrNull()
            if (!raw.isNullOrBlank()) {
                stateStore.upgradeTerminalReason(key, TerminalReason.AutoStopped(autoStopSafeText(raw)))
            }
        }
    }

    private fun applyTransition(key: SessionKey, transition: Transition) {
        if (!stateStore.isCurrent(key)) return
        if (transition.pause) control.setPaused(key, true)
        if (transition.resume) control.setPaused(key, false)
        if (transition.cleanupOwner) {
            cleanupSession(key, transition.terminal ?: stateStore.session.value.terminalReason)
        }
        val now = stateStore.session.value
        if ((now.phase == SessionPhase.LIVE || now.phase == SessionPhase.PAUSED) && now.key == key) {
            activeTask?.takeIf { it.id == key.taskId }?.let(::ensureCollector)
        }
    }

    private fun cleanupSession(key: SessionKey, reason: TerminalReason?) {
        if (cleanedKey == key) return
        cleanedKey = key
        val s = stateStore.session.value
        if (s.key != key) return
        interruption.forgetClosed(key)
        wsJob?.cancel()
        wsJob = null
        sourceJob?.cancel()
        sourceJob = null
        statsJob?.cancel()
        statsJob = null
        freshnessJob?.cancel()
        freshnessJob = null
        finalReasonJob?.cancel()
        finalReasonJob = null
        sourceConfigVersion++
        collectorReconcileJob?.cancel()
        collectorReconcileJob = null
        val previousSource = source
        source = null
        previousSource?.let { old -> scope.launch { runCatching { old.stop() } } }
        uploader.stop()
        queue.clear()
        control.end(key)
        runCatching { context.stopService(Intent(context, AudioPlayerService::class.java)) }
        if (reason != TerminalReason.Detached && reason != TerminalReason.IdentityChanged) {
            collectorCoordinator.markTaskStopped(s.taskId, terminalReasonText(reason), expectedEpoch = key.identityEpoch)
        }
    }

    private fun localTerminateCurrent(reason: TerminalReason) {
        val key = stateStore.session.value.key ?: return
        val tr = stateStore.terminate(key, reason)
        if (tr.cleanupOwner) cleanupSession(key, tr.reason)
    }

    private var overlayStop: SessionKey? = null

    /** Stopping outlives the view/window: local termination removes the overlay before HTTP completes. */
    internal fun endFromOverlay(key: SessionKey) {
        if (overlayStop != null || !stateStore.isActive(key)) return
        overlayStop = key
        scope.launch {
            try {
                stopTask(key.taskId, key.identityEpoch, expectedSession = key).getOrThrow()
            } catch (c: CancellationException) {
                throw c
            } catch (_: Exception) {
                stateStore.update(key) { it.copy(controlError = "服务端未确认结束，请回首页刷新任务状态。") }
                android.widget.Toast.makeText(context, "服务端未确认结束，请回首页刷新任务状态。", android.widget.Toast.LENGTH_LONG).show()
            } finally {
                if (overlayStop == key) overlayStop = null
            }
        }
    }

    /** 停止任务：先本地摘除会话与播报，再调服务端停止；HTTP 失败不自动重开。 */
    suspend fun stopTask(taskId: Int, expectedEpoch: Long? = null, expectedSession: SessionKey? = null): Result<LiveTaskOut> {
        prepared.state.value?.key?.let { if (it.taskId == taskId && (expectedEpoch == null || it.identityEpoch == expectedEpoch)) prepared.invalidate() }
        if (expectedEpoch != null && tokenStore.snapshot().identityEpoch != expectedEpoch) {
            return Result.failure(LiveAttachFailure("登录身份已切换，请重新登录后重试"))
        }
        if (expectedSession != null && !stateStore.isActive(expectedSession)) {
            return Result.failure(LiveAttachFailure("这场播报已结束，未操作其他任务"))
        }
        val current = stateStore.session.value
        val key = current.key
        if (current.taskId == taskId && key != null && stateStore.isActive(key)) {
            localTerminateCurrent(TerminalReason.LocalStop)
        }
        return collectorCoordinator.stopTask(taskId, expectedEpoch)
    }

    suspend fun deleteTask(taskId: Int, expectedEpoch: Long? = null): Result<Unit> {
        prepared.state.value?.key?.let { if (it.taskId == taskId && (expectedEpoch == null || it.identityEpoch == expectedEpoch)) prepared.invalidate() }
        if (expectedEpoch != null && tokenStore.snapshot().identityEpoch != expectedEpoch) {
            return Result.failure(LiveAttachFailure("登录身份已切换，请重新登录后重试"))
        }
        val current = stateStore.session.value
        if (current.taskId == taskId) {
            val key = current.key
            if (key != null) {
                val tr = stateStore.terminate(key, TerminalReason.Deleted)
                if (tr.cleanupOwner) cleanupSession(key, tr.reason)
            }
        }
        return collectorCoordinator.deleteTask(taskId, expectedEpoch)
    }

    fun detachLocal() {
        localTerminateCurrent(TerminalReason.Detached)
    }

    /** 后台采集调用不得让过期排队操作抛异常击穿协程；取消仍原样向上传递。 */
    private suspend fun startCollectorSafely(taskId: Int, expectedEpoch: Long): CollectorActionOutcome =
        try {
            collectorCoordinator.startCollector(taskId, expectedEpoch = expectedEpoch)
        } catch (c: CancellationException) {
            throw c
        } catch (t: Throwable) {
            CollectorActionOutcome.Failed(t.toUserMessage("采集操作失败，请重试"))
        }

    private suspend fun stopCollectorSafely(taskId: Int, expectedEpoch: Long): CollectorActionOutcome =
        try {
            // 后台收敛只按启动令牌定向取消；用户手点断开才走按任务停止（见 DanmakuViewModel -> stopCollector）。
            collectorCoordinator.cancelCollectorInBackground(taskId, expectedEpoch = expectedEpoch)
        } catch (c: CancellationException) {
            throw c
        } catch (t: Throwable) {
            CollectorActionOutcome.Failed(t.toUserMessage("采集操作失败，请重试"))
        }

    private fun isCollectorSource(source: String): Boolean = CollectorReconcilePolicy.isCollectorSource(source)

    private suspend fun epochMatches(key: SessionKey): Boolean =
        runCatching { tokenStore.snapshot().identityEpoch }.getOrNull() == key.identityEpoch

    /**
     * 按“最新来源配置”串行收敛采集状态：等待在途操作结束再按当前配置决定启动或停止，
     * 每次变化都递增版本，旧版本任务不执行过期的停止/启动，避免快速切换来源时误关最终真实采集。
     */
    private fun scheduleCollectorReconcile(key: SessionKey, forceStart: Boolean = false) {
        val version = ++sourceConfigVersion
        collectorReconcileJob = scope.launch {
            while (isActive) {
                if (!stateStore.isCurrent(key) || version != sourceConfigVersion || !epochMatches(key)) return@launch
                val s = stateStore.session.value
                if (s.phase != SessionPhase.LIVE && s.phase != SessionPhase.PAUSED) return@launch
                val wantsCollector = isCollectorSource(s.configuredSource)
                val state = collectorCoordinator.stateOf(key.taskId)
                if (state?.busy == true) {
                    delay(120)
                    continue
                }
                if (!state?.pendingCancelTokens.isNullOrEmpty()) {
                    if (state.pendingCancelAuthPaused) {
                        stateStore.update(key) { it.copy(collectorError = "登录已失效，请重新登录") }
                        return@launch
                    }
                    // 旧启动令牌交给独立清理循环持续按令牌取消（脱离播放会话也能跑）；等待清空/明确降级后再收敛启停。
                    ensurePendingCancelDrain(key.taskId, key.identityEpoch)
                    stateStore.update(key) { it.copy(collectorError = "正在取消未确认的旧采集启动，请稍候") }
                    delay(200)
                    if (version != sourceConfigVersion) return@launch
                    continue
                }
                if (wantsCollector) {
                    if (!CollectorReconcilePolicy.shouldStartCollector(true, state?.startRequested == true, forceStart)) return@launch
                    stateStore.update(key) { it.copy(collectorError = null) }
                    val outcome = startCollectorSafely(key.taskId, key.identityEpoch)
                    if (version != sourceConfigVersion) {
                        // 来源保存已切人工且协调版本已更新：若这笔迟到启动的定向补偿未确认，必须重新唤起检查按令牌补取消。
                        if (!collectorCoordinator.stateOf(key.taskId)?.pendingCancelTokens.isNullOrEmpty() &&
                            stateStore.isCurrent(key) && epochMatches(key)) {
                            scheduleCollectorReconcile(key)
                        }
                        return@launch
                    }
                    if (!stateStore.isCurrent(key) || !epochMatches(key)) return@launch
                    stateStore.update(key) {
                        it.copy(collectorError = (outcome as? CollectorActionOutcome.Failed)?.message)
                    }
                    requestStatsRefresh()
                    return@launch
                } else {
                    if (!CollectorReconcilePolicy.shouldStopCollector(false, state?.startRequested == true, state?.stopUnconfirmed == true)) return@launch
                    val outcome = stopCollectorSafely(key.taskId, key.identityEpoch)
                    if (version != sourceConfigVersion) return@launch
                    if (!stateStore.isCurrent(key) || !epochMatches(key)) return@launch
                    stateStore.update(key) {
                        it.copy(collectorError = (outcome as? CollectorActionOutcome.Failed)?.message)
                    }
                    requestStatsRefresh()
                    return@launch
                }
            }
        }
    }

    /** 按配置确保采集启动：仅在会话已校准后调用；显式 manual / android_manual 永不读平台弹幕。 */
    fun ensureCollector(task: LiveTaskOut) {
        val session = stateStore.session.value
        val key = session.key ?: return
        if (key.taskId != task.id || !stateStore.activeLite(key) || collectorEnsuredForKey == key) return
        val sourceKind = CollectorReconcilePolicy.resolveSource(session.configuredSource, null, session.waitingForLive)
        if (!CollectorReconcilePolicy.shouldMarkEnsuredSource(session.phase, sourceKind)) return
        if (session.configuredSource != sourceKind) {
            // An unset task can inherit the server's real collector. A confirmed waiting
            // snapshot means the server needs that collector before issuing the first SPEAK.
            stateStore.update(key) { it.copy(configuredSource = sourceKind, danmakuSource = sourceKind) }
        }
        collectorEnsuredForKey = key
        scheduleCollectorReconcile(key)
    }

    fun retryCollector(taskId: Int) {
        val key = stateStore.session.value.key ?: return
        if (key.taskId != taskId) return
        if (!stateStore.activeLite(key)) return
        // 用户明确点重试时强制发一次启动；服务端启动幂等，也能纠正停止回包超时导致的本机陈旧状态。
        scheduleCollectorReconcile(key, forceStart = true)
    }

    fun updateConfiguredSource(task: LiveTaskOut) {
        val key = stateStore.session.value.key ?: return
        if (key.taskId != task.id) return
        val effectiveSource = CollectorReconcilePolicy.resolveSource(
            task.schedule_config.danmaku_source, task.effectiveDanmakuSource,
        )
        activeTask = task
        stateStore.update(key) { it.copy(configuredSource = effectiveSource, danmakuSource = effectiveSource.ifBlank { it.danmakuSource }) }
        val state = collectorCoordinator.stateOf(task.id)
        val stoppedGeneration = task.collectorStoppedGeneration
        val localGeneration = state?.serverGeneration
        val stopConfirmedByServer = stoppedGeneration != null &&
            (localGeneration == null || localGeneration <= stoppedGeneration)
        if (stopConfirmedByServer) {
            // 只认服务端明确回执的停止代次；旧服务端无回执或生效来源未变时不推断已停，保留状态交给 reconcile 补停。
            collectorCoordinator.markRemoteStopped(task.id, expectedEpoch = key.identityEpoch)
        }
        val phase = stateStore.session.value.phase
        // 连接中切换来源时不能提前标成「已确保采集」，否则连接完成后 ensureCollector 会被挡住。
        collectorEnsuredForKey = if (CollectorReconcilePolicy.shouldMarkEnsuredSource(phase, effectiveSource)) key else null
        scheduleCollectorReconcile(key)
        requestStatsRefresh()
    }

    internal fun openOverlay(key: SessionKey, automatic: Boolean = false): OverlayOpenDecision {
        val decision = overlayLaunch.request(
            stateStore.session.value,
            key,
            automatic = automatic,
            permissionAllowed = runCatching { Settings.canDrawOverlays(context) }.getOrDefault(false),
        )
        when (decision) {
            OverlayOpenDecision.NEED_PERMISSION ->
                updateOverlay(key, false, "没有悬浮窗权限。播报不受影响，可点「开启悬浮窗权限」授权。")
            OverlayOpenDecision.START -> {
                val started = runCatching {
                    context.startService(FloatingWindowService.intentForSession(context, key)) != null
                }.getOrDefault(false)
                if (!started) {
                    overlayLaunch.takePending(key)
                    updateOverlay(key, false, "系统未能打开悬浮窗。播报不受影响，请回到 Liora 点「悬浮控制」。")
                    return OverlayOpenDecision.FAILED
                }
            }
            else -> Unit
        }
        return decision
    }

    internal fun takeOverlayLaunch(key: SessionKey): Boolean = overlayLaunch.takePending(key)

    internal fun updateOverlay(key: SessionKey, visible: Boolean, error: String? = null) {
        stateStore.update(key) { it.copy(overlayVisible = visible, overlayError = error) }
    }

    internal fun overlayClosed(key: SessionKey) {
        stateStore.update(key) { it.copy(overlayVisible = false) }
    }

    fun pause() = beginControl(ControlAction.PAUSE)
    fun resume() = beginControl(ControlAction.RESUME)
    fun skip() = beginControl(ControlAction.SKIP)

    private fun beginControl(action: ControlAction) {
        val s = stateStore.session.value
        val key = s.key ?: return
        if (!stateStore.isActive(key)) {
            stateStore.update(key) { it.copy(controlError = "当前没有正在进行的直播任务") }
            return
        }
        if (s.controlBusy) {
            stateStore.update(key) { it.copy(controlError = "操作正在进行，请稍候") }
            return
        }
        if (s.wsState != WsState.CONNECTED) {
            stateStore.update(key) { it.copy(controlError = "直播控制连接未就绪，请稍后重试") }
            return
        }
        val precondition = when (action) {
            ControlAction.PAUSE -> if (s.phase == SessionPhase.LIVE) null else "当前状态不能暂停"
            ControlAction.RESUME -> if (s.phase == SessionPhase.PAUSED) null else "当前状态不能继续"
            ControlAction.SKIP -> if (s.phase == SessionPhase.LIVE) null else "当前状态不能跳过"
            ControlAction.COLLECTOR_START -> null
        }
        if (precondition != null) {
            stateStore.update(key) { it.copy(controlError = precondition) }
            return
        }
        val token = stateStore.tryBeginControl(key, action) ?: return
        val tag = IdentityTag(key.identityEpoch)
        scope.launch {
            var result: ControlResult = ControlResult.Failed("操作失败，请稍后重试")
            var autoStopHint: String? = null
            try {
                result = when (action) {
                    ControlAction.PAUSE -> {
                        api.pauseTask(key.taskId, tag)
                        ControlResult.Success(remotePaused = true, message = "已暂停播报")
                    }
                    ControlAction.RESUME -> {
                        api.resumeTask(key.taskId, tag)
                        ControlResult.Success(remotePaused = false, message = "已继续播报")
                    }
                    ControlAction.SKIP -> {
                        val resp = api.skipTask(key.taskId, tag)
                        val body = if (resp.isSuccessful) resp.body()?.string() else resp.errorBody()?.string()
                        when (val outcome = SkipPolicy.parse(resp.code(), body)) {
                            is SkipOutcome.Delivered -> ControlResult.Success(message = outcome.text)
                            SkipOutcome.TaskNotStarted -> ControlResult.Failed(outcome.text)
                            is SkipOutcome.AutoStopped -> {
                                autoStopHint = outcome.safeText
                                ControlResult.Success(message = outcome.text)
                            }
                            is SkipOutcome.NotConfirmed -> ControlResult.Failed(outcome.text)
                            is SkipOutcome.Error -> ControlResult.Failed(outcome.text)
                        }
                    }
                    ControlAction.COLLECTOR_START -> ControlResult.Failed("采集启动请使用采集入口")
                }
            } catch (c: CancellationException) {
                throw c
            } catch (t: Throwable) {
                result = classifyControlFailure(action, t)
            }
            if (!stateStore.owns(token)) return@launch
            val tr = stateStore.completeControl(token, result)
            applyTransition(key, tr)
            val fin = stateStore.finishControl(token)
            if (fin.requestRefresh) requestStatsRefresh()
            if (autoStopHint != null) {
                finalReasonJob?.cancel()
                finalReasonJob = scope.launch {
                    delay(500)
                    scheduleFinalReasonFetch(key)
                }
            }
        }
    }

    private fun classifyControlFailure(action: ControlAction, t: Throwable): ControlResult {
        val label = when (action) {
            ControlAction.PAUSE -> "暂停"
            ControlAction.RESUME -> "继续"
            ControlAction.SKIP -> "跳过"
            ControlAction.COLLECTOR_START -> "采集"
        }
        return if (t is SocketTimeoutException || t is IOException) {
            ControlResult.Unknown(
                if (action == ControlAction.SKIP) "跳过指令未确认送达" else "${label}操作结果未确认，正在核对任务状态"
            )
        } else {
            ControlResult.Failed(t.toUserMessage("${label}失败，请稍后重试"))
        }
    }

    fun requestStatsRefresh() {
        statsSignal?.trySend(Unit)
    }

    /** 换服务器地址或退出登录时：终止本地会话、摘除播放并清空消息，不保留旧任务；采集待取消队列按旧服务器+账号暂存。 */
    fun onIdentityChanged(identity: AuthSnapshot?) {
        prepared.invalidate()
        restorePendingJob?.cancel()
        restorePendingJob = null
        collectorCoordinator.parkPendingForIdentity(identity)
        val key = stateStore.session.value.key
        if (key != null) {
            val tr = stateStore.terminate(key, TerminalReason.IdentityChanged)
            if (tr.cleanupOwner) cleanupSession(key, tr.reason)
            control.end(key)
        }
        queue.resetSession()
        stateStore.resetForIdentity()
        sourceConfigVersion++
        collectorReconcileJob?.cancel()
        collectorReconcileJob = null
        collectorEnsuredForKey = null
        collectorCoordinator.resetForIdentity()
        statsSignal?.close()
        statsSignal = null
    }

    /**
     * 登录成功（新令牌已落盘）后调用：按本次保存返回的身份快照（服务器、账号、代次、令牌）核对当前仍一致后，
     * 恢复同一服务器同一账号暂存的待取消队列并重启清理；身份快照暂时读失败时在后台退避重试，不阻塞登录成功。
     */
    fun restoreCollectorPendingAfterLogin(expected: AuthSnapshot) {
        restorePendingJob?.cancel()
        restorePendingJob = scope.launch {
            while (isActive) {
                val now = try {
                    tokenStore.snapshot()
                } catch (c: CancellationException) {
                    throw c
                } catch (t: Throwable) {
                    null
                }
                if (now == null) {
                    delay(1000)
                    continue
                }
                if (now.identityEpoch != expected.identityEpoch || now.root != expected.root ||
                    now.phone != expected.phone || now.token != expected.token
                ) return@launch
                collectorCoordinator.restoreParkedPending(now.root, expected.phone.orEmpty(), expected.identityEpoch)
                return@launch
            }
        }
    }

    fun submitDanmaku(msgId: String, nickname: String, content: String, msgType: String = "chat") {
        if (source?.name == "manual") {
            (source as? ManualDanmakuSource)?.submit(
                DanmakuItem(
                    msg_id = msgId, msg_type = msgType, nickname = nickname, content = content,
                    ts = System.currentTimeMillis() / 1000.0,
                )
            )
        }
    }

    fun manualTrigger(text: String) {
        val s = stateStore.session.value
        val key = s.key ?: return
        if (text.isBlank()) return
        scope.launch { wsClient.sendManualTrigger(key.taskId, text) }
    }

    /** 人工插播即便在暂停时也通过 WS 送达服务端，不绕过服务端队列状态。 */
    fun sendManualTrigger(text: String) = manualTrigger(text)

    @Suppress("unused")
    private suspend fun collectSourceEvents(flow: Flow<Any>) = Unit

    companion object {
        const val STATS_INTERVAL_MS = 3_000L
        const val STATS_UNHEALTHY_MS = 8_000L
        const val STATS_UNHEALTHY_ALARM = "任务状态连续 8 秒未刷新，已暂停播报，正在重试"
        const val FINAL_REASON_DELAY_MS = 1_500L
        const val INTERACTION_LIMIT = InteractionPolicy.MAX_ITEMS
    }
}

private fun LiveSessionStore.activeLite(key: SessionKey): Boolean = isActive(key)

fun terminalReasonText(reason: TerminalReason?): String = when (reason) {
    null -> ""
    TerminalReason.LocalStop -> "已在本机停止任务"
    TerminalReason.Detached -> "已退出任务监控，服务端任务未停止"
    TerminalReason.Deleted -> "任务已删除"
    TerminalReason.ServerStopped -> "服务端任务已停止"
    TerminalReason.ReportStopped -> "服务端已停止任务"
    TerminalReason.TaskUnavailable -> "任务已不存在或已结束"
    TerminalReason.IdentityChanged -> "登录身份已变化，任务监控已结束"
    TerminalReason.PlayerUnavailable -> "播放服务启动失败，任务监控已结束"
    is TerminalReason.AutoStopped -> reason.safeText
}
