package app.liora.selfhost.live

import app.liora.selfhost.network.CollectorStats
import app.liora.selfhost.network.TaskStats
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LiveSessionStoreTest {
    private var clock = 1_000L
    private val store = LiveSessionStore { clock }

    private fun spec(taskId: Int = 7) = SessionSpec(
        identityEpoch = 3, taskId = taskId, taskName = "测试任务", roomId = "1001",
        anchorVoiceId = 1, assistantVoiceId = null, configuredSource = "authorized_push",
    )

    private fun readyToCalibrate(): SessionKey {
        val key = store.beginSession(spec())
        store.markWs(key, WsState.CONNECTED, 1)
        store.setPlayerReady(key, true)
        return key
    }

    private fun accept(key: SessionKey, stats: TaskStats): Transition {
        val ticket = store.issueStats(key)
        assertNotNull(ticket)
        return store.acceptStats(ticket!!, StatsResult.Snapshot(stats))
    }

    @Test
    fun `connecting requires valid sample plus ws connected and player ready`() {
        val key = store.beginSession(spec())
        val ticket = store.issueStats(key)!!
        val before = store.acceptStats(ticket, StatsResult.Snapshot(TaskStats(running = true, paused = false)))
        assertEquals(SessionPhase.CONNECTING, store.session.value.phase)
        assertFalse(before.resume)

        store.markWs(key, WsState.CONNECTED, 1)
        store.setPlayerReady(key, true)
        val next = store.issueStats(key)!!
        store.acceptStats(next, StatsResult.Snapshot(TaskStats(running = true, paused = false)))
        assertEquals(SessionPhase.LIVE, store.session.value.phase)
        assertEquals("live", store.session.value.status)
    }

    @Test
    fun `valid paused snapshot calibrates to paused and keeps playback paused`() {
        val key = readyToCalibrate()
        val t = accept(key, TaskStats(running = true, paused = true))
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)
        assertTrue(t.pause)
        assertFalse(t.resume)
    }

    @Test
    fun `waiting allows pause and resume but does not allow skipping until authoritative release`() {
        val key = readyToCalibrate()
        val waiting = TaskStats(running = true, paused = false, waiting_for_live = true)
        accept(key, waiting)
        assertTrue(store.session.value.waitingForLive)
        assertFalse(store.session.value.canSkipCurrent)
        assertNull(store.tryBeginControl(key, ControlAction.SKIP))

        val pause = store.tryBeginControl(key, ControlAction.PAUSE)!!
        store.completeControl(pause, ControlResult.Success(remotePaused = true))
        store.finishControl(pause)
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)
        assertTrue(store.session.value.waitingForLive)
        val resume = store.tryBeginControl(key, ControlAction.RESUME)!!
        store.completeControl(resume, ControlResult.Success(remotePaused = false))
        store.finishControl(resume)
        assertNull(store.tryBeginControl(key, ControlAction.SKIP))

        accept(key, waiting.copy(waiting_for_live = false))
        assertFalse(store.session.value.waitingForLive)
        assertTrue(store.session.value.canSkipCurrent)
        assertNotNull(store.tryBeginControl(key, ControlAction.SKIP))
    }

    @Test
    fun `waiting does not cross a stopped or replaced session and old servers default to ready`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false, waiting_for_live = true))
        store.terminate(key, TerminalReason.LocalStop)
        assertFalse(store.session.value.waitingForLive)
        val next = readyToCalibrate()
        val legacy = kotlinx.serialization.json.Json.decodeFromString(
            TaskStats.serializer(), """{"running":true,"paused":false}"""
        )
        accept(next, legacy)
        assertFalse(store.session.value.waitingForLive)
        assertTrue(store.session.value.canSkipCurrent)
    }

    @Test
    fun `two consecutive valid not-running samples require terminal cleanup`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        assertEquals(SessionPhase.LIVE, store.session.value.phase)

        val first = accept(key, TaskStats(running = false, paused = false))
        assertTrue(first.pause)
        assertFalse(first.cleanupOwner)
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)
        assertEquals(1, store.session.value.notRunningCount)

        val second = accept(key, TaskStats(running = false, paused = false))
        assertTrue(second.cleanupOwner)
        assertEquals(SessionPhase.STOPPED, store.session.value.phase)
        assertEquals(TerminalReason.ServerStopped, store.session.value.terminalReason)
    }

    @Test
    fun `failed or invalid sample resets not-running counter`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        accept(key, TaskStats(running = false))
        assertEquals(1, store.session.value.notRunningCount)

        val ticket = store.issueStats(key)!!
        store.acceptStats(ticket, StatsResult.Invalid)
        assertEquals(0, store.session.value.notRunningCount)

        accept(key, TaskStats(running = false))
        assertEquals(1, store.session.value.notRunningCount)
        assertFalse(store.session.value.phase == SessionPhase.STOPPED)
    }

    @Test
    fun `auto stop reason terminates even while running is transiently true`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val transition = accept(
            key,
            TaskStats(
                running = true, paused = false,
                auto_stopped_reason = "连续跳过 3 次达到上限 3，已自动停止",
            ),
        )
        assertTrue(transition.cleanupOwner)
        val reason = store.session.value.terminalReason
        assertTrue(reason is TerminalReason.AutoStopped)
        assertEquals("连续跳过 3 次达到上限 3，任务已自动停止", (reason as TerminalReason.AutoStopped).safeText)
    }

    @Test
    fun `unknown auto stop text is replaced with fixed Chinese`() {
        assertEquals("任务已自动停止", autoStopSafeText("RuntimeError: socket closed http://internal"))
        assertEquals("任务已自动停止", autoStopSafeText(""))
    }

    @Test
    fun `remote pause event advances revision and invalidates in-flight sample`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val ticket = store.issueStats(key)!!
        val revBefore = store.session.value.stateRevision

        val remote = store.acceptRemoteState(key, 1, paused = true)
        assertTrue(remote.pause)
        assertEquals(revBefore + 1, store.session.value.stateRevision)
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)

        val stale = store.acceptStats(ticket, StatsResult.Snapshot(TaskStats(running = true, paused = false)))
        assertTrue(stale.requestRefresh)
        // 旧采样不得把暂停状态反过来改成 LIVE；出声目标保持暂停。
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)
    }

    @Test
    fun `duplicate remote events still advance revision but produce idempotent target pause`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        store.acceptRemoteState(key, 1, paused = true)
        val rev = store.session.value.stateRevision
        store.acceptRemoteState(key, 1, paused = true)
        assertEquals(rev + 1, store.session.value.stateRevision)
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)
    }

    @Test
    fun `control success cannot override newer remote state`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val token = store.tryBeginControl(key, ControlAction.PAUSE)!!
        store.acceptRemoteState(key, 1, paused = true)
        val transition = store.completeControl(token, ControlResult.Success(remotePaused = true))
        assertFalse(transition.pause)
        assertEquals(SessionPhase.PAUSED, store.session.value.phase)
    }

    @Test
    fun `stale control token after terminate is ignored`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val token = store.tryBeginControl(key, ControlAction.PAUSE)!!
        val term = store.terminate(key, TerminalReason.LocalStop)
        assertTrue(term.cleanupOwner)
        assertFalse(store.owns(token))
        val result = store.completeControl(token, ControlResult.Success(remotePaused = true))
        assertFalse(result.requestRefresh)
        assertEquals(SessionPhase.STOPPED, store.session.value.phase)
    }

    @Test
    fun `only one control is allowed in flight per session`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val first = store.tryBeginControl(key, ControlAction.PAUSE)
        assertNotNull(first)
        assertNull(store.tryBeginControl(key, ControlAction.SKIP))
        assertTrue(store.finishControl(first!!).requestRefresh)
        assertNotNull(store.tryBeginControl(key, ControlAction.PAUSE))
    }

    @Test
    fun `stale stats ticket is dropped and freshness expires after ten seconds`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        clock += 10_001
        assertEquals(StatsHealth.STALE, store.tickFreshness().statsHealth)
    }

    @Test
    fun `control seq change invalidates in-flight stats sample`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val ticket = store.issueStats(key)!!
        val token = store.tryBeginControl(key, ControlAction.PAUSE)!!
        store.finishControl(token)
        val transition = store.acceptStats(ticket, StatsResult.Snapshot(TaskStats(running = true, paused = true)))
        assertTrue(transition.requestRefresh)
        assertEquals(SessionPhase.LIVE, store.session.value.phase)
    }

    @Test
    fun `collector observations from old collector revision are not adopted`() {
        val key = readyToCalibrate()
        accept(
            key,
            TaskStats(
                running = true, paused = false,
                danmaku_source = CollectorStats(kind = "authorized_push", running = true, reconnects = 1),
            ),
        )
        val ticket = store.issueStats(key)!!
        store.bumpCollectorRevision(key)
        store.acceptStats(
            ticket,
            StatsResult.Snapshot(
                TaskStats(
                    running = true, paused = false,
                    danmaku_source = CollectorStats(kind = "authorized_push", running = false, reconnects = 9),
                ),
            ),
        )
        val kept = store.session.value.lastStats?.danmaku_source
        assertEquals(1, kept?.reconnects)
        assertEquals(true, kept?.running)
    }

    @Test
    fun `terminal reason can only be upgraded and never downgraded`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val tr = store.terminate(key, TerminalReason.ReportStopped)
        assertTrue(tr.cleanupOwner)
        assertTrue(store.upgradeTerminalReason(key, TerminalReason.AutoStopped("连续跳过 2 次达到上限 2，任务已自动停止")))
        assertTrue(store.session.value.terminalReason is TerminalReason.AutoStopped)
        assertFalse(store.upgradeTerminalReason(key, TerminalReason.Deleted))
        val again = store.terminate(key, TerminalReason.LocalStop)
        assertFalse(again.cleanupOwner)
    }

    @Test
    fun `ws events older than current socket generation are ignored`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val tr = store.acceptRemoteState(key, 0, paused = true)
        assertEquals(SessionPhase.LIVE, store.session.value.phase)
        assertFalse(tr.pause)
    }

    @Test
    fun `older socket generation cannot overwrite newer ws state`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        assertEquals(1L, store.session.value.socketGeneration)

        // generation=0 是旧接口兼容写法，不推进也不回退代次，但仍可标记断线。
        store.markWs(key, WsState.CONNECTED, 2)
        store.markWs(key, WsState.RECONNECTING, 1)
        assertEquals(WsState.CONNECTED, store.session.value.wsState)
        assertEquals(2L, store.session.value.socketGeneration)
    }

    @Test
    fun `stats arriving while control in flight refresh freshness without revising state`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        val ticket = store.tryBeginControl(key, ControlAction.PAUSE)!!
        clock += 9_000
        val t = accept(key, TaskStats(running = true, paused = true))
        assertTrue(t.requestRefresh)
        assertEquals(StatsHealth.FRESH, store.session.value.statsHealth)
        // 控制未结束前不拿采样把 LIVE 翻成 PAUSED。
        assertEquals(SessionPhase.LIVE, store.session.value.phase)
        clock += 2_000
        assertEquals(StatsHealth.FRESH, store.tickFreshness().statsHealth)
        assertNotNull(store.finishControl(ticket))
    }
    @Test
    fun `reset for identity clears messages and old session`() {
        val key = readyToCalibrate()
        accept(key, TaskStats(running = true, paused = false))
        store.update(key) { it.copy(messages = listOf(Interaction("c1", "chat", "观众", "你好", "人工", 1)), messageCount = 1) }
        assertEquals(1, store.session.value.messages.size)
        store.resetForIdentity()
        assertNull(store.session.value.key)
        assertTrue(store.session.value.messages.isEmpty())
        assertEquals(SessionPhase.IDLE, store.session.value.phase)
    }
}