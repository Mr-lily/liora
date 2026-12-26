package app.liora.selfhost.live

import app.liora.selfhost.network.ScheduleConfig
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import java.util.concurrent.PriorityBlockingQueue
import java.util.concurrent.atomic.AtomicLong

/** 队列条目：插话（欢迎/关注/报时/关键词）优先于主循环脚本。 */
data class QueueItem(
    val text: String,
    val role: String,
    val trigger: String,
    val priority: Int,
    val voiceId: Int?,
    val seq: Long,
    /** 服务端 cmd_id：用于 /played 回报与断线重连后的去重。 */
    val cmdId: String = "",
    /** 服务端预合成的音频地址（相对或绝对）；有值时跳过实时合成。 */
    val audioUrl: String? = null,
    /** 同一段话的后续分句，不能按「积压」丢弃。 */
    val piece: Boolean = false,
    val taskId: Int = -1,
    /** 入队时刻，用于过期丢弃与 latency_ms 统计。 */
    val enqueuedAt: Long = System.currentTimeMillis(),
    /** 本地会话标识：防止同编号任务跨会话或跨身份播放。 */
    val sessionKey: SessionKey? = null,
    val identityEpoch: Long = 0,
    /** 匿名追踪 ID（不含昵称与原文），用于关联下发/首帧/播完。 */
    val traceId: String = "",
    /** Monotonic queue time; device wall-clock changes must not fabricate latency. */
    val enqueuedAtNanos: Long = System.nanoTime(),
    val protectedLine: Boolean = trigger == "manual" || (trigger == "keyword" && traceId.isNotBlank()),
    val audioRevision: String = "",
) : Comparable<QueueItem> {
    override fun compareTo(other: QueueItem): Int {
        if (protectedLine != other.protectedLine) return if (protectedLine) -1 else 1
        if (protectedLine) return seq.compareTo(other.seq)
        val p = other.priority.compareTo(priority)          // 优先级高者先出
        return if (p != 0) p else seq.compareTo(other.seq)  // 同优先级 FIFO
    }
}

data class QueueDrop(val item: QueueItem, val reason: String)
data class QueueAdmission(val accepted: Boolean, val drops: List<QueueDrop> = emptyList())

/**
 * 回答与人工插播按接收顺序排在普通话术前，不打断正在播放的句子或丢弃已排分句。
 * 独立指令可以回答相同问题；重发的同一 cmd_id 仍去重。溢出或过期须返回具体原因。
 */
class AudioQueue(
    private val cfg: ScheduleConfig = ScheduleConfig(),
    private val nanoTime: () -> Long = System::nanoTime,
) {
    private val lock = Any()
    private val queue = PriorityBlockingQueue<QueueItem>()
    private val lastSpoken = HashMap<String, Long>()
    private val seenCmdIds = LinkedHashSet<String>()
    private val seqGen = AtomicLong(0)
    private val _size = MutableStateFlow(0)

    val size: StateFlow<Int> = _size

    @JvmOverloads
    fun offer(
        text: String,
        role: String,
        trigger: String,
        priority: Int,
        voiceId: Int?,
        cmdId: String = "",
        audioUrl: String? = null,
        piece: Boolean = false,
        taskId: Int = -1,
        sessionKey: SessionKey? = null,
        identityEpoch: Long = sessionKey?.identityEpoch ?: 0L,
        traceId: String = "",
    ): Boolean {
        return admit(QueueItem(text, role, trigger, priority, voiceId, 0, cmdId, audioUrl, piece, taskId,
            sessionKey = sessionKey, identityEpoch = identityEpoch, traceId = traceId)).accepted
    }

    fun admit(command: QueueItem): QueueAdmission = synchronized(lock) {
        if (command.text.isBlank() || (command.cmdId.isNotBlank() && !seenCmdIds.add(command.cmdId))) {
            return@synchronized QueueAdmission(false) // idempotent delivery, not a dropped new answer
        }
        while (seenCmdIds.size > SEEN_CMD_LIMIT) seenCmdIds.iterator().run { next(); remove() }
        val now = nanoTime()
        val item = command.copy(seq = seqGen.incrementAndGet(), enqueuedAtNanos = now)
        val drops = mutableListOf<QueueDrop>()
        // Use a monotonic clock: changing the phone clock must not expire or resurrect a reply.
        queue.filter { !it.piece && now - it.enqueuedAtNanos > STALE_NS }.forEach {
            queue.remove(it); drops.add(QueueDrop(it, "queue_expired"))
        }
        _size.value = queue.size
        val previous = lastSpoken[item.text]
        if (!item.piece && !item.protectedLine && previous != null &&
            now - previous < cfg.min_same_text_interval_seconds * 1_000_000_000L) {
            return@synchronized QueueAdmission(false, drops)
        }
        val capacity = cfg.max_queue_size.coerceAtLeast(1)
        val priorityLimit = minOf(MAX_WAITING_PROTECTED, capacity)
        val protectedFull = item.protectedLine && !item.piece && queue.count { it.protectedLine && !it.piece } >= priorityLimit
        if (queue.size >= capacity || protectedFull) {
            val replaceable = if (item.protectedLine && !protectedFull)
                queue.filter { !it.piece && !it.protectedLine }.minByOrNull { it.seq } else null
            if (replaceable == null) {
                drops.add(QueueDrop(item, "queue_full"))
                return@synchronized QueueAdmission(false, drops)
            }
            queue.remove(replaceable); drops.add(QueueDrop(replaceable, "queue_full"))
        }
        // Two separate viewers can legitimately receive the same answer; only cmd_id deduplicates it.
        if (!item.protectedLine) lastSpoken[item.text] = now
        queue.add(item)
        _size.value = queue.size
        QueueAdmission(true, drops)
    }

    fun poll(): QueueItem? = synchronized(lock) {
        queue.poll()?.also { _size.value = queue.size }
    }

    fun peek(): QueueItem? = synchronized(lock) { queue.peek() }

    /** 只清待播项；用于 SKIP / STOMP_AUDIO，保留去重历史。 */
    fun clear() {
        synchronized(lock) {
            queue.clear()
            _size.value = 0
        }
    }

    /** 新会话、切换任务、退出登录或换服务器时清理节流与去重历史。 */
    fun resetSession() {
        synchronized(lock) {
            queue.clear()
            lastSpoken.clear()
            seenCmdIds.clear()
            _size.value = 0
        }
    }

    companion object {
        const val PRIORITY_INTERRUPT = 100
        const val PRIORITY_ANCHOR = 50
        const val PRIORITY_ASSISTANT = 40
        const val PRIORITY_MANUAL = 200

        /** 记住最近多少条 cmd_id 用于去重；重连补发远小于这个量级。 */
        internal const val SEEN_CMD_LIMIT = 500
        internal const val MAX_WAITING_PROTECTED = 6
        const val STALE_NS = 45_000_000_000L
    }
}