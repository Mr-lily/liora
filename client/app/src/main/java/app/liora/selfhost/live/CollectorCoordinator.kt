package app.liora.selfhost.live

import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.CollectorAuthSource
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.toUserMessage
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import java.util.UUID
import javax.inject.Inject
import javax.inject.Singleton

/**
 * 本地采集协调状态（不含浏览器进程本身）：
 * - mounted 表示本机最近一次显式挂载结果，null 表示未知，不能拿统计里的 alive 代替；
 * - startRequested 表示用户或会话已明确要求采集，用于区分「未采集」与「正在启动」。
 */
data class CollectorState(
    val taskId: Int,
    val identityEpoch: Long = 0,
    val busy: Boolean = false,
    val startRequested: Boolean = false,
    /** 停止请求失败/结果不明时置真：服务端可能仍在采集，切回人工时必须继续补发停止。 */
    val stopUnconfirmed: Boolean = false,
    /** 最近一次本机成功启动对应的服务端令牌与代次；停止/清理时同步清空。 */
    val activeToken: String? = null,
    val serverGeneration: Int? = null,
    /** 启动回包异常/过期且定向补偿未确认时保留的旧启动令牌：必须按令牌补取消，不能按任务误停新采集。 */
    val pendingCancelTokens: Set<String> = emptySet(),
    /** 定向取消遇到 401/403：保留待取消令牌但暂停自动重试，提示重新登录。 */
    val pendingCancelAuthPaused: Boolean = false,
    val mounted: Boolean? = null,
    val finished: Boolean = false,
    val lastError: String? = null,
    val updatedAtMs: Long = 0,
)

sealed interface CollectorActionOutcome {
    data class Success(val message: String) : CollectorActionOutcome
    data class Failed(val message: String) : CollectorActionOutcome
}

/** 采集操作统一入口：同一任务的启动/停止/删除互斥排队，身份切换后旧请求与旧回调一律不得写入新身份状态。 */
@Singleton
class CollectorCoordinator private constructor(
    private val api: AiliveApi,
    private val store: CollectorAuthSource,
) {
    @Inject
    constructor(api: AiliveApi, store: TokenStore) : this(api, store as CollectorAuthSource)

    companion object {
        internal fun forTest(api: AiliveApi, auth: CollectorAuthSource): CollectorCoordinator =
            CollectorCoordinator(api, auth)
    }
    private val _states = MutableStateFlow<Map<Int, CollectorState>>(emptyMap())
    val states: StateFlow<Map<Int, CollectorState>> = _states
    private val locks = HashMap<Int, Mutex>()
    private val stopGenerations = HashMap<Int, Long>()
    private val pendingLedger = CollectorPendingParkLedger()
    private val lockGuard = Any()

    @Volatile
    private var observedEpoch: Long? = null

    private data class EpochContext(val epoch: Long, val tag: IdentityTag?, val stamp: CollectorIdentityStamp)

    private fun mutex(taskId: Int): Mutex = synchronized(lockGuard) {
        locks.getOrPut(taskId) { Mutex() }
    }

    fun stateOf(taskId: Int): CollectorState? = _states.value[taskId]

    /** 新会话建立时绑定当前身份修订号；旧身份迟到的启动/回调不会写进新会话。 */
    fun onSessionAttached(epoch: Long) {
        val current = observedEpoch
        if (current == null || epoch >= current) observedEpoch = epoch
    }

    private fun currentStopGeneration(taskId: Int): Long = synchronized(lockGuard) {
        stopGenerations[taskId] ?: 0L
    }

    private fun bumpStopGeneration(taskId: Int): Long = synchronized(lockGuard) {
        val next = (stopGenerations[taskId] ?: 0L) + 1L
        stopGenerations[taskId] = next
        next
    }

    /** 身份已切换时安静返回 null，不向调用方抛异常；排队中的旧操作拿到锁后直接丢弃。 */
    private suspend fun epochContextOrNull(expectedEpoch: Long? = null): EpochContext? {
        val snap = store.snapshot()
        if (expectedEpoch != null && snap.identityEpoch != expectedEpoch) return null
        observedEpoch = snap.identityEpoch
        val stamp = CollectorIdentityStamp(snap.root, snap.phone, snap.identityEpoch).normalized()
        pendingLedger.rememberIdentity(stamp)
        return EpochContext(snap.identityEpoch, snap.token?.let { IdentityTag(snap.identityEpoch) }, stamp)
    }

    private suspend fun epochTagOrNull(expectedEpoch: Long? = null): Pair<Long, IdentityTag?>? {
        val ctx = epochContextOrNull(expectedEpoch) ?: return null
        return ctx.epoch to ctx.tag
    }

    /** 旧身份在途启动令牌归入其发起时身份的暂存队列；若当前登录身份恰好是同服务器同账号，立即恢复让清理循环取消。 */
    private suspend fun parkInFlightForIdentity(stamp: CollectorIdentityStamp, taskId: Int, token: String) {
        pendingLedger.parkInFlightToken(stamp, taskId, token)
        val current = try {
            store.snapshot()
        } catch (c: CancellationException) {
            throw c
        } catch (t: Throwable) {
            return
        }
        if (current.token.isNullOrBlank()) return
        val currentStamp = CollectorIdentityStamp(current.root, current.phone, current.identityEpoch).normalized()
        if (!currentStamp.isComplete) return
        if (currentStamp.root != stamp.root || currentStamp.phone != stamp.phone) return
        restoreParkedPending(currentStamp.root, currentStamp.phone.orEmpty(), current.identityEpoch)
    }

    private suspend fun verifyEpoch(epoch: Long): Boolean = store.snapshot().identityEpoch == epoch

    private fun update(taskId: Int, expectedEpoch: Long? = null, block: (CollectorState?) -> CollectorState) {
        if (expectedEpoch != null && observedEpoch != expectedEpoch) return
        _states.value = _states.value + (taskId to block(_states.value[taskId]))
    }

    suspend fun startCollector(taskId: Int, expectedEpoch: Long? = null): CollectorActionOutcome {
        val attempt = currentStopGeneration(taskId)
        return mutex(taskId).withLock {
            val ctx = epochContextOrNull(expectedEpoch)
                ?: return@withLock CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
            val epoch = ctx.epoch
            val tag = ctx.tag
            val stamp = ctx.stamp
            if (currentStopGeneration(taskId) != attempt) {
                return@withLock CollectorActionOutcome.Failed("任务已停止，已取消旧的采集启动")
            }
            val existing = stateOf(taskId)
            if (existing != null && existing.identityEpoch != 0L && existing.identityEpoch != epoch) {
                return@withLock CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
            }
            if (existing?.busy == true) return@withLock CollectorActionOutcome.Failed("采集操作正在进行，请稍候")
            val now = System.currentTimeMillis()
            val clientToken = UUID.randomUUID().toString()
            // 在发请求前登记在途启动令牌并绑定发起时的服务器、手机号与身份代次：
            // 退出/换身份只提取属于该身份的在途记录，未登录快照或换账号不会复用/误归这笔启动。
            pendingLedger.registerInFlight(taskId, clientToken, stamp)
            try {
            update(taskId, epoch) { (it ?: CollectorState(taskId)).copy(identityEpoch = epoch, busy = true, lastError = null, finished = false, updatedAtMs = now) }
            try {
                val response = api.startCollector(taskId, clientToken, tag)
                if (!verifyEpoch(epoch)) {
                    // 旧身份在途启动回包迟到：旧身份已无法发补偿，令牌进入发起时身份的暂存队列，同账号重登后恢复取消。
                    parkInFlightForIdentity(stamp, taskId, clientToken)
                    return@withLock CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
                }
                if (currentStopGeneration(taskId) != attempt) {
                    // 补偿必须切到 NonCancellable，避免回包到达时页面离开取消补偿；补偿未确认时记待停并保留旧启动令牌。
                    val created = response.created ?: !response.message.contains("已经在采集")
                    val cancelConfirmed = if (response.ok && created) cancelStartConfirmed(taskId, clientToken, epoch, tag) else true
                    update(taskId, epoch) {
                        val st = it ?: CollectorState(taskId, identityEpoch = epoch)
                        val remaining = st.pendingCancelTokens - clientToken
                        if (response.ok && !created) {
                            // 重复启动“已经在采集”：服务端未绑定本次令牌，不获得定向取消权，也不能改已有采集状态。
                            st.copy(
                                busy = false,
                                pendingCancelTokens = remaining,
                                stopUnconfirmed = remaining.isNotEmpty() && st.stopUnconfirmed,
                                updatedAtMs = System.currentTimeMillis(),
                            )
                        } else if (response.ok && cancelConfirmed) {
                            st.copy(
                                busy = false, startRequested = false,
                                pendingCancelTokens = remaining,
                                activeToken = if (st.activeToken == clientToken) null else st.activeToken,
                                stopUnconfirmed = remaining.isNotEmpty() && st.stopUnconfirmed,
                                updatedAtMs = System.currentTimeMillis(),
                            )
                        } else if (response.ok) {
                            st.copy(
                                busy = false, startRequested = false, stopUnconfirmed = true,
                                pendingCancelTokens = remaining + clientToken,
                                updatedAtMs = System.currentTimeMillis(),
                            )
                        } else {
                            st.copy(
                                busy = false, startRequested = false,
                                pendingCancelTokens = remaining,
                                stopUnconfirmed = remaining.isNotEmpty() && st.stopUnconfirmed,
                                updatedAtMs = System.currentTimeMillis(),
                            )
                        }
                    }
                    currentCoroutineContext().ensureActive()
                    return@withLock CollectorActionOutcome.Failed("任务已停止或采集已切换，已取消旧的采集启动")
                }
                if (!response.ok) {
                    val message = CollectorErrorText.map(response.message.ifBlank { "采集启动失败" })
                    update(taskId, epoch) {
                        (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                            busy = false, startRequested = false, lastError = message, updatedAtMs = System.currentTimeMillis(),
                        )
                    }
                    return@withLock CollectorActionOutcome.Failed(message)
                }
                val created = response.created ?: !response.message.contains("已经在采集")
                update(taskId, epoch) {
                    val st = it ?: CollectorState(taskId, identityEpoch = epoch)
                    val remaining = st.pendingCancelTokens - clientToken
                    st.copy(
                        busy = false, startRequested = true, stopUnconfirmed = remaining.isNotEmpty(),
                        pendingCancelTokens = remaining,
                        activeToken = if (created) clientToken else st.activeToken,
                        serverGeneration = response.generation ?: st.serverGeneration,
                        lastError = null, finished = false, updatedAtMs = System.currentTimeMillis(),
                    )
                }
                CollectorActionOutcome.Success("采集已启动")
            } catch (c: kotlinx.coroutines.CancellationException) {
                settleFailedStartAttempt(taskId, clientToken, epoch, tag, stamp, message = null)
                throw c
            } catch (t: Throwable) {
                val message = CollectorErrorText.map(t.toUserMessage("采集操作失败，请重试"))
                // 身份检查、定向补偿与状态收尾必须在同一个 NonCancellable 流程中完成，避免离页取消把身份读取当成身份切换而漏清 busy/漏入队。
                val sameEpoch = settleFailedStartAttempt(taskId, clientToken, epoch, tag, stamp, message)
                currentCoroutineContext().ensureActive()
                if (!sameEpoch) return@withLock CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
                if (currentStopGeneration(taskId) != attempt) {
                    return@withLock CollectorActionOutcome.Failed("任务已停止或采集已切换，已取消旧的采集启动")
                }
                CollectorActionOutcome.Failed(message)
            }
            } finally {
                pendingLedger.unregisterInFlight(clientToken)
            }
        }
    }

    /** 启动异常/取消统一收尾：NonCancellable 内核对身份、按令牌补偿并清 busy/记录待取消令牌，返回身份是否明确已切换。 */
    private suspend fun settleFailedStartAttempt(
        taskId: Int,
        clientToken: String,
        epoch: Long,
        tag: IdentityTag?,
        stamp: CollectorIdentityStamp,
        message: String?,
    ): Boolean = withContext(NonCancellable) {
        // 区分“明确读到不同身份”和“身份快照暂时读取失败”：后者按原身份继续补偿/记录待取消令牌，避免丢令牌。
        val readEpoch = try {
            store.snapshot().identityEpoch
        } catch (c: kotlinx.coroutines.CancellationException) {
            null
        } catch (t: Throwable) {
            null
        }
        if (readEpoch != null && readEpoch != epoch) {
            // 旧身份已切换且补偿无法再用旧身份发出：令牌归入发起时身份的暂存队列，等待同服务器同账号重登恢复取消。
            parkInFlightForIdentity(stamp, taskId, clientToken)
            if (stateOf(taskId)?.identityEpoch == epoch) {
                update(taskId, epoch) { st ->
                    (st ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                        busy = false, startRequested = false, updatedAtMs = System.currentTimeMillis(),
                    )
                }
            }
            return@withContext false
        }
        val cancelConfirmed = cancelStartResult(taskId, clientToken, epoch, tag) == CancelStartResult.Confirmed
        update(taskId, epoch) { st0 ->
            val st = st0 ?: CollectorState(taskId, identityEpoch = epoch)
            val remaining = st.pendingCancelTokens - clientToken
            if (!cancelConfirmed) {
                st.copy(
                    busy = false, startRequested = false, stopUnconfirmed = true,
                    pendingCancelTokens = remaining + clientToken,
                    pendingCancelAuthPaused = false,
                    activeToken = if (st.activeToken == clientToken) null else st.activeToken,
                    lastError = message ?: st.lastError, updatedAtMs = System.currentTimeMillis(),
                )
            } else {
                st.copy(
                    busy = false, startRequested = false,
                    pendingCancelTokens = remaining,
                    activeToken = if (st.activeToken == clientToken) null else st.activeToken,
                    stopUnconfirmed = remaining.isNotEmpty() && st.stopUnconfirmed,
                    pendingCancelAuthPaused = if (remaining.isEmpty()) false else st.pendingCancelAuthPaused,
                    lastError = message ?: st.lastError, updatedAtMs = System.currentTimeMillis(),
                )
            }
        }
        if (!cancelConfirmed && stateOf(taskId)?.pendingCancelTokens?.contains(clientToken) != true) {
            // 状态收尾因身份重置被跳过时，令牌也不能丢：按发起时身份归入暂存队列。
            parkInFlightForIdentity(stamp, taskId, clientToken)
        }
        true
    }

    private enum class CancelStartResult { Confirmed, Unsupported, AuthExpired, Failed }

    /** 定向取消某次启动；补偿请求本身不随调用协程取消而中断，返回是否确认送达服务端。 */
    private suspend fun cancelStartResult(taskId: Int, clientToken: String, epoch: Long, tag: IdentityTag?): CancelStartResult =
        withContext(NonCancellable) {
            val sameEpoch = runCatching { store.snapshot().identityEpoch == epoch }.getOrDefault(false)
            if (!sameEpoch) return@withContext CancelStartResult.Failed
            try {
                api.cancelCollectorStart(taskId, clientToken, tag = tag)
                CancelStartResult.Confirmed
            } catch (e: retrofit2.HttpException) {
                when (e.code()) {
                    404 -> CancelStartResult.Unsupported
                    401, 403 -> CancelStartResult.AuthExpired
                    else -> CancelStartResult.Failed
                }
            } catch (t: Throwable) {
                CancelStartResult.Failed
            }
        }

    private suspend fun cancelStartConfirmed(taskId: Int, clientToken: String, epoch: Long, tag: IdentityTag?): Boolean =
        cancelStartResult(taskId, clientToken, epoch, tag) == CancelStartResult.Confirmed

    /**
     * 按旧启动令牌重试定向取消（不按任务 ID 停止）。成功或旧服务端明确 404 不支持时移除令牌；
     * 断网/5xx 保留令牌继续重试，404 明确降级并清掉待停标记，不永久拦住重新启动。
     */
    suspend fun retryPendingStartCancels(taskId: Int, expectedEpoch: Long? = null): Boolean {
        // 身份存储暂时读取失败时安静返回 false（不发送任何请求），由上层退避重试。
        val (epoch, tag) = try {
            epochTagOrNull(expectedEpoch)
        } catch (c: CancellationException) {
            throw c
        } catch (t: Throwable) {
            null
        } ?: return false
        val pending = stateOf(taskId)?.pendingCancelTokens.orEmpty()
        if (pending.isEmpty()) return true
        var allResolved = true
        for (token in pending) {
            when (cancelStartResult(taskId, token, epoch, tag)) {
                CancelStartResult.Confirmed -> update(taskId, epoch) { current ->
                    val st = current ?: CollectorState(taskId, identityEpoch = epoch)
                    val remaining = st.pendingCancelTokens - token
                    st.copy(
                        pendingCancelTokens = remaining,
                        activeToken = if (st.activeToken == token) null else st.activeToken,
                        stopUnconfirmed = if (remaining.isEmpty()) false else st.stopUnconfirmed,
                        pendingCancelAuthPaused = if (remaining.isEmpty()) false else st.pendingCancelAuthPaused,
                        updatedAtMs = System.currentTimeMillis(),
                    )
                }
                CancelStartResult.Unsupported -> update(taskId, epoch) { current ->
                    val st = current ?: CollectorState(taskId, identityEpoch = epoch)
                    val remaining = st.pendingCancelTokens - token
                    st.copy(
                        pendingCancelTokens = remaining,
                        activeToken = if (st.activeToken == token) null else st.activeToken,
                        startRequested = if (remaining.isEmpty()) false else st.startRequested,
                        stopUnconfirmed = remaining.isNotEmpty() && st.stopUnconfirmed,
                        pendingCancelAuthPaused = if (remaining.isEmpty()) false else st.pendingCancelAuthPaused,
                        lastError = "当前服务端不支持按令牌取消，已停止重试；请手动停止采集",
                        updatedAtMs = System.currentTimeMillis(),
                    )
                }
                CancelStartResult.AuthExpired -> {
                    // 保留待取消令牌但不丢记录；暂停自动请求并提示重新登录，不再每 3 秒撞 401。
                    update(taskId, epoch) { current ->
                        (current ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                            pendingCancelAuthPaused = true,
                            lastError = "登录已失效，请重新登录",
                            updatedAtMs = System.currentTimeMillis(),
                        )
                    }
                    return false
                }
                CancelStartResult.Failed -> allResolved = false
            }
        }
        return allResolved && stateOf(taskId)?.pendingCancelTokens.isNullOrEmpty()
    }

    /**
     * 用户主动断开授权弹幕：必须按任务停止当前采集（不能用本机令牌定向取消，否则别的设备启动/接管时会误报已停止），
     * 并核对服务端回执 collecting=false；未覆盖的旧启动待取消令牌继续保留。
     */
    suspend fun stopCollector(taskId: Int, expectedEpoch: Long? = null): CollectorActionOutcome {
        val (epoch, tag) = epochTagOrNull(expectedEpoch)
            ?: return CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
        bumpStopGeneration(taskId)
        val existing = stateOf(taskId)
        if (existing != null && existing.identityEpoch != 0L && existing.identityEpoch != epoch) {
            return CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
        }
        update(taskId, epoch) { (it ?: CollectorState(taskId)).copy(identityEpoch = epoch, busy = true, updatedAtMs = System.currentTimeMillis()) }
        return try {
            val response = api.stopCollector(taskId, tag = tag)
            if (!verifyEpoch(epoch)) {
                return CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
            }
            if (response.collecting) {
                val message = "采集仍在运行，请重试"
                update(taskId, epoch) {
                    (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                        busy = false, stopUnconfirmed = true, lastError = message, updatedAtMs = System.currentTimeMillis(),
                    )
                }
                return CollectorActionOutcome.Failed(message)
            }
            update(taskId, epoch) {
                val pending = it?.pendingCancelTokens.orEmpty()
                (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                    busy = false, startRequested = false, stopUnconfirmed = pending.isNotEmpty(), mounted = false,
                    activeToken = null, serverGeneration = null, pendingCancelTokens = pending,
                    lastError = if (pending.isNotEmpty()) "正在取消未确认的旧采集启动" else null,
                    updatedAtMs = System.currentTimeMillis(),
                )
            }
            CollectorActionOutcome.Success("采集已停止")
        } catch (c: kotlinx.coroutines.CancellationException) {
            update(taskId, epoch) {
                (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                    busy = false, startRequested = false, stopUnconfirmed = true, updatedAtMs = System.currentTimeMillis(),
                )
            }
            throw c
        } catch (t: Throwable) {
            val sameEpoch = runCatching { store.snapshot().identityEpoch == epoch }.getOrDefault(false)
            if (!sameEpoch) return CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
            val message = CollectorErrorText.map(t.toUserMessage("采集操作失败，请重试"))
            update(taskId, epoch) {
                (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                    busy = false, startRequested = false, stopUnconfirmed = true, lastError = message, updatedAtMs = System.currentTimeMillis(),
                )
            }
            CollectorActionOutcome.Failed(message)
        }
    }

    /**
     * 后台按最新来源收敛（如切回人工）：只按本机启动令牌定向取消，避免迟到时误关另一端新开的采集。
     * 旧服务端对定向取消返回 404 时明确降级提示手动停止，不回退到按任务停止，也不保留无限重试。
     */
    suspend fun cancelCollectorInBackground(taskId: Int, expectedEpoch: Long? = null): CollectorActionOutcome {
        val (epoch, tag) = epochTagOrNull(expectedEpoch)
            ?: return CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
        // 整个后台取消（含身份复查与清 busy）都在 NonCancellable 内完成，避免摘除会话取消协程后留下 busy=true。
        val outcome = withContext(NonCancellable) {
            val existing = stateOf(taskId)
            if (existing != null && existing.identityEpoch != 0L && existing.identityEpoch != epoch) {
                return@withContext CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
            }
            val activeToken = existing?.activeToken
            if (activeToken.isNullOrBlank()) {
                val message = "当前服务端不支持按令牌取消，已停止后台自动停止；请手动停止采集"
                update(taskId, epoch) {
                    (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                        busy = false, startRequested = false, stopUnconfirmed = false,
                        lastError = message, updatedAtMs = System.currentTimeMillis(),
                    )
                }
                return@withContext CollectorActionOutcome.Failed(message)
            }
            update(taskId, epoch) { (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(busy = true, updatedAtMs = System.currentTimeMillis()) }
            when (cancelStartResult(taskId, activeToken, epoch, tag)) {
                CancelStartResult.Confirmed -> {
                    val readEpoch = try {
                        store.snapshot().identityEpoch
                    } catch (c: kotlinx.coroutines.CancellationException) {
                        null
                    } catch (t: Throwable) {
                        null
                    }
                    if (readEpoch != null && readEpoch != epoch) {
                        if (stateOf(taskId)?.identityEpoch == epoch) {
                            update(taskId, epoch) {
                                (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                                    busy = false, startRequested = false, updatedAtMs = System.currentTimeMillis(),
                                )
                            }
                        }
                        CollectorActionOutcome.Failed("登录身份已变化，请刷新任务列表后重试")
                    } else {
                        update(taskId, epoch) {
                            val pending = it?.pendingCancelTokens.orEmpty()
                            val paused = it?.pendingCancelAuthPaused == true && pending.isNotEmpty()
                            (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                                busy = false, startRequested = false, stopUnconfirmed = pending.isNotEmpty(), mounted = false,
                                activeToken = null, serverGeneration = null, pendingCancelTokens = pending,
                                pendingCancelAuthPaused = paused,
                                lastError = when {
                                    paused -> "登录已失效，请重新登录"
                                    pending.isNotEmpty() -> "正在取消未确认的旧采集启动"
                                    else -> null
                                },
                                updatedAtMs = System.currentTimeMillis(),
                            )
                        }
                        CollectorActionOutcome.Success("采集已停止")
                    }
                }
                CancelStartResult.Unsupported -> {
                    val message = "当前服务端不支持按令牌取消，已停止后台自动停止；请手动停止采集"
                    update(taskId, epoch) {
                        (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                            busy = false, startRequested = false, stopUnconfirmed = false,
                            activeToken = null, serverGeneration = null,
                            lastError = message, updatedAtMs = System.currentTimeMillis(),
                        )
                    }
                    CollectorActionOutcome.Failed(message)
                }
                CancelStartResult.AuthExpired -> {
                    val message = "登录已失效，请重新登录"
                    update(taskId, epoch) {
                        (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                            busy = false, startRequested = false, stopUnconfirmed = true,
                            lastError = message, updatedAtMs = System.currentTimeMillis(),
                        )
                    }
                    CollectorActionOutcome.Failed(message)
                }
                CancelStartResult.Failed -> {
                    val message = "停止采集失败，请重试"
                    update(taskId, epoch) {
                        (it ?: CollectorState(taskId, identityEpoch = epoch)).copy(
                            busy = false, stopUnconfirmed = true, lastError = message, updatedAtMs = System.currentTimeMillis(),
                        )
                    }
                    CollectorActionOutcome.Failed(message)
                }
            }
        }
        currentCoroutineContext().ensureActive()
        return outcome
    }

    /** 任务停止或删除屏障：清理本地采集观测，防止旧任务面板继续显示「采集中」；未确认的旧启动令牌继续保留。 */
    fun markTaskStopped(taskId: Int, reason: String? = null, expectedEpoch: Long? = null) {
        bumpStopGeneration(taskId)
        update(taskId, expectedEpoch) {
            val pending = it?.pendingCancelTokens.orEmpty()
            (it ?: CollectorState(taskId)).copy(
                busy = false, startRequested = false, stopUnconfirmed = pending.isNotEmpty(), mounted = false, finished = true,
                activeToken = null, serverGeneration = null, pendingCancelTokens = pending,
                lastError = reason, updatedAtMs = System.currentTimeMillis(),
            )
        }
    }

    /** 服务端明确回执已按生效来源停止：只清已确认覆盖的启动/当前状态，不覆盖尚未送达服务端的旧启动待取消令牌。 */
    fun markRemoteStopped(taskId: Int, expectedEpoch: Long? = null) {
        bumpStopGeneration(taskId)
        update(taskId, expectedEpoch) {
            val pending = it?.pendingCancelTokens.orEmpty()
            (it ?: CollectorState(taskId)).copy(
                busy = false, startRequested = false, stopUnconfirmed = pending.isNotEmpty(), mounted = false,
                activeToken = null, serverGeneration = null, pendingCancelTokens = pending,
                lastError = if (pending.isNotEmpty()) "正在取消未确认的旧采集启动" else null,
                updatedAtMs = System.currentTimeMillis(),
            )
        }
    }

    /** 本地采集明确报告已挂载或已退出；alive 与远端 running 不在这里写入。 */
    fun reportLocalMount(taskId: Int, mounted: Boolean, error: String? = null, finished: Boolean = false, expectedEpoch: Long? = null) {
        update(taskId, expectedEpoch) {
            (it ?: CollectorState(taskId)).copy(
                mounted = mounted, finished = finished,
                lastError = error?.let { raw -> CollectorErrorText.map(raw) },
                updatedAtMs = System.currentTimeMillis(),
            )
        }
    }

    /**
     * 换身份/退出前暂存当前待取消队列：只提取并移出属于该身份（服务器根地址+手机号+代次）的在途启动令牌，
     * 并保留该身份状态中的待取消令牌；未登录快照或同一流程的第二次身份清理不会覆盖/清空已暂存记录。
     */
    fun parkPendingForIdentity(identity: AuthSnapshot?) {
        val stateTokens = _states.value.map { (taskId, state) ->
            CollectorStatePending(taskId, state.identityEpoch, state.pendingCancelTokens)
        }
        // 无令牌的未登录快照不能当作可确认身份，只能按在途记录各自绑定的发起身份归位，不能覆盖已暂存记录。
        val confirmed = identity?.takeIf { !it.token.isNullOrBlank() }
        pendingLedger.park(
            confirmed?.let { CollectorIdentityStamp(it.root, it.phone, it.identityEpoch) },
            stateTokens,
        )
    }

    /** 仅在确认同一服务器、同一账号后恢复待取消队列；其他账号/服务器不复用旧令牌，也不归入其身份。 */
    fun restoreParkedPending(root: String, phone: String, epoch: Long) {
        pendingLedger.rememberIdentity(CollectorIdentityStamp(root, phone, epoch))
        val byTask = pendingLedger.restore(root, phone)
        if (byTask.isEmpty()) return
        val restored = _states.value.toMutableMap()
        byTask.forEach { (taskId, tokens) ->
            val existing = restored[taskId]
            if (existing != null && existing.identityEpoch != epoch) {
                // 同任务 ID 残留不同代次状态：只停放这一条旧状态令牌，不触碰其他任务的在途启动。
                pendingLedger.parkStateOnly(
                    CollectorStatePending(taskId, existing.identityEpoch, existing.pendingCancelTokens),
                )
            }
            val sameEpoch = existing?.takeIf { it.identityEpoch == epoch }
            restored[taskId] = if (sameEpoch != null) {
                // 只合并待取消令牌与待停标志，保留当前代次已有的 activeToken/serverGeneration/busy 等。
                sameEpoch.copy(
                    pendingCancelTokens = sameEpoch.pendingCancelTokens + tokens,
                    stopUnconfirmed = true,
                    pendingCancelAuthPaused = false,
                    lastError = "正在取消未确认的旧采集启动",
                    updatedAtMs = System.currentTimeMillis(),
                )
            } else {
                CollectorState(
                    taskId = taskId,
                    identityEpoch = epoch,
                    pendingCancelTokens = tokens,
                    stopUnconfirmed = true,
                    lastError = "正在取消未确认的旧采集启动",
                    updatedAtMs = System.currentTimeMillis(),
                )
            }
        }
        _states.value = restored
    }

    fun resetForIdentity() {
        observedEpoch = null
        _states.value = emptyMap()
        synchronized(lockGuard) {
            locks.clear()
            stopGenerations.clear()
        }
    }

    suspend fun startTask(task: LiveTaskOut, expectedEpoch: Long? = null, waitForLive: Boolean = false): Result<LiveTaskOut> = runCatching {
        val (epoch, tag) = epochTagOrNull(expectedEpoch) ?: error("登录身份已切换，请重新登录后重试")
        val started = api.startTask(task.id, tag, waitForLive)
        if (!verifyEpoch(epoch)) error("登录身份已切换，请重新登录后重试")
        update(task.id, epoch) { (it ?: CollectorState(task.id)).copy(identityEpoch = epoch, lastError = null, finished = false, updatedAtMs = System.currentTimeMillis()) }
        started
    }

    /** 停任务不等待在途采集启动回包：立即递增停播代次并直接请求服务端停止，旧启动回包按代次丢弃。 */
    suspend fun stopTask(taskId: Int, expectedEpoch: Long? = null): Result<LiveTaskOut> = runCatching {
        val (epoch, tag) = epochTagOrNull(expectedEpoch) ?: error("登录身份已切换，请重新登录后重试")
        bumpStopGeneration(taskId)
        val stopped = api.stopTask(taskId, tag)
        if (!verifyEpoch(epoch)) error("登录身份已切换，请重新登录后重试")
        markTaskStopped(taskId, expectedEpoch = epoch)
        stopped
    }

    suspend fun deleteTask(taskId: Int, expectedEpoch: Long? = null): Result<Unit> = runCatching {
        val (epoch, tag) = epochTagOrNull(expectedEpoch) ?: error("登录身份已切换，请重新登录后重试")
        bumpStopGeneration(taskId)
        api.deleteTask(taskId, tag)
        if (!verifyEpoch(epoch)) error("登录身份已切换，请重新登录后重试")
        markTaskStopped(taskId, "任务已删除", expectedEpoch = epoch)
    }
}
