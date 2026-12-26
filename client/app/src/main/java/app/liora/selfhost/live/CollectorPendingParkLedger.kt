package app.liora.selfhost.live

/** 发起采集启动时的身份标记：服务器根地址、登录手机号与身份修订号。 */
data class CollectorIdentityStamp(
    val root: String,
    val phone: String?,
    val epoch: Long,
) {
    fun normalized(): CollectorIdentityStamp = CollectorIdentityStamp(
        root = root.trim().trimEnd('/'),
        phone = phone?.trim()?.takeIf { it.isNotEmpty() },
        epoch = epoch,
    )

    val isComplete: Boolean
        get() = root.isNotBlank() && !phone.isNullOrBlank()
}

/** 某任务状态里尚未确认取消的启动令牌及其身份代次。 */
data class CollectorStatePending(val taskId: Int, val epoch: Long, val tokens: Set<String>)

/**
 * 采集待取消令牌的暂存账本（纯 Kotlin，可在 JVM 单测覆盖）：
 * - 在途启动令牌在发请求时绑定发起时的服务器根地址、手机号与身份代次；
 * - 退出/换身份暂存只提取并移出属于该身份的在途记录，同时保留该身份状态中的待取消令牌；
 * - 未登录快照（无手机号/无令牌）或同一流程的第二次身份清理不得覆盖、清空已暂存记录；
 * - 暂存按「服务器根地址 + 账号」隔离，只有同服务器同账号重新登录才恢复，不跨账号/服务器复用。
 */
class CollectorPendingParkLedger {
    data class Parked(val root: String, val phone: String, val byTask: Map<Int, Set<String>>)

    private data class InFlight(val taskId: Int, val token: String, val identity: CollectorIdentityStamp)

    private val guard = Any()
    private val inFlight = LinkedHashMap<String, InFlight>()
    private val parked = LinkedHashMap<String, Parked>()
    private val identityByEpoch = HashMap<Long, CollectorIdentityStamp>()

    fun rememberIdentity(identity: CollectorIdentityStamp) = synchronized(guard) {
        val normalized = identity.normalized()
        if (normalized.isComplete) {
            identityByEpoch[normalized.epoch] = normalized
            if (identityByEpoch.size > MAX_IDENTITIES) {
                val oldest = identityByEpoch.keys.minOrNull()
                if (oldest != null && oldest != normalized.epoch) identityByEpoch.remove(oldest)
            }
        }
        Unit
    }

    fun registerInFlight(taskId: Int, token: String, identity: CollectorIdentityStamp) = synchronized(guard) {
        inFlight[token] = InFlight(taskId, token, identity.normalized())
        Unit
    }

    fun unregisterInFlight(token: String) = synchronized(guard) {
        inFlight.remove(token)
        Unit
    }

    /**
     * 旧身份在途启动回包迟到或补偿失败：仅当该令牌仍在途时移出并按发起时身份暂存；
     * 已在退出时提取暂存过的不重复写入。
     */
    fun parkInFlightToken(identity: CollectorIdentityStamp, taskId: Int, token: String) = synchronized(guard) {
        val record = inFlight[token] ?: return@synchronized
        val normalized = identity.normalized()
        if (record.identity != normalized) return@synchronized
        inFlight.remove(token)
        if (normalized.isComplete) addLocked(normalized, mapOf(taskId to setOf(token)))
        Unit
    }

    /** 只按已确认归属停放单条旧状态令牌：不读/不移动在途启动表，不影响其他任务的正常启动。 */
    fun parkStateOnly(pending: CollectorStatePending) {
        synchronized(guard) {
            if (pending.tokens.isEmpty()) return@synchronized
            val stamp = identityByEpoch[pending.epoch]?.takeIf { it.isComplete } ?: return@synchronized
            addLocked(stamp, mapOf(pending.taskId to pending.tokens))
        }
    }

    /**
     * 退出/换身份暂存：只提取并移出属于该身份的在途记录，并保留该身份状态中的待取消令牌。
     * 未登录快照（无手机号/无令牌）或第二次身份清理不得覆盖/清空已暂存记录：此时只把带完整身份的
     * 在途记录与状态令牌按各自绑定的身份归位。
     */
    fun park(identity: CollectorIdentityStamp?, stateTokens: List<CollectorStatePending>) = synchronized(guard) {
        val target = identity?.normalized()?.takeIf { it.isComplete }
        if (target != null) rememberIdentity(target)
        val collected = LinkedHashMap<String, Pair<CollectorIdentityStamp, MutableMap<Int, MutableSet<String>>>>()
        fun bucket(stamp: CollectorIdentityStamp): MutableMap<Int, MutableSet<String>> {
            val key = accountKey(stamp.root, stamp.phone.orEmpty())
            return collected.getOrPut(key) { stamp to LinkedHashMap() }.second
        }
        stateTokens.forEach { pending ->
            if (pending.tokens.isEmpty()) return@forEach
            // 只按已确认归属停放；epoch 为 0 或查不到原身份的状态令牌隔离，绝不兜底挂给当前账号。
            val stamp = identityByEpoch[pending.epoch]?.takeIf { it.isComplete } ?: return@forEach
            bucket(stamp).getOrPut(pending.taskId) { mutableSetOf() }.addAll(pending.tokens)
        }
        if (target != null) {
            val matched = inFlight.values.filter { it.identity == target }
            matched.forEach { record ->
                inFlight.remove(record.token)
                bucket(target).getOrPut(record.taskId) { mutableSetOf() }.add(record.token)
            }
        } else {
            val matched = inFlight.values.filter { it.identity.isComplete }
            matched.forEach { record ->
                inFlight.remove(record.token)
                bucket(record.identity).getOrPut(record.taskId) { mutableSetOf() }.add(record.token)
            }
        }
        collected.values.forEach { (stamp, byTask) ->
            if (byTask.isNotEmpty()) addLocked(stamp, byTask.mapValues { it.value.toSet() })
        }
        Unit
    }

    /** 只有服务器根地址与账号完全匹配的暂存记录才取出恢复；不匹配的不会归入新身份，也不清掉原记录。 */
    fun restore(root: String, phone: String): Map<Int, Set<String>> = synchronized(guard) {
        val normalizedRoot = root.trim().trimEnd('/')
        val normalizedPhone = phone.trim()
        if (normalizedRoot.isEmpty() || normalizedPhone.isEmpty()) return@synchronized emptyMap()
        val key = accountKey(normalizedRoot, normalizedPhone)
        parked.remove(key)?.byTask.orEmpty()
    }

    fun parkedFor(root: String, phone: String): Map<Int, Set<String>> = synchronized(guard) {
        val normalizedRoot = root.trim().trimEnd('/')
        val normalizedPhone = phone.trim()
        if (normalizedRoot.isEmpty() || normalizedPhone.isEmpty()) return@synchronized emptyMap()
        parked[accountKey(normalizedRoot, normalizedPhone)]?.byTask.orEmpty()
    }

    private fun addLocked(stamp: CollectorIdentityStamp, byTask: Map<Int, Set<String>>) {
        val phone = stamp.phone ?: return
        if (!stamp.isComplete) return
        val key = accountKey(stamp.root, phone)
        val merged = LinkedHashMap<Int, MutableSet<String>>()
        parked[key]?.byTask.orEmpty().forEach { (taskId, tokens) ->
            merged.getOrPut(taskId) { mutableSetOf() }.addAll(tokens)
        }
        byTask.forEach { (taskId, tokens) ->
            merged.getOrPut(taskId) { mutableSetOf() }.addAll(tokens)
        }
        parked[key] = Parked(stamp.root, phone, merged.mapValues { it.value.toSet() })
        if (parked.size > MAX_ACCOUNTS) {
            val oldestKey = parked.keys.firstOrNull()
            if (oldestKey != null && oldestKey != key) parked.remove(oldestKey)
        }
    }

    private fun accountKey(root: String, phone: String): String =
        root.trim().trimEnd('/') + "\n" + phone.trim()

    private companion object {
        const val MAX_IDENTITIES = 32
        const val MAX_ACCOUNTS = 8
    }
}
