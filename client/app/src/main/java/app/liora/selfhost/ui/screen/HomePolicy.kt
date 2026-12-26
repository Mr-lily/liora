package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.network.LiveTaskCreate
import app.liora.selfhost.network.LiveTaskOut
import kotlinx.serialization.Serializable
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

/** 本地任务草稿：未选直播间或未保存直播间时保留输入，不提交服务端。 */
@Serializable
data class LocalTaskDraft(
    val id: String,
    val name: String = "",
    val mode: String = HomePolicy.MODE_EXISTING,
    val roomInput: String = "",
    val roomTitle: String = "",
    val roomAnchor: String = "",
    val selectedRoomId: Int? = null,
    val anchorVoiceId: Int? = null,
    val assistantVoiceId: Int? = null,
    val danmakuSource: String = HomePolicy.DANMAKU_MANUAL,
    val updatedAt: Long = 0L,
    /** 创建结果待人工核对：随草稿持久化，重启后仍禁止直接重新提交，须显式确认核对。 */
    val needsReview: Boolean = false,
)

object DraftCodec {
    private val json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
    }

    fun encode(drafts: List<LocalTaskDraft>): String = json.encodeToString(drafts)

    fun decode(raw: String?): List<LocalTaskDraft> {
        if (raw.isNullOrBlank()) return emptyList()
        return runCatching { json.decodeFromString<List<LocalTaskDraft>>(raw) }.getOrDefault(emptyList())
    }
}

/** V2.1 首页选中、最近使用、草稿展示与删除保护的纯规则。 */
object HomePolicy {
    fun checkLabel(report: app.liora.selfhost.device.DeviceReport): String = when {
        !report.overlayAllowed || !report.notificationsEnabled -> "待授权"
        report.backgroundRestricted || !report.ignoringBatteryOptimizations -> "待检查"
        else -> "已就绪"
    }

    fun sourceLabel(source: String): String = when (source) {
        DANMAKU_MANUAL -> "人工补录"
        DANMAKU_AUTHORIZED -> "授权弹幕"
        "" -> "跟随服务端"
        else -> "其他来源"
    }

    const val MODE_EXISTING = "EXISTING"
    const val MODE_NEW = "NEW"
    const val DANMAKU_MANUAL = "manual"
    const val DANMAKU_AUTHORIZED = "authorized_push"
    const val RECENT_LIMIT = 50

    fun sortTasksByRecent(tasks: List<LiveTaskOut>, recentIds: List<Int>): List<LiveTaskOut> {
        if (recentIds.isEmpty()) return tasks
        val order = recentIds.withIndex().associate { (index, id) -> id to index }
        return tasks.sortedBy { order[it.id] ?: Int.MAX_VALUE }
    }

    fun resolveSelection(tasks: List<LiveTaskOut>, storedSelected: Int?, recentIds: List<Int>): Int? {
        val ids = tasks.map { it.id }.toSet()
        if (storedSelected != null && storedSelected in ids) return storedSelected
        return recentIds.firstOrNull { it in ids } ?: tasks.firstOrNull()?.id
    }

    fun updateRecent(current: List<Int>, taskId: Int, limit: Int = RECENT_LIMIT): List<Int> =
        (listOf(taskId) + current.filter { it != taskId }).take(limit)

    fun maskPhone(phone: String?): String {
        val value = phone?.trim().orEmpty()
        if (value.isEmpty()) return "已登录管理员"
        if (value.length < 7) return value
        return value.take(3) + "****" + value.takeLast(4)
    }

    fun isSessionActive(phaseName: String): Boolean =
        phaseName == "CONNECTING" || phaseName == "LIVE" || phaseName == "PAUSED"

    fun canDeleteTask(task: LiveTaskOut, activeSessionTaskId: Int?, sessionActive: Boolean): Boolean {
        if (task.status == "running" || task.status == "paused") return false
        if (sessionActive && activeSessionTaskId == task.id) return false
        return true
    }

    fun draftNamePreview(draft: LocalTaskDraft): String = draft.name.ifBlank { "未命名任务" }

    /** 草稿预览：已有直播间按房间资料展示平台房号/标题，不再把内部 room_id 当房号。 */
    fun draftRoomPreview(draft: LocalTaskDraft, rooms: List<LiveRoomOut> = emptyList()): String {
        if (draft.mode == MODE_EXISTING) {
            val room = rooms.firstOrNull { it.id == draft.selectedRoomId }
            if (room != null) {
                val number = room.room_id.trim().takeIf { it.isNotBlank() }
                val title = room.title.trim().takeIf { it.isNotBlank() }
                return when {
                    number != null && title != null -> "直播间 #$number · $title"
                    number != null -> "直播间 #$number"
                    title != null -> "直播间 · $title"
                    else -> "直播间资料未加载"
                }
            }
            if (draft.roomTitle.isNotBlank()) return draft.roomTitle.trim()
            return if (draft.selectedRoomId != null) "直播间资料未加载" else "未选直播间"
        }
        val raw = draft.roomInput.trim()
        return raw.ifBlank { "未填直播间" }
    }

    /** 复制任务时的提交载荷：完整保留播报配置（含空白弹幕来源）、行业配置，不改当前选中。 */
    fun duplicateTaskCreate(task: LiveTaskOut): LiveTaskCreate = LiveTaskCreate(
        room_id = task.room_id,
        name = task.name + " 副本",
        anchor_voice_id = task.anchor_voice_id,
        assistant_voice_id = task.assistant_voice_id,
        schedule_config = task.schedule_config.copy(),


        industry = task.industry,
    )

    /** 平台直播间号（不是客户端内部 room_id）；房间资料未加载时明确显示未加载。 */
    fun platformRoomNumber(task: LiveTaskOut, rooms: List<LiveRoomOut>): String =
        rooms.firstOrNull { it.id == task.room_id }?.room_id?.trim()?.takeIf { it.isNotBlank() } ?: "未加载"

    /** 展示用直播间信息：优先平台房号与标题，绝不把内部 room_id 冒充平台房号。 */
    fun roomLabel(task: LiveTaskOut, rooms: List<LiveRoomOut>): String {
        val room = rooms.firstOrNull { it.id == task.room_id } ?: return "直播间资料未加载"
        val number = room.room_id.trim().takeIf { it.isNotBlank() }
        val title = room.title.trim().takeIf { it.isNotBlank() }
        return when {
            number != null && title != null -> "直播间 #$number · $title"
            number != null -> "直播间 #$number"
            title != null -> "直播间 · $title"
            else -> "未命名直播间"
        }
    }
}