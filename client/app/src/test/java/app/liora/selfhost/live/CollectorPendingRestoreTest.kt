package app.liora.selfhost.live

import app.liora.selfhost.data.AuthSnapshot
import app.liora.selfhost.data.CollectorAuthSource
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.CollectorActionResponse
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException
import java.lang.reflect.Proxy
import java.util.Collections
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class CollectorPendingRestoreTest {
    private val root = "https://liora.example.invalid/"
    private val phone = "00000001000"

    private class FakeAuth(var current: AuthSnapshot) : CollectorAuthSource {
        override suspend fun snapshot(): AuthSnapshot = current
    }

    private class FakeCollectorApi {
        val startTokens = Collections.synchronizedList(mutableListOf<String>())
        val cancelTokens = mutableListOf<String>()
        @Volatile var failCancels = true
        @Volatile var stopCalled = false
        @Volatile var holdNextStart = false
        val heldStartEntered = CountDownLatch(1)
        val releaseHeldStartGate = CountDownLatch(1)

        val api: AiliveApi = Proxy.newProxyInstance(
            AiliveApi::class.java.classLoader,
            arrayOf(AiliveApi::class.java),
        ) { _, method, args ->
            when (method.name) {
                "startCollector" -> {
                    val token = args[1] as String
                    startTokens += token
                    if (startTokens.size == 1) throw IOException("network lost")
                    if (holdNextStart) {
                        holdNextStart = false
                        heldStartEntered.countDown()
                        releaseHeldStartGate.await(5, TimeUnit.SECONDS)
                        CollectorActionResponse(ok = true, message = "", collecting = true, generation = 11, created = true)
                    } else {
                        CollectorActionResponse(ok = true, message = "", collecting = true, generation = 9, created = true)
                    }
                }
                "cancelCollectorStart" -> {
                    val token = args[1] as String
                    cancelTokens += token
                    if (failCancels) throw IOException("cancel failed")
                    CollectorActionResponse(ok = true, message = "")
                }
                "stopCollector" -> {
                    stopCalled = true
                    CollectorActionResponse(ok = true, message = "", collecting = false)
                }
                "toString" -> "FakeCollectorApi"
                "hashCode" -> System.identityHashCode(this)
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        } as AiliveApi
    }

    @Test
    fun `恢复旧队列只合并待取消令牌 不清掉同代次新采集的令牌与代次`() = runTest {
        val auth = FakeAuth(AuthSnapshot(identityEpoch = 1L, root = root, token = "jwt-1", phone = phone))
        val fake = FakeCollectorApi()
        val coordinator = CollectorCoordinator.forTest(fake.api, auth)

        // 第一次启动：回包/补偿都失败，令牌 A 留在状态待取消队列；退出时按 A 身份暂存。
        val first = coordinator.startCollector(taskId = 7)
        assertTrue(first is CollectorActionOutcome.Failed)
        val tokenA = fake.startTokens.single()
        assertTrue(tokenA in coordinator.stateOf(7)!!.pendingCancelTokens)
        coordinator.parkPendingForIdentity(auth.current)
        coordinator.resetForIdentity()

        // 同号重登后，同一任务先启动新采集 B 成功。
        auth.current = AuthSnapshot(identityEpoch = 2L, root = root, token = "jwt-2", phone = phone)
        fake.failCancels = false
        val second = coordinator.startCollector(taskId = 7)
        assertTrue(second is CollectorActionOutcome.Success)
        val tokenB = fake.startTokens[1]
        val afterB = coordinator.stateOf(7)!!
        assertEquals(tokenB, afterB.activeToken)
        assertEquals(9, afterB.serverGeneration)
        assertTrue(afterB.startRequested)
        assertTrue(afterB.pendingCancelTokens.isEmpty())

        // 此时才恢复旧令牌 A：只合并待取消队列，B 的 activeToken/代次/启动标志必须保留。
        coordinator.restoreParkedPending(root, phone, epoch = 2L)
        val restored = coordinator.stateOf(7)!!
        assertEquals(setOf(tokenA), restored.pendingCancelTokens)
        assertEquals(tokenB, restored.activeToken)
        assertEquals(9, restored.serverGeneration)
        assertEquals(afterB.startRequested, restored.startRequested)
        assertEquals(afterB.busy, restored.busy)
        assertEquals(afterB.mounted, restored.mounted)
        assertTrue(restored.stopUnconfirmed)

        // 清理只按令牌取消 A，不应碰 B，也不应清掉 B 的令牌与代次。
        fake.cancelTokens.clear()
        assertTrue(coordinator.retryPendingStartCancels(taskId = 7, expectedEpoch = 2L))
        assertEquals(listOf(tokenA), fake.cancelTokens)
        val afterClean = coordinator.stateOf(7)!!
        assertTrue(afterClean.pendingCancelTokens.isEmpty())
        assertEquals(tokenB, afterClean.activeToken)
        assertEquals(9, afterClean.serverGeneration)

        // 后台停采应定向取消 B，不允许走按任务 ID 停止。
        fake.cancelTokens.clear()
        val stopped = coordinator.cancelCollectorInBackground(taskId = 7, expectedEpoch = 2L)
        assertTrue(stopped is CollectorActionOutcome.Success)
        assertEquals(listOf(tokenB), fake.cancelTokens)
        assertFalse(fake.stopCalled)
        assertNull(coordinator.stateOf(7)!!.activeToken)
    }

    @Test
    fun `跨代次恢复只停放旧任务状态 不误把其他任务的在途启动标成待取消`() = runTest {
        val auth = FakeAuth(AuthSnapshot(identityEpoch = 1L, root = root, token = "jwt-1", phone = phone))
        val fake = FakeCollectorApi()
        val coordinator = CollectorCoordinator.forTest(fake.api, auth)

        // 旧身份 epoch 1：任务 7 启动/补偿失败，状态记录旧令牌 A；退出时暂存 A，但保留任务 7 的 epoch 1 状态。
        assertTrue(coordinator.startCollector(taskId = 7) is CollectorActionOutcome.Failed)
        val tokenA = fake.startTokens.single()
        coordinator.parkPendingForIdentity(auth.current)
        assertEquals(1L, coordinator.stateOf(7)!!.identityEpoch)

        // 切到同服务器同账号的 epoch 2，任务 9 的启动 C 进入等待回包状态。
        auth.current = AuthSnapshot(identityEpoch = 2L, root = root, token = "jwt-2", phone = phone)
        fake.failCancels = false
        fake.holdNextStart = true
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        var startC: CollectorActionOutcome? = null
        try {
            val jobC = scope.launch { startC = coordinator.startCollector(taskId = 9) }
            assertTrue(fake.heldStartEntered.await(5, TimeUnit.SECONDS))
            val tokenC = fake.startTokens.last()
            assertTrue(coordinator.stateOf(9)!!.pendingCancelTokens.isEmpty())

            // 先恢复任务 7 的旧队列（触发跨代次分支），此时 C 仍在途，不能被顺手暂存。
            coordinator.restoreParkedPending(root, phone, epoch = 2L)

            // 放行 C 正常成功。
            fake.releaseHeldStartGate.countDown()
            jobC.join()
            assertTrue(startC is CollectorActionOutcome.Success)
            val afterC = coordinator.stateOf(9)!!
            assertEquals(tokenC, afterC.activeToken)
            assertTrue(afterC.pendingCancelTokens.isEmpty())

            // 再恢复一次队列，C 不得被塞进待取消队列。
            coordinator.restoreParkedPending(root, phone, epoch = 2L)
            val finalC = coordinator.stateOf(9)!!
            assertEquals(tokenC, finalC.activeToken)
            assertTrue(finalC.pendingCancelTokens.isEmpty())

            // 清理任务 7 旧令牌 A；任务 9 的 C 从未被发送定向取消，仍是当前活动令牌。
            fake.cancelTokens.clear()
            assertTrue(coordinator.retryPendingStartCancels(taskId = 7, expectedEpoch = 2L))
            assertEquals(listOf(tokenA), fake.cancelTokens)
            fake.cancelTokens.clear()
            assertTrue(coordinator.retryPendingStartCancels(taskId = 9, expectedEpoch = 2L))
            assertTrue(fake.cancelTokens.isEmpty())
            assertEquals(tokenC, coordinator.stateOf(9)!!.activeToken)
            assertFalse(fake.stopCalled)
        } finally {
            scope.cancel()
        }
    }
}