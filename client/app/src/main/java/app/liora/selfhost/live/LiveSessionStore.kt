package app.liora.selfhost.live

import app.liora.selfhost.network.TaskStats
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

data class SessionKey(
    val identityEpoch: Long,
    val epoch: Long,
    val taskId: Int,
)

enum class SessionPhase { IDLE, CONNECTING, LIVE, PAUSED, STOPPED }

enum class WsState { IDLE, CONNECTING, CONNECTED, RECONNECTING }

enum class ControlAction { PAUSE, RESUME, SKIP, COLLECTOR_START }

enum class StatsHealth { NEVER, FRESH, FAILED, STALE }

data class ControlToken(
    val key: SessionKey,
    val opId: Long,
    val action: ControlAction,
    val revisionAtBegin: Long,
)

data class StatsTicket(
    val key: SessionKey,
    val sampleSeq: Long,
    val revision: Long,
    val controlSeq: Long,
    val collectorRevision: Long,
    val issuedAtMs: Long,
)

sealed interface TerminalReason {
    data object LocalStop : TerminalReason
    data object Detached : TerminalReason
    data object Deleted : TerminalReason
    data object ServerStopped : TerminalReason
    data object ReportStopped : TerminalReason
    data object TaskUnavailable : TerminalReason
    data object IdentityChanged : TerminalReason
    data object PlayerUnavailable : TerminalReason
    data class AutoStopped(val safeText: String) : TerminalReason
}

sealed interface ControlResult {
    data class Success(
        val remotePaused: Boolean? = null,
        val message: String? = null,
    ) : ControlResult

    data class Failed(val message: String) : ControlResult
    data class Unknown(val message: String = "操作结果未确认，正在核对任务状态") : ControlResult
}

sealed interface StatsResult {
    data class Snapshot(val stats: TaskStats) : StatsResult
    data class Failed(val message: String = "获取任务状态失败") : StatsResult
    data object Invalid : StatsResult
}

data class Transition(
    val pause: Boolean = false,
    val resume: Boolean = false,
    val requestRefresh: Boolean = false,
    val cleanupOwner: Boolean = false,
    val terminal: TerminalReason? = null,
)

data class TerminalTransition(
    val accepted: Boolean,
    val cleanupOwner: Boolean,
    val reason: TerminalReason? = null,
)

data class SessionSpec(
    val identityEpoch: Long,
    val taskId: Int,
    val taskName: String = "",
    val roomId: String = "",
    val anchorVoiceId: Int? = null,
    val assistantVoiceId: Int? = null,
    val configuredSource: String = "",
)

data class Interaction(
    val cmdId: String,
    val type: String,
    val nickname: String,
    val content: String,
    val source: String?,
    val receivedAtMs: Long,
)

/** 当前直播会话状态；对外保留旧字段（taskId/status/currentRole/lastError）供页面渐进迁移。 */
data class LiveSession(
    val key: SessionKey? = null,
    val phase: SessionPhase = SessionPhase.IDLE,
    val taskId: Int = -1,
    val roomId: String = "",
    val status: String = "idle",
    val currentRole: String = "anchor",
    val anchorVoiceId: Int? = null,
    val assistantVoiceId: Int? = null,
    val danmakuSource: String = "",
    val lastError: String? = null,
    val taskName: String = "",
    val configuredSource: String = "",
    val wsState: WsState = WsState.IDLE,
    val socketGeneration: Long = 0,
    val wsError: String? = null,
    val controlBusy: Boolean = false,
    val controlError: String? = null,
    val controlMessage: String? = null,
    val stateRevision: Long = 0,
    val controlSeq: Long = 0,
    val lastStats: TaskStats? = null,
    val statsFreshAtMs: Long = 0,
    val statsHealth: StatsHealth = StatsHealth.NEVER,
    val notRunningCount: Int = 0,
    val collectorRevision: Long = 0,
    val collectorError: String? = null,
    val messages: List<Interaction> = emptyList(),
    val messageCount: Long = 0,
    val startedAtElapsedMs: Long = 0,
    val terminalReason: TerminalReason? = null,
    val terminalSinceMs: Long = 0,
    val overlayVisible: Boolean = false,
    val overlayError: String? = null,
    val playerReady: Boolean = false,
) {
    val waitingForLive: Boolean
        get() = lastStats?.waiting_for_live == true && (phase == SessionPhase.LIVE || phase == SessionPhase.PAUSED)

    fun canInterject(owner: SessionKey): Boolean =
        key == owner && taskId == owner.taskId && canSkipCurrent &&
            statsHealth == StatsHealth.FRESH && lastStats?.running == true && lastStats.paused == false

    val canSkipCurrent: Boolean
        get() = phase == SessionPhase.LIVE && wsState == WsState.CONNECTED && !controlBusy && !waitingForLive
}

/**
 * 进程内唯一会话状态机：所有读改写经同一个短锁完成，锁内不执行网络、协程等待或服务启停。
 * 时间统一由构造参数 [nowMs] 注入单调毫秒，便于纯 JVM 测试。
 */
class LiveSessionStore(private val nowMs: () -> Long = { System.currentTimeMillis() }) {
    private val lock = Any()
    private val _session = MutableStateFlow(LiveSession())
    val session: StateFlow<LiveSession> = _session

    private var epochSeq = 0L
    private var opSeq = 0L
    private var sampleSeq = 0L
    private var lastAcceptedSampleSeq = 0L
    private var lastIssuedSampleSeq = 0L
    private val activeTokens = HashMap<SessionKey, ControlToken>()

    fun beginSession(spec: SessionSpec): SessionKey = synchronized(lock) {
        epochSeq += 1
        val key = SessionKey(spec.identityEpoch, epochSeq, spec.taskId)
        activeTokens.clear()
        lastAcceptedSampleSeq = 0L
        lastIssuedSampleSeq = 0L
        val now = nowMs()
        _session.value = LiveSession(
            key = key,
            phase = SessionPhase.CONNECTING,
            taskId = spec.taskId,
            roomId = spec.roomId,
            status = "connecting",
            anchorVoiceId = spec.anchorVoiceId,
            assistantVoiceId = spec.assistantVoiceId,
            danmakuSource = spec.configuredSource,
            taskName = spec.taskName,
            configuredSource = spec.configuredSource,
            wsState = WsState.CONNECTING,
            statsHealth = StatsHealth.NEVER,
            startedAtElapsedMs = now,
        )
        key
    }

    fun isCurrent(key: SessionKey): Boolean = synchronized(lock) { _session.value.key == key }

    fun isActive(key: SessionKey): Boolean = synchronized(lock) {
        val s = _session.value
        s.key == key && (s.phase == SessionPhase.CONNECTING || s.phase == SessionPhase.LIVE || s.phase == SessionPhase.PAUSED)
    }

    fun owns(token: ControlToken): Boolean = synchronized(lock) {
        activeTokens[token.key]?.opId == token.opId && isActiveLocked(token.key)
    }

    private fun isActiveLocked(key: SessionKey): Boolean {
        val s = _session.value
        return s.key == key && (s.phase == SessionPhase.CONNECTING || s.phase == SessionPhase.LIVE || s.phase == SessionPhase.PAUSED)
    }

    fun tryBeginControl(key: SessionKey, action: ControlAction): ControlToken? = synchronized(lock) {
        val s = _session.value
        if (s.key != key || !isActiveLocked(key)) return null
        if (activeTokens.containsKey(key)) return null
        val allowed = when (action) {
            ControlAction.PAUSE -> s.phase == SessionPhase.LIVE
            ControlAction.RESUME -> s.phase == SessionPhase.PAUSED
            ControlAction.SKIP -> s.phase == SessionPhase.LIVE && !s.waitingForLive
            ControlAction.COLLECTOR_START -> s.phase == SessionPhase.LIVE || s.phase == SessionPhase.PAUSED
        }
        if (!allowed) return null
        opSeq += 1
        val token = ControlToken(key, opSeq, action, s.stateRevision)
        activeTokens[key] = token
        _session.value = s.copy(
            controlBusy = true,
            controlSeq = s.controlSeq + 1,
            controlError = null,
            controlMessage = null,
        )
        token
    }

    fun completeControl(token: ControlToken, result: ControlResult): Transition = synchronized(lock) {
        val s = _session.value
        if (activeTokens[token.key]?.opId != token.opId || !isActiveLocked(token.key)) {
            return Transition()
        }
        when (result) {
            is ControlResult.Success -> {
                var next = s.copy(controlError = null, controlMessage = result.message)
                val remoteChanged = s.stateRevision != token.revisionAtBegin
                val wantedPaused = result.remotePaused
                if (!remoteChanged && wantedPaused != null && token.action in setOf(ControlAction.PAUSE, ControlAction.RESUME)) {
                    next = when {
                        wantedPaused -> next.copy(phase = SessionPhase.PAUSED, status = "paused")
                        else -> next.copy(phase = SessionPhase.LIVE, status = "live")
                    }
                }
                _session.value = next
                Transition(
                    pause = !remoteChanged && wantedPaused == true,
                    resume = !remoteChanged && wantedPaused == false,
                    requestRefresh = true,
                )
            }
            is ControlResult.Failed -> {
                _session.value = s.copy(controlError = result.message)
                Transition(requestRefresh = true)
            }
            is ControlResult.Unknown -> {
                _session.value = s.copy(controlError = result.message)
                Transition(requestRefresh = true)
            }
        }
    }

    fun finishControl(token: ControlToken): Transition = synchronized(lock) {
        val active = activeTokens[token.key]
        if (active?.opId != token.opId) return Transition()
        activeTokens.remove(token.key)
        val s = _session.value
        if (s.key == token.key) {
            _session.value = s.copy(controlBusy = false, controlSeq = s.controlSeq + 1)
        }
        Transition(requestRefresh = true)
    }

    fun issueStats(key: SessionKey): StatsTicket? = synchronized(lock) {
        val s = _session.value
        if (s.key != key || s.phase == SessionPhase.STOPPED) return null
        sampleSeq += 1
        lastIssuedSampleSeq = sampleSeq
        StatsTicket(
            key = key,
            sampleSeq = sampleSeq,
            revision = s.stateRevision,
            controlSeq = s.controlSeq,
            collectorRevision = s.collectorRevision,
            issuedAtMs = nowMs(),
        )
    }

    fun acceptStats(ticket: StatsTicket, result: StatsResult): Transition = synchronized(lock) {
        val s = _session.value
        if (s.key != ticket.key || s.phase == SessionPhase.STOPPED) return Transition()
        if (ticket.sampleSeq <= lastAcceptedSampleSeq) return Transition()
        lastAcceptedSampleSeq = ticket.sampleSeq

        if (ticket.sampleSeq != lastIssuedSampleSeq && ticket.sampleSeq < lastIssuedSampleSeq) {
            return Transition()
        }

        when (result) {
            is StatsResult.Failed, StatsResult.Invalid -> {
                val now = nowMs()
                _session.value = s.copy(
                    statsHealth = StatsHealth.FAILED,
                    notRunningCount = 0,
                )
                return Transition(requestRefresh = false)
            }
            is StatsResult.Snapshot -> Unit
        }
        val stats = (result as StatsResult.Snapshot).stats
        // 采样期间状态修订或控制序号已经推进：废弃其运行状态，只保留新鲜度并请求刷新。
        if (ticket.revision != s.stateRevision || ticket.controlSeq != s.controlSeq) {
            _session.value = s.copy(statsHealth = StatsHealth.FRESH, statsFreshAtMs = nowMs())
            return Transition(requestRefresh = true)
        }
        if (s.controlBusy) {
            // 控制请求在途时不拿采样反推运行状态，但采样确实到达，仍应刷新新鲜度，
            // 避免一个慢控制请求被误报成「任务状态连续 8 秒未刷新」。
            _session.value = s.copy(statsHealth = StatsHealth.FRESH, statsFreshAtMs = nowMs())
            return Transition(requestRefresh = true)
        }
        val running = stats.running ?: run {
            _session.value = s.copy(statsHealth = StatsHealth.FAILED, notRunningCount = 0)
            return Transition()
        }
        if (running && stats.paused == null) {
            _session.value = s.copy(statsHealth = StatsHealth.FAILED, notRunningCount = 0)
            return Transition()
        }

        val now = nowMs()
        val collectorValue = if (ticket.collectorRevision == s.collectorRevision) stats.danmaku_source else s.lastStats?.danmaku_source
        val normalized = stats.copy(danmaku_source = collectorValue)

        val reasonRaw = stats.auto_stopped_reason?.trim().orEmpty()
        if (reasonRaw.isNotEmpty()) {
            return terminateLocked(s, TerminalReason.AutoStopped(autoStopSafeText(reasonRaw)))
        }

        if (!running) {
            val count = s.notRunningCount + 1
            val base = s.copy(
                lastStats = normalized,
                statsFreshAtMs = now,
                statsHealth = StatsHealth.FRESH,
                notRunningCount = count,
            )
            return if (count >= 2) {
                val terminalTransition = terminateLocked(base, TerminalReason.ServerStopped)
                terminalTransition.copy(pause = true)
            } else {
                _session.value = if (base.phase == SessionPhase.CONNECTING) base else base.copy(phase = SessionPhase.PAUSED, status = "paused")
                Transition(pause = true)
            }
        }

        val paused = stats.paused == true
        val calibrated = s.copy(
            lastStats = normalized,
            statsFreshAtMs = now,
            statsHealth = StatsHealth.FRESH,
            notRunningCount = 0,
        )
        if (calibrated.phase == SessionPhase.CONNECTING) {
            // 首次校准必须等 WS 已连接且播放服务就绪；否则暂存有效快照并继续等待。
            if (calibrated.wsState != WsState.CONNECTED || !calibrated.playerReady) {
                _session.value = calibrated
                return Transition(requestRefresh = true)
            }
        }
        _session.value = calibrated.copy(
            phase = if (paused) SessionPhase.PAUSED else SessionPhase.LIVE,
            status = if (paused) "paused" else "live",
        )
        Transition(pause = paused, resume = !paused)
    }


    private fun terminateLocked(s: LiveSession, reason: TerminalReason): Transition {
        val key = s.key ?: return Transition()
        val t = terminateLockedInternal(s, key, reason)
        return Transition(cleanupOwner = t.cleanupOwner, terminal = t.reason, pause = true)
    }

    fun acceptRemoteState(key: SessionKey, socketGeneration: Long, paused: Boolean): Transition = synchronized(lock) {
        val s = _session.value
        if (s.key != key || !isActiveLocked(key)) return Transition()
        if (socketGeneration < s.socketGeneration) return Transition()
        val next = s.copy(
            stateRevision = s.stateRevision + 1,
            phase = if (paused) SessionPhase.PAUSED else SessionPhase.LIVE,
            status = if (paused) "paused" else "live",
            statsHealth = StatsHealth.STALE,
        )
        _session.value = next
        Transition(pause = paused, resume = !paused)
    }

    fun terminate(key: SessionKey, reason: TerminalReason): TerminalTransition = synchronized(lock) {
        val s = _session.value
        if (s.key != key) return TerminalTransition(false, false)
        if (s.phase == SessionPhase.STOPPED) {
            val upgraded = maybeUpgrade(s, reason)
            return TerminalTransition(false, false, upgraded)
        }
        terminateLockedInternal(s, key, reason)
    }

    private fun terminateLockedInternal(s: LiveSession, key: SessionKey, reason: TerminalReason): TerminalTransition {
        activeTokens.remove(key)
        val next = s.copy(
            phase = SessionPhase.STOPPED,
            status = "stopped",
            stateRevision = s.stateRevision + 1,
            controlBusy = false,
            controlError = null,
            collectorRevision = s.collectorRevision + 1,
            terminalReason = reason,
            terminalSinceMs = nowMs(),
            notRunningCount = 0,
        )
        _session.value = next
        return TerminalTransition(true, true, reason)
    }

    /** 仅允许把泛化终止原因升级为更具体原因，不能降级或二次清理。 */
    fun upgradeTerminalReason(key: SessionKey, reason: TerminalReason): Boolean = synchronized(lock) {
        val s = _session.value
        if (s.key != key || s.phase != SessionPhase.STOPPED) return false
        maybeUpgrade(s, reason) != null
    }

    private fun maybeUpgrade(s: LiveSession, reason: TerminalReason): TerminalReason? {
        val current = s.terminalReason ?: return null
        if (current == TerminalReason.ReportStopped || current == TerminalReason.ServerStopped) {
            if (reason is TerminalReason.AutoStopped || reason is TerminalReason.Deleted || reason is TerminalReason.LocalStop) {
                _session.value = s.copy(terminalReason = reason, stateRevision = s.stateRevision + 1)
                return reason
            }
        }
        return null
    }

    fun markWs(key: SessionKey, state: WsState, generation: Long = 0): Transition = synchronized(lock) {
        val s = _session.value
        if (s.key != key) return Transition()
        if (generation > 0 && s.socketGeneration > 0 && generation < s.socketGeneration) {
            return Transition()
        }
        val next = s.copy(
            wsState = state,
            socketGeneration = if (generation > 0) maxOf(generation, s.socketGeneration) else s.socketGeneration,
            wsError = when (state) {
                WsState.CONNECTED -> null
                WsState.RECONNECTING -> "直播控制连接已断开，正在重连"
                else -> s.wsError
            },
        )
        _session.value = next
        Transition(requestRefresh = state == WsState.CONNECTED)
    }

    fun setPlayerReady(key: SessionKey, ready: Boolean): Transition = synchronized(lock) {
        val s = _session.value
        if (s.key != key) return Transition()
        _session.value = s.copy(playerReady = ready)
        Transition(requestRefresh = ready)
    }

    fun update(key: SessionKey, block: (LiveSession) -> LiveSession) = synchronized(lock) {
        val s = _session.value
        if (s.key == key) _session.value = block(s)
    }

    fun updateCurrent(block: (LiveSession) -> LiveSession) = synchronized(lock) {
        _session.value = block(_session.value)
    }

    fun bumpCollectorRevision(key: SessionKey): Long = synchronized(lock) {
        val s = _session.value
        if (s.key != key) return s.collectorRevision
        val rev = s.collectorRevision + 1
        _session.value = s.copy(collectorRevision = rev)
        rev
    }

    /** 每秒检查一次：成功快照超过 10 秒未刷新即判 STALE。 */
    fun tickFreshness(): LiveSession = synchronized(lock) {
        val s = _session.value
        if (s.statsHealth == StatsHealth.FRESH && nowMs() - s.statsFreshAtMs > FRESH_WINDOW_MS) {
            _session.value = s.copy(statsHealth = StatsHealth.STALE)
        }
        _session.value
    }

    /** 身份切换：清空全部可打印会话内容与消息，不保留旧任务。 */
    fun resetForIdentity(): LiveSession = synchronized(lock) {
        activeTokens.clear()
        lastAcceptedSampleSeq = 0L
        lastIssuedSampleSeq = 0L
        _session.value = LiveSession()
        _session.value
    }

    fun revokeControl(key: SessionKey) {
        synchronized(lock) {
            if (_session.value.key == key) activeTokens.remove(key)
        }
    }

    companion object {
        const val FRESH_WINDOW_MS = 10_000L
    }
}


internal fun autoStopSafeText(raw: String): String {
    val match = Regex("""连续跳过\s*(\d+)\s*次达到上限\s*(\d+)""").find(raw.trim())
    return if (match != null) {
        "连续跳过 ${match.groupValues[1]} 次达到上限 ${match.groupValues[2]}，任务已自动停止"
    } else {
        "任务已自动停止"
    }
}