package app.liora.selfhost.live

import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.CollectorAuthSource
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.ScheduleConfig
import java.io.IOException
import java.lang.reflect.Proxy
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.*
import org.junit.Test

/** The same coordinator used by both Android components, with the real collector→Retrofit start adapter. */
@OptIn(ExperimentalCoroutinesApi::class)
class PreparedBroadcastTest {
    private class Rig(scope: CoroutineScope, source: String = "authorized_push") {
        var epoch = 4L
        var task = LiveTaskOut(7, 3, "样例", "stopped", 1, 2, ScheduleConfig(danmaku_source = source), createdAt = "")
        var active = false
        val calls = mutableListOf<String>()
        val attached = mutableListOf<LiveTaskOut>()
        val starts = mutableListOf<Pair<Long, Boolean>>()
        var gate: CompletableDeferred<Unit>? = null
        var lost = false
        var badAttach = false
        val api = Proxy.newProxyInstance(AiliveApi::class.java.classLoader, arrayOf(AiliveApi::class.java)) { _, method, args ->
            calls += method.name
            when (method.name) {
                "listTasks" -> listOf(task)
                "startTask" -> {
                    starts += (args[1] as IdentityTag).epoch to (args[2] as Boolean)
                    task = task.copy(status = "running")
                    if (lost) throw IOException("lost response")
                    task
                }
                else -> error("Unexpected call: " + method.name)
            }
        } as AiliveApi
        val collector = CollectorCoordinator.forTest(api, object : CollectorAuthSource {
            override suspend fun snapshot() = AuthSnapshot(epoch, "https://local.invalid/", "test")
        })
        val prepared = PreparedBroadcast(
            scope, { epoch }, { active },
            lookup = { key ->
                gate?.await()
                api.listTasks(IdentityTag(key.identityEpoch)).firstOrNull { it.id == key.taskId }
            },
            start = { task, e, wait -> collector.startTask(task, e, waitForLive = wait).getOrThrow() },
            attach = { t, _ -> if (badAttach) throw IOException("local player"); attached += t },
        )
        var show = 0
        fun prepare(): ReadyKey = prepared.prepare(task, epoch, prepared.revision()) { show++ }!!
    }

    @Test fun homeOnlyArmsLocalWindow_manualOverlayClickStartsExactlyOnceAndPreservesSources() = runTest {
        listOf("authorized_push", "android_manual", "manual", "").forEach { source ->
            val r = Rig(this, source)
            val key = r.prepare()
            assertEquals(1, r.show)
            // Permission settings return/service recreation are window-only. The service consumes its ticket once.
            assertTrue(r.prepared.beginOverlay(key))
            assertFalse(r.prepared.beginOverlay(key))
            assertTrue(r.prepared.takeOverlay(key))
            assertFalse(r.prepared.takeOverlay(key))
            r.prepared.update(key) { it.copy(visible = true) }
            runCurrent()
            assertTrue(r.calls.isEmpty())
            assertTrue(r.attached.isEmpty())
            r.prepared.startFromOverlay(key)
            r.prepared.startFromOverlay(key)
            runCurrent()
            assertEquals(listOf("listTasks", "startTask"), r.calls)
            assertEquals(listOf(4L to false), r.starts)
            assertEquals(source, r.attached.single().schedule_config.danmaku_source)
            assertNull(r.prepared.state.value)
            r.prepared.startFromOverlay(key)
            runCurrent()
            assertEquals(1, r.starts.size)
        }
    }

    @Test fun hiddenWindowCannotStartAndVisibleWindowBlocksPageFallback() = runTest {
        val r = Rig(this)
        val key = r.prepare()
        r.prepared.startFromOverlay(key)
        runCurrent()
        assertTrue(r.calls.isEmpty())
        r.prepared.update(key) { it.copy(visible = true) }
        r.prepared.startFromPage(key)
        runCurrent()
        assertTrue(r.calls.isEmpty())
        r.prepared.update(key) { it.copy(visible = false) }
        r.prepared.startFromOverlay(key)
        runCurrent()
        assertTrue(r.calls.isEmpty())
        r.prepared.startFromPage(key)
        runCurrent()
        assertEquals(1, r.starts.size)
    }

    @Test fun permissionDeniedOrHiddenStaysSilent_pageCanExplicitlyStart() = runTest {
        val r = Rig(this)
        val key = r.prepare()
        r.prepared.update(key) { it.copy(visible = false, opening = false, message = "未授权") }
        runCurrent()
        assertTrue(r.calls.isEmpty())
        r.prepared.startFromPage(key)
        runCurrent()
        assertEquals(1, r.attached.size)
    }

    @Test fun cancelledSwitchedAndProcessLostTicketsCannotRearm() = runTest {
        val r = Rig(this)
        val old = r.prepare()
        assertTrue(r.prepared.beginOverlay(old))
        r.prepared.cancel(old)
        assertFalse(r.prepared.takeOverlay(old))
        val next = r.prepare()
        r.prepared.startFromPage(old)
        Rig(this).prepared.startFromPage(next)
        r.epoch++
        r.prepared.startFromPage(next)
        runCurrent()
        assertTrue(r.calls.isEmpty())
        assertNull(r.prepared.state.value)
    }

    @Test fun delayedPrepareAfterIdentityCleanupCannotArm() = runTest {
        val r = Rig(this)
        val n = r.prepared.revision()
        r.prepared.invalidate()
        assertNull(r.prepared.prepare(r.task, r.epoch, n) { fail() })
        assertTrue(r.calls.isEmpty())
    }

    @Test fun remoteRunStartedWhilePreparedAttachesWithoutNewStart() = runTest {
        for (status in listOf("running", "paused")) {
            val r = Rig(this)
            val key = r.prepare()
            r.task = r.task.copy(status = status)
            r.prepared.startFromPage(key)
            runCurrent()
            assertEquals(listOf("listTasks"), r.calls)
            assertEquals(status, r.attached.single().status)
        }
    }

    @Test fun lostStartResponseOrFailedAttachOnlyChecksRemoteNoSecondPost() = runTest {
        for (network in listOf(false, true)) {
            val r = Rig(this)
            val key = r.prepare()
            r.lost = network
            r.badAttach = !network
            r.prepared.startFromPage(key)
            runCurrent()
            assertEquals(ReadyStage.CHECK, r.prepared.state.value?.stage)
            r.lost = false
            r.badAttach = false
            r.prepared.startFromPage(key)
            runCurrent()
            assertEquals(1, r.starts.size)
            assertEquals(1, r.attached.size)
        }
    }

    @Test fun afterUnknownStoppedIsOnlyRearmed_explicitSecondPressRequired() = runTest {
        val r = Rig(this)
        val key = r.prepare()
        r.lost = true
        r.prepared.startFromPage(key)
        runCurrent()
        r.task = r.task.copy(status = "stopped")
        r.lost = false
        r.prepared.startFromPage(key)
        runCurrent()
        assertEquals(1, r.starts.size)
        assertEquals(ReadyStage.READY, r.prepared.state.value?.stage)
        r.prepared.startFromPage(key)
        runCurrent()
        assertEquals(2, r.starts.size)
    }

    @Test fun staleLookupAfterSwitchCannotStartAnotherTask() = runTest {
        val r = Rig(this)
        val old = r.prepare()
        r.gate = CompletableDeferred()
        r.prepared.startFromPage(old)
        runCurrent()
        r.prepared.invalidate()
        r.epoch++
        r.task = r.task.copy(id = 8)
        val next = r.prepare()
        r.gate!!.complete(Unit)
        runCurrent()
        assertEquals(next, r.prepared.state.value?.key)
        assertTrue(r.starts.isEmpty())
        assertTrue(r.attached.isEmpty())
    }
}
