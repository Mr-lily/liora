package app.liora.selfhost.ui.screen

import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.ScheduleConfig
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HomePolicyTest {

    @Test fun homeCheckRequiresPermissionsAndBackgroundAccess() {
        val ready = app.liora.selfhost.device.DeviceReport(
            manufacturer = "", brand = "", model = "", release = "", sdkInt = 35, vendor = "",
            overlayAllowed = true, notificationsEnabled = true,
            ignoringBatteryOptimizations = true, backgroundRestricted = false,
        )
        assertEquals("已就绪", HomePolicy.checkLabel(ready))
        assertEquals("待授权", HomePolicy.checkLabel(ready.copy(overlayAllowed = false, backgroundRestricted = true)))
        assertEquals("待授权", HomePolicy.checkLabel(ready.copy(notificationsEnabled = false)))
        assertEquals("待检查", HomePolicy.checkLabel(ready.copy(backgroundRestricted = true)))
        assertEquals("待检查", HomePolicy.checkLabel(ready.copy(ignoringBatteryOptimizations = false)))
    }

    @Test fun sourceLabelDoesNotMisrepresentInheritedOrUnknownSources() {
        assertEquals("人工补录", HomePolicy.sourceLabel("manual"))
        assertEquals("授权弹幕", HomePolicy.sourceLabel("authorized_push"))
        assertEquals("跟随服务端", HomePolicy.sourceLabel(""))
        assertEquals("其他来源", HomePolicy.sourceLabel("unknown"))
    }

    private fun task(id: Int, name: String = "任务$id", status: String = "idle") = LiveTaskOut(
        id = id,
        room_id = 100 + id,
        name = name,
        status = status,
        anchor_voice_id = 1,
        assistant_voice_id = 2,
        schedule_config = ScheduleConfig(danmaku_source = "manual"),


        createdAt = "",
    )

    @Test
    fun `最近使用排序把最近任务放前 未出现的保持原顺序`() {
        val tasks = listOf(task(1), task(2), task(3), task(4))
        val sorted = HomePolicy.sortTasksByRecent(tasks, listOf(3, 1))
        assertEquals(listOf(3, 1, 2, 4), sorted.map { it.id })
        assertEquals(listOf(1, 2, 3, 4), HomePolicy.sortTasksByRecent(tasks, emptyList()).map { it.id })
    }

    @Test
    fun `选中任务解析 优先保存项 其次最近 最后第一个`() {
        val tasks = listOf(task(1), task(2))
        assertEquals(2, HomePolicy.resolveSelection(tasks, 2, listOf(1, 2)))
        assertEquals(2, HomePolicy.resolveSelection(tasks, 99, listOf(2, 1)))
        assertEquals(2, HomePolicy.resolveSelection(tasks, null, listOf(99, 2)))
        assertEquals(1, HomePolicy.resolveSelection(tasks, null, listOf(99)))
        assertNull(HomePolicy.resolveSelection(emptyList(), 1, listOf(1)))
    }

    @Test
    fun `最近列表去重并限制长度`() {
        assertEquals(listOf(3, 1, 2), HomePolicy.updateRecent(listOf(1, 2, 3), 3, limit = 5))
        assertEquals(listOf(1, 2), HomePolicy.updateRecent(listOf(1, 2, 3), 1, limit = 2))
    }

    @Test
    fun `手机号脱敏与空值兜底`() {
        assertEquals("000****1000", HomePolicy.maskPhone("00000001000"))
        assertEquals("已登录管理员", HomePolicy.maskPhone(null))
        assertEquals("已登录管理员", HomePolicy.maskPhone("  "))
        assertEquals("12345", HomePolicy.maskPhone("12345"))
    }

    @Test
    fun `运行中或本机播报中的任务不可删除`() {
        val idle = task(1, status = "idle")
        val running = task(2, status = "running")
        val paused = task(3, status = "paused")
        assertTrue(HomePolicy.canDeleteTask(idle, null, false))
        assertFalse(HomePolicy.canDeleteTask(running, null, false))
        assertFalse(HomePolicy.canDeleteTask(paused, null, false))
        assertFalse(HomePolicy.canDeleteTask(idle, idle.id, true))
        assertTrue(HomePolicy.canDeleteTask(idle, 99, true))
    }

    @Test
    fun `会话活动相位判断`() {
        assertTrue(HomePolicy.isSessionActive("CONNECTING"))
        assertTrue(HomePolicy.isSessionActive("LIVE"))
        assertTrue(HomePolicy.isSessionActive("PAUSED"))
        assertFalse(HomePolicy.isSessionActive("IDLE"))
        assertFalse(HomePolicy.isSessionActive("STOPPED"))
    }

    @Test
    fun `本地草稿 JSON 往返且忽略未知字段`() {
        val drafts = listOf(
            LocalTaskDraft(
                id = "draft-1",
                name = "周末直播",
                mode = HomePolicy.MODE_NEW,
                roomInput = "https://example.com/live/1",
                roomTitle = "示例景区",
                roomAnchor = "小周",
                anchorVoiceId = 2,
                assistantVoiceId = 3,
                danmakuSource = HomePolicy.DANMAKU_AUTHORIZED,
                updatedAt = 1234L,
                needsReview = true,
            ),
            LocalTaskDraft(id = "draft-2"),
        )
        val encoded = DraftCodec.encode(drafts)
        assertEquals(drafts, DraftCodec.decode(encoded))
        assertEquals(emptyList<LocalTaskDraft>(), DraftCodec.decode(null))
        assertEquals(emptyList<LocalTaskDraft>(), DraftCodec.decode("not-json"))
        assertTrue(DraftCodec.decode("""[{"id":"x","unknown":1}]""").single().id == "x")
        // 旧版本草稿没有 needsReview 字段时按普通草稿处理，新版本必须把待核对标记持久化。
        assertFalse(DraftCodec.decode("""[{"id":"old"}]""").single().needsReview)
        assertTrue(DraftCodec.decode(encoded).single { it.id == "draft-1" }.needsReview)
    }

    @Test
    fun `直播间展示优先平台房号而不是内部任务房间 ID`() {
        val task = task(1) // 内部 room_id = 101
        val room = app.liora.selfhost.network.LiveRoomOut(id = 101, room_id = "12345", title = "示例景区")
        assertEquals("12345", HomePolicy.platformRoomNumber(task, listOf(room)))
        assertEquals("直播间 #12345 · 示例景区", HomePolicy.roomLabel(task, listOf(room)))
        assertEquals("未加载", HomePolicy.platformRoomNumber(task, emptyList()))
        assertEquals("直播间资料未加载", HomePolicy.roomLabel(task, emptyList()))
        assertFalse(HomePolicy.roomLabel(task, emptyList()).contains("101"))
    }

    @Test
    fun `草稿预览文案兜底且不把内部房间ID当平台房号`() {
        val room = app.liora.selfhost.network.LiveRoomOut(id = 5, room_id = "12345", title = "示例景区")
        assertEquals("未命名任务", HomePolicy.draftNamePreview(LocalTaskDraft(id = "a")))
        assertEquals("未选直播间", HomePolicy.draftRoomPreview(LocalTaskDraft(id = "a")))
        assertEquals("未填直播间", HomePolicy.draftRoomPreview(LocalTaskDraft(id = "a", mode = HomePolicy.MODE_NEW)))
        assertEquals("直播间 #12345 · 示例景区", HomePolicy.draftRoomPreview(LocalTaskDraft(id = "a", selectedRoomId = 5), listOf(room)))
        assertEquals("直播间资料未加载", HomePolicy.draftRoomPreview(LocalTaskDraft(id = "a", selectedRoomId = 5)))
        assertEquals("示例景区", HomePolicy.draftRoomPreview(LocalTaskDraft(id = "a", roomTitle = "示例景区")))
        assertFalse(HomePolicy.draftRoomPreview(LocalTaskDraft(id = "a", selectedRoomId = 5)).contains("#5"))
    }

    @Test
    fun `复制任务保留空白弹幕来源与全部播报配置与行业字段`() {
        val config = ScheduleConfig(
            assistant_switch_probability = 0.25,
            danmaku_source = "",
            danmaku_off_library_seconds = 12.5,
            danmaku_websearch = false,
        )
        val source = LiveTaskOut(
            id = 7,
            room_id = 101,
            name = "源任务",
            status = "idle",
            anchor_voice_id = 1,
            assistant_voice_id = 2,
            schedule_config = config,


            industry = "文旅",
            createdAt = "",
        )
        val payload = HomePolicy.duplicateTaskCreate(source)
        assertEquals("源任务 副本", payload.name)
        assertEquals(101, payload.room_id)
        assertEquals("", payload.schedule_config.danmaku_source)
        assertEquals(0.25, payload.schedule_config.assistant_switch_probability, 0.0)
        assertEquals(12.5, payload.schedule_config.danmaku_off_library_seconds, 0.0)
        assertEquals(false, payload.schedule_config.danmaku_websearch)


        assertEquals("文旅", payload.industry)
    }
}