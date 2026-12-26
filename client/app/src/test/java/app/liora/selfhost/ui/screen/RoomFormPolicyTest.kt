package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.ScheduleConfig
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class RoomFormPolicyTest {
    private fun draftWithRoom() = CreateDraft(
        mode = RoomMode.EXISTING,
        selectedRoomId = 10,
        anchorVoiceId = 1,
        assistantVoiceId = 2,
        name = "测试任务",
    )

    private val expectation = TaskCreateExpectation(
        roomId = 10,
        name = "测试任务",
        anchorVoiceId = 1,
        assistantVoiceId = 2,
        danmakuSource = "manual",
    )

    private fun task(
        id: Int,
        name: String = "测试任务",
        roomId: Int = 10,
        anchor: Int? = 1,
        assistant: Int? = 2,
        source: String = "manual",
    ) = LiveTaskOut(
        id = id,
        room_id = roomId,
        name = name,
        status = "idle",
        anchor_voice_id = anchor,
        assistant_voice_id = assistant,
        schedule_config = ScheduleConfig(danmaku_source = source),


        createdAt = "",
    )

    @Test
    fun `saving freezes create and all edits`() {
        val draft = CreateDraft(mode = RoomMode.NEW, roomInput = "https://live.douyin.com/123")
        val saving = draft.requestSave()
        assertNotNull(saving)
        assertEquals(SubmitStage.Saving, saving!!.stage)
        assertTrue(saving.busy)
        assertFalse(saving.inputsEnabled)
        assertFalse(saving.canSaveRoom)
        assertFalse(saving.canCreate)
        // 保存进行中：创建必须被拒绝；所有编辑入口原样返回
        assertNull(saving.requestCreate())
        assertEquals(saving, saving.switchMode(RoomMode.EXISTING))
        assertEquals(saving, saving.editRoomInput("123"))
        assertEquals(saving, saving.editName("改名"))
        assertEquals(saving, saving.editDanmakuSource("authorized_push"))
        assertEquals(saving, saving.editAnchor(9))
    }

    @Test
    fun `creating freezes save and selection in both directions`() {
        val creating = draftWithRoom().requestCreate()
        assertNotNull(creating)
        assertEquals(SubmitStage.Creating, creating!!.stage)
        assertTrue(creating.busy)
        assertFalse(creating.canSaveRoom)
        assertFalse(creating.canCreate)
        assertEquals(creating, creating.switchMode(RoomMode.NEW))
        assertEquals(creating, creating.selectRoom(11))
        assertNull(CreateDraft(mode = RoomMode.NEW, roomInput = "123", stage = SubmitStage.Creating).requestSave())
        // 再次点创建不会发出第二个请求
        assertNull(creating.requestCreate())
    }

    @Test
    fun `create requires saved room and anchor voice while assistant is optional`() {
        assertFalse(CreateDraft(mode = RoomMode.EXISTING, selectedRoomId = null, anchorVoiceId = 1).canCreate)
        assertFalse(CreateDraft(mode = RoomMode.EXISTING, selectedRoomId = 10, anchorVoiceId = null).canCreate)
        assertTrue(CreateDraft(mode = RoomMode.EXISTING, selectedRoomId = 10, anchorVoiceId = 1).canCreate)
        // NEW 模式即使带着旧选择也不允许创建，必须保存成功后才选中
        val newDraft = draftWithRoom().switchMode(RoomMode.NEW)
        assertNull(newDraft.selectedRoomId)
        assertFalse(newDraft.canCreate)
        assertNull(newDraft.requestCreate())
    }

    @Test
    fun `switching to new clears old selection and switching back clears new inputs`() {
        val newDraft = draftWithRoom().switchMode(RoomMode.NEW)
        assertNull(newDraft.selectedRoomId)
        val edited = newDraft.editRoomInput("123").editRoomTitle("名").editRoomAnchor("主播")
        assertEquals("123", edited.roomInput)
        val back = edited.switchMode(RoomMode.EXISTING)
        assertEquals("", back.roomInput)
        assertEquals("", back.roomTitle)
        assertEquals("", back.roomAnchor)
        assertNull(back.selectedRoomId)
    }

    @Test
    fun `save success selects saved room and enables create`() {
        val saving = CreateDraft(mode = RoomMode.NEW, roomInput = "123", anchorVoiceId = 1).requestSave()!!
        val saved = saving.onSaveSuccess(77)
        assertEquals(RoomMode.EXISTING, saved.mode)
        assertEquals(77, saved.selectedRoomId)
        assertEquals(SubmitStage.Idle, saved.stage)
        assertEquals("", saved.roomInput)
        assertTrue(saved.canCreate)
        assertNotNull(saved.requestCreate())
    }

    @Test
    fun `save failure keeps draft but never falls back to old selection`() {
        val old = draftWithRoom().switchMode(RoomMode.NEW).editRoomInput("https://live.douyin.com/bad")
        val saving = old.requestSave()!!
        val failed = saving.onSaveFailure()
        assertEquals(RoomMode.NEW, failed.mode)
        assertNull(failed.selectedRoomId)
        assertEquals("https://live.douyin.com/bad", failed.roomInput)
        assertEquals(SubmitStage.Idle, failed.stage)
        assertFalse(failed.canCreate)
        assertNotNull(failed.requestSave())
    }

    @Test
    fun `create failure returns idle and allows one retry request`() {
        val creating = draftWithRoom().requestCreate()!!
        val failed = creating.onCreateFailure()
        assertEquals(SubmitStage.Idle, failed.stage)
        assertTrue(failed.canCreate)
        assertEquals(10, failed.selectedRoomId)
    }

    @Test
    fun `partial success is frozen until sheet closes and resets`() {
        val partial = draftWithRoom().requestCreate()!!.onCreatePartial(5, "已建任务")
        assertEquals(SubmitStage.PartialCreated(5, "已建任务"), partial.stage)
        assertTrue(partial.busy)
        assertTrue(partial.inputsEnabled.not())
        assertNull(partial.requestCreate())
        assertNull(partial.requestSave())
        // 关闭后再次打开会重置
        assertEquals(SubmitStage.Idle, partial.freshAfterLeaving().stage)
        assertFalse(partial.freshAfterLeaving().busy)
    }

    @Test
    fun `fresh draft resets danmaku source to manual instead of reusing real source`() {
        val real = draftWithRoom().editDanmakuSource("authorized_push")
        assertEquals("manual", real.freshAfterLeaving().danmakuSource)
        assertEquals(SubmitStage.Idle, real.freshAfterLeaving().stage)
    }

    @Test
    fun `unknown keeps draft busy when refresh finds no new task`() {
        val unknown = draftWithRoom().requestCreate()!!.onCreateUnknown(setOf(1, 2), expectation)
        assertTrue(unknown.busy)
        assertFalse(unknown.canCreate)
        assertNull(unknown.requestCreate())
        // 列表仍是旧集合也不等于失败：没有服务端请求标识时不得自动放行重试或删除草稿。
        val resolved = unknown.resolveUnknown(listOf(task(1, "甲"), task(2, "乙")))
        assertEquals(SubmitStage.NeedsReview(emptyList(), emptyList()), resolved.stage)
        assertTrue(resolved.busy)
        assertNull(resolved.requestCreate())
        // 刷新失败时仍未知（调用方不会调用 resolve）
        assertEquals(SubmitStage.Unknown(setOf(1, 2), expectation), unknown.stage)
    }

    @Test
    fun `unknown unique field match still requires manual review and keeps draft`() {
        val unknown = draftWithRoom().requestCreate()!!.onCreateUnknown(setOf(1, 2), expectation)
        val resolved = unknown.resolveUnknown(listOf(task(1, "甲"), task(2, "乙"), task(9, "测试任务")))
        // 即使字段完全匹配也不能自动当成创建成功并删除草稿：另一台设备可能创建了同配置任务。
        assertEquals(SubmitStage.NeedsReview(listOf(9), listOf(9)), resolved.stage)
        assertTrue(resolved.busy)
        assertNull(resolved.requestCreate())
    }

    @Test
    fun `unknown keeps draft when a new task does not match submitted task`() {
        // 别人创建的另一个任务（房间/名称/音色/弹幕来源不一致）不能被当成自己创建成功。
        val unknown = draftWithRoom().requestCreate()!!.onCreateUnknown(setOf(1, 2), expectation)
        val resolved = unknown.resolveUnknown(
            listOf(
                task(1, "甲"),
                task(2, "乙"),
                task(9, name = "别人的任务", roomId = 22, source = "authorized_push"),
            ),
        )
        val stage = resolved.stage as SubmitStage.NeedsReview
        assertEquals(listOf(9), stage.newTaskIds)
        assertEquals(emptyList<Int>(), stage.matchingTaskIds)
        assertTrue(resolved.busy)
        assertNull(resolved.requestCreate())
    }

    @Test
    fun `unknown keeps draft when multiple new tasks match and confirmation is ambiguous`() {
        val unknown = draftWithRoom().requestCreate()!!.onCreateUnknown(setOf(1, 2), expectation)
        val resolved = unknown.resolveUnknown(
            listOf(task(1, "甲"), task(2, "乙"), task(8, "测试任务"), task(9, "测试任务")),
        )
        val stage = resolved.stage as SubmitStage.NeedsReview
        assertEquals(listOf(8, 9), stage.newTaskIds)
        assertEquals(listOf(8, 9), stage.matchingTaskIds)
        assertTrue(resolved.busy)
    }

    @Test
    fun `needs review lets user edit draft fields but still blocks submit until confirmed`() {
        val unknown = draftWithRoom().requestCreate()!!.onCreateUnknown(setOf(1, 2), expectation)
        val review = unknown.resolveUnknown(listOf(task(1, "甲"), task(2, "乙")))
        assertTrue(review.inputsEnabled)
        val edited = review.editName("改过的名字").editDanmakuSource("authorized_push")
        assertEquals("改过的名字", edited.name)
        assertEquals("authorized_push", edited.danmakuSource)
        assertTrue(edited.busy)
        assertFalse(edited.canCreate)
        assertNull(edited.requestCreate())
        val confirmed = edited.confirmReview()
        assertEquals(SubmitStage.Idle, confirmed.stage)
        assertTrue(confirmed.canCreate)
        assertEquals("改过的名字", confirmed.name)
    }

    @Test
    fun `restored needs review keeps blocking submit and preserves restored flag`() {
        val restored = CreateDraft(
            mode = RoomMode.EXISTING,
            selectedRoomId = 10,
            anchorVoiceId = 1,
            stage = SubmitStage.NeedsReview(restored = true),
        )
        assertTrue(restored.busy)
        assertTrue(restored.inputsEnabled)
        assertFalse(restored.canCreate)
        assertNull(restored.requestCreate())
        assertEquals(SubmitStage.NeedsReview(restored = true), restored.editName("x").stage)
        assertEquals(SubmitStage.Idle, restored.confirmReview().stage)
    }

    @Test
    fun `only explicit 4xx counts as definite create failure`() {
        val body = "bad".toResponseBody()
        assertTrue(isDefiniteCreateFailure(retrofit2.HttpException(retrofit2.Response.error<Any>(400, body))))
        assertTrue(isDefiniteCreateFailure(retrofit2.HttpException(retrofit2.Response.error<Any>(409, "conflict".toResponseBody()))))
        assertFalse(isDefiniteCreateFailure(retrofit2.HttpException(retrofit2.Response.error<Any>(500, "server".toResponseBody()))))
        assertFalse(isDefiniteCreateFailure(java.net.SocketTimeoutException()))
        assertFalse(isDefiniteCreateFailure(java.io.IOException()))
    }

    @Test
    fun `default voices fill only when absent`() {
        val draft = CreateDraft(mode = RoomMode.EXISTING, selectedRoomId = 10, anchorVoiceId = 5)
        val filled = draft.fillDefaultVoices(listOf(1, 2))
        assertEquals(5, filled.anchorVoiceId)
        assertEquals(1, filled.assistantVoiceId)
        val noVoices = draft.fillDefaultVoices(emptyList())
        assertEquals(draft, noVoices)
        // 助播不允许被置空覆盖
        assertEquals(2, draft.copy(assistantVoiceId = 2).editAssistant(null).assistantVoiceId)
    }
}