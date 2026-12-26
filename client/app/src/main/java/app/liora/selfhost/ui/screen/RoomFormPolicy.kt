package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.RoomPreview
import retrofit2.HttpException

/** 只有服务端明确 4xx 拒绝才可确认本次创建未落库并清除在途/待核对标记；5xx、超时与其他异常都必须保留待核对。 */
fun isDefiniteCreateFailure(err: Throwable): Boolean = err is HttpException && err.code() in 400..499

/** 新建任务表单的直播间入口模式。 */
enum class RoomMode { EXISTING, NEW }

/** 创建请求成功后用于核对“新增任务是否就是本次提交”的字段指纹。 */
data class TaskCreateExpectation(
    val roomId: Int,
    val name: String,
    val anchorVoiceId: Int?,
    val assistantVoiceId: Int?,
    val danmakuSource: String,
) {
    fun matches(task: LiveTaskOut): Boolean =
        task.room_id == roomId &&
            task.name == name &&
            task.anchor_voice_id == anchorVoiceId &&
            task.assistant_voice_id == assistantVoiceId &&
            task.schedule_config.danmaku_source.trim() == danmakuSource.trim()
}

/** 提交阶段：保存/创建互斥；部分成功、结果未知与待核对都冻结表单，避免重复建房或重复建任务。 */
sealed interface SubmitStage {
    data object Idle : SubmitStage
    data object Saving : SubmitStage
    data object Creating : SubmitStage
    data class PartialCreated(val taskId: Int, val taskName: String) : SubmitStage

    /** 创建请求超时/断网，不知道服务端是否已创建；记录发起前任务 ID 与本次提交指纹。 */
    data class Unknown(
        val baseTaskIds: Set<Int>,
        val expectation: TaskCreateExpectation? = null,
    ) : SubmitStage

    /** 列表核对没有唯一可信结论；无论是否看到新增任务都保留草稿，等待人工核对，绝不自动删除。 */
    data class NeedsReview(
        val newTaskIds: List<Int> = emptyList(),
        val matchingTaskIds: List<Int> = emptyList(),
        /** 从本机持久化草稿恢复的待核对状态：重启后无法依赖上次列表核对结果。 */
        val restored: Boolean = false,
    ) : SubmitStage
}

/**
 * 新建任务表单唯一状态源（纯 Kotlin，可在 JVM 单测）。
 * 约定：
 * - Saving / Creating / Unknown 期间冻结全部写入口（互斥双向）；
 * - 只有新房间保存成功才写入 selectedRoomId；切到 NEW 或保存失败时 selectedRoomId 必为 null；
 * - 创建按钮要求「已有选中直播间 + 主播音色非空 + 不在忙碌阶段」；助播可空。
 */
data class CreateDraft(
    val mode: RoomMode = RoomMode.EXISTING,
    val selectedRoomId: Int? = null,
    val roomInput: String = "",
    val roomTitle: String = "",
    val roomAnchor: String = "",
    // Ephemeral: LocalTaskDraft only persists the human-readable fields above.
    val roomInputRevision: Long = 0,
    val titleEdited: Boolean = false,
    val anchorEdited: Boolean = false,
    val roomPreviewId: String? = null,
    val roomPreviewHint: String = "",
    val name: String = "",
    val anchorVoiceId: Int? = null,
    val assistantVoiceId: Int? = null,
    val danmakuSource: String = "manual",
    val stage: SubmitStage = SubmitStage.Idle,
) {
    val busy: Boolean
        get() = stage != SubmitStage.Idle

    /** 待核对草稿允许继续修改本地字段，但提交仍由 busy 锁定，只有确认核对后才能重试。 */
    val inputsEnabled: Boolean
        get() = stage == SubmitStage.Idle || stage is SubmitStage.NeedsReview

    val parsedRoomInput: RoomInput get() = RoomInput.parse(roomInput)

    val canSaveRoom: Boolean
        get() = !busy && mode == RoomMode.NEW && parsedRoomInput !is RoomInput.Empty

    val canCreate: Boolean
        get() = !busy && mode == RoomMode.EXISTING && selectedRoomId != null && anchorVoiceId != null

    fun switchMode(next: RoomMode): CreateDraft {
        if (!inputsEnabled || next == mode) return this
        return if (next == RoomMode.NEW) {
            copy(mode = next, selectedRoomId = null)
        } else {
            copy(mode = next, roomInput = "", roomTitle = "", roomAnchor = "", roomInputRevision = roomInputRevision + 1,
                titleEdited = false, anchorEdited = false, roomPreviewId = null, roomPreviewHint = "")
        }
    }

    fun selectRoom(id: Int?): CreateDraft {
        if (!inputsEnabled || mode != RoomMode.EXISTING) return this
        return copy(selectedRoomId = id)
    }

    fun editRoomInput(value: String): CreateDraft {
        if (!inputsEnabled || mode != RoomMode.NEW || roomInput == value) return this
        if (parsedRoomInput == RoomInput.parse(value)) return copy(roomInput = value)
        val keepManual = roomInput.isBlank()
        return copy(roomInput = value, roomInputRevision = roomInputRevision + 1, roomPreviewId = null,
            roomPreviewHint = "", roomTitle = if (keepManual) roomTitle else "",
            roomAnchor = if (keepManual) roomAnchor else "", titleEdited = keepManual && titleEdited,
            anchorEdited = keepManual && anchorEdited)
    }

    fun applyRoomPreview(revision: Long, preview: RoomPreview?): CreateDraft {
        if (mode != RoomMode.NEW || !inputsEnabled || roomInputRevision != revision) return this
        val title = if (titleEdited || roomTitle.isNotBlank()) roomTitle else preview?.title.orEmpty().take(64)
        val anchor = if (anchorEdited || roomAnchor.isNotBlank()) roomAnchor else preview?.anchor_name.orEmpty().take(64)
        return copy(roomTitle = title, roomAnchor = anchor, roomPreviewId = preview?.room_id,
            roomPreviewHint = when {
                title.isBlank() && anchor.isBlank() -> "未识别到名称，可直接保存直播间，也可以手动填写。"
                title.isBlank() || anchor.isBlank() -> "部分名称未识别，不影响保存。"
                else -> ""
            })
    }

    fun editRoomTitle(value: String): CreateDraft =
        if (!inputsEnabled || mode != RoomMode.NEW) this else copy(roomTitle = value.take(64), titleEdited = true)

    fun editRoomAnchor(value: String): CreateDraft =
        if (!inputsEnabled || mode != RoomMode.NEW) this else copy(roomAnchor = value.take(64), anchorEdited = true)

    fun editName(value: String): CreateDraft = if (!inputsEnabled) this else copy(name = value)

    fun editAnchor(id: Int?): CreateDraft = if (!inputsEnabled) this else copy(anchorVoiceId = id)

    fun editAssistant(id: Int?): CreateDraft = if (!inputsEnabled || id == null) this else copy(assistantVoiceId = id)

    fun editDanmakuSource(value: String): CreateDraft = if (!inputsEnabled) this else copy(danmakuSource = value)

    fun fillDefaultVoices(readyVoiceIds: List<Int>): CreateDraft {
        if (busy || readyVoiceIds.isEmpty()) return this
        val anchor = anchorVoiceId ?: readyVoiceIds.first()
        val assistant = assistantVoiceId ?: readyVoiceIds.first()
        return copy(anchorVoiceId = anchor, assistantVoiceId = assistant)
    }

    /** 发起保存：仅 NEW 模式且非忙碌时可进入 Saving。 */
    fun requestSave(): CreateDraft? {
        if (!canSaveRoom) return null
        return copy(stage = SubmitStage.Saving)
    }

    /** 发起创建：必须先有已选/已保存的直播间和主播音色；NEW 未保存草稿不得误用旧选择。 */
    fun requestCreate(): CreateDraft? {
        if (!canCreate) return null
        return copy(stage = SubmitStage.Creating)
    }

    /** 保存成功：新房间自动选中，清空新房间输入并切回已有选择。 */
    fun onSaveSuccess(roomId: Int): CreateDraft = copy(
        mode = RoomMode.EXISTING,
        selectedRoomId = roomId,
        roomInput = "",
        roomTitle = "",
        roomAnchor = "",
        roomInputRevision = roomInputRevision + 1, roomPreviewId = null, roomPreviewHint = "",
        titleEdited = false, anchorEdited = false,
        stage = SubmitStage.Idle,
    )

    /** 保存失败：保留 NEW 模式与输入，不能误用之前选过的旧房间。 */
    fun onSaveFailure(): CreateDraft = copy(
        mode = RoomMode.NEW,
        selectedRoomId = null,
        stage = SubmitStage.Idle,
    )

    fun onCreateSuccess(): CreateDraft = copy(stage = SubmitStage.Idle)

    /** 创建已知失败：回 Idle 可重试，保留已选房间与本轮输入。 */
    fun onCreateFailure(): CreateDraft = copy(stage = SubmitStage.Idle)

    /** 已创建任务但启动失败。 */
    fun onCreatePartial(taskId: Int, taskName: String): CreateDraft =
        copy(stage = SubmitStage.PartialCreated(taskId, taskName))

    /** 创建请求结果未知（超时/断网）。 */
    fun onCreateUnknown(baseTaskIds: Set<Int>, expectation: TaskCreateExpectation?): CreateDraft =
        copy(stage = SubmitStage.Unknown(baseTaskIds.toSet(), expectation))

    /**
     * 刷新列表后核对：
     * - 没有服务端请求标识或明确成功响应时，不自动删除草稿；
     * - 无论有没有新增任务、是否恰好有一个字段匹配的任务，都转 NeedsReview 保留草稿；
     * - matchingTaskIds 只用于提示“可能已创建”，必须由用户在任务管理人工核对处理。
     */
    fun resolveUnknown(currentTasks: List<LiveTaskOut>): CreateDraft {
        val unknown = stage as? SubmitStage.Unknown ?: return this
        val newTasks = currentTasks.filterNot { it.id in unknown.baseTaskIds }
        val expected = unknown.expectation
        val matches = if (expected == null) emptyList() else newTasks.filter(expected::matches)
        return copy(stage = SubmitStage.NeedsReview(newTasks.map { it.id }, matches.map { it.id }))
    }

    /** 新建任务默认回到人工弹幕来源，不沿用上一轮的真实来源。 */
    fun freshAfterLeaving(): CreateDraft = CreateDraft()

    /** 用户已人工核对任务列表并明确确认仍要重试：仅允许从待核对转回可提交。 */
    fun confirmReview(): CreateDraft = if (stage is SubmitStage.NeedsReview) copy(stage = SubmitStage.Idle) else this
}