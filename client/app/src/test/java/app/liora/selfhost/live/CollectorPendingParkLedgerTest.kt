package app.liora.selfhost.live

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class CollectorPendingParkLedgerTest {
    private val rootA = "https://liora.example.invalid/"
    private val rootB = "https://staging.example.invalid/"
    private val phoneA = "00000001000"
    private val phoneB = "00000002000"

    private fun stamp(root: String = rootA, phone: String? = phoneA, epoch: Long = 1L) =
        CollectorIdentityStamp(root, phone, epoch)

    @Test
    fun `启动回包未到 退出 立即同号重登 保留并恢复待取消令牌`() {
        val ledger = CollectorPendingParkLedger()
        ledger.rememberIdentity(stamp())
        ledger.registerInFlight(taskId = 7, token = "tok-inflight", identity = stamp())

        // 退出：旧登录身份快照暂存，在途令牌被提取并移出在途表。
        ledger.park(stamp(epoch = 1L), emptyList())
        assertEquals(mapOf(7 to setOf("tok-inflight")), ledger.parkedFor(rootA, phoneA))

        // 立即同号重登：登录流程先用未登录快照（无手机号/无令牌）再做一次身份清理。
        ledger.park(null, emptyList())
        ledger.park(CollectorIdentityStamp(rootA, null, epoch = 2L), emptyList())

        // 第一次暂存的记录不得被未登录快照清空，登录成功后同服务器同账号可以恢复。
        assertEquals(mapOf(7 to setOf("tok-inflight")), ledger.parkedFor(rootA, phoneA))
        val restored = ledger.restore(rootA, phoneA)
        assertEquals(mapOf(7 to setOf("tok-inflight")), restored)
        assertTrue(ledger.parkedFor(rootA, phoneA).isEmpty())
        assertTrue(ledger.restore(rootA, phoneA).isEmpty())
    }

    @Test
    fun `退出暂存同时保留该身份状态里的待取消令牌`() {
        val ledger = CollectorPendingParkLedger()
        ledger.rememberIdentity(stamp(epoch = 3L))
        ledger.registerInFlight(taskId = 5, token = "tok-inflight", identity = stamp(epoch = 3L))
        val stateTokens = listOf(CollectorStatePending(taskId = 5, epoch = 3L, tokens = setOf("tok-pending")))

        ledger.park(stamp(epoch = 3L), stateTokens)

        assertEquals(mapOf(5 to setOf("tok-pending", "tok-inflight")), ledger.restore(rootA, phoneA))
    }

    @Test
    fun `换账号或换服务器不串用旧在途令牌`() {
        val ledger = CollectorPendingParkLedger()
        ledger.rememberIdentity(stamp())
        ledger.registerInFlight(taskId = 9, token = "tok-old", identity = stamp())
        ledger.park(stamp(), emptyList())

        // 另一个账号登录：不取出旧记录，原记录保留。
        assertTrue(ledger.restore(rootA, phoneB).isEmpty())
        assertEquals(mapOf(9 to setOf("tok-old")), ledger.parkedFor(rootA, phoneA))

        // 同账号换服务器登录：不取出旧记录。
        assertTrue(ledger.restore(rootB, phoneA).isEmpty())
        assertEquals(mapOf(9 to setOf("tok-old")), ledger.parkedFor(rootA, phoneA))

        // 原服务器原账号仍可恢复。
        assertEquals(mapOf(9 to setOf("tok-old")), ledger.restore(rootA, phoneA))
    }

    @Test
    fun `未登录快照不清空已暂存记录 也不会把旧在途令牌归到新身份`() {
        val ledger = CollectorPendingParkLedger()
        ledger.rememberIdentity(stamp())
        ledger.registerInFlight(taskId = 4, token = "tok-old", identity = stamp())
        ledger.park(stamp(), emptyList())

        // 换服务器流程里的未登录快照：不得覆盖已有记录。
        ledger.park(null, emptyList())
        assertEquals(mapOf(4 to setOf("tok-old")), ledger.parkedFor(rootA, phoneA))

        // 另一账号有在途启动，未登录快照清理时仍按它绑定的发起身份归位，不混入当前账号。
        ledger.rememberIdentity(stamp(root = rootB, phone = phoneB, epoch = 8L))
        ledger.registerInFlight(taskId = 4, token = "tok-b", identity = stamp(root = rootB, phone = phoneB, epoch = 8L))
        ledger.park(CollectorIdentityStamp(rootB, null, epoch = 9L), emptyList())
        assertEquals(mapOf(4 to setOf("tok-b")), ledger.parkedFor(rootB, phoneB))
        assertEquals(mapOf(4 to setOf("tok-old")), ledger.parkedFor(rootA, phoneA))
        assertTrue(ledger.parkedFor(rootB, phoneA).isEmpty())
    }

    @Test
    fun `未知旧 epoch 与 epoch 为零的状态令牌不挂给当前账号 已知归属仍只归原账号`() {
        val ledger = CollectorPendingParkLedger()
        ledger.rememberIdentity(stamp(epoch = 1L))
        val b = stamp(root = rootB, phone = phoneB, epoch = 2L)
        ledger.rememberIdentity(b)
        val stateTokens = listOf(
            CollectorStatePending(taskId = 11, epoch = 999L, tokens = setOf("tok-unknown-epoch")),
            CollectorStatePending(taskId = 12, epoch = 0L, tokens = setOf("tok-zero-epoch")),
            CollectorStatePending(taskId = 13, epoch = 1L, tokens = setOf("tok-known-a")),
        )

        ledger.park(b, stateTokens)

        // B 账号取不到未知归属与零代次令牌，也取不到 A 的令牌。
        assertTrue(ledger.restore(rootB, phoneB).isEmpty())
        // A 账号只能取回明确属于 A 的那一条；未知归属令牌被隔离，不落到任何账号。
        assertEquals(mapOf(13 to setOf("tok-known-a")), ledger.restore(rootA, phoneA))
        assertTrue(ledger.parkedFor(rootA, phoneA).isEmpty())
        assertTrue(ledger.parkedFor(rootB, phoneB).isEmpty())
    }

    @Test
    fun `旧身份回包迟到或补偿失败时令牌进入旧身份暂存队列 同号重登可恢复`() {
        val ledger = CollectorPendingParkLedger()
        ledger.rememberIdentity(stamp())
        ledger.registerInFlight(taskId = 6, token = "tok-late", identity = stamp())

        // 退出暂存后（模拟退出后令牌已被提取），迟到回包再次上报同一令牌不重复写入也不丢失。
        ledger.park(stamp(), emptyList())
        ledger.parkInFlightToken(stamp(), taskId = 6, token = "tok-late")
        assertEquals(mapOf(6 to setOf("tok-late")), ledger.restore(rootA, phoneA))

        // 未经过退出暂存、直接遇到旧身份回包迟到：同样归入旧身份暂存。
        ledger.registerInFlight(taskId = 6, token = "tok-late-2", identity = stamp(epoch = 2L))
        ledger.parkInFlightToken(stamp(epoch = 2L), taskId = 6, token = "tok-late-2")
        assertEquals(mapOf(6 to setOf("tok-late-2")), ledger.restore(rootA, phoneA))

        // 换账号后不能恢复旧身份的迟到令牌。
        ledger.registerInFlight(taskId = 6, token = "tok-late-3", identity = stamp())
        ledger.parkInFlightToken(stamp(), taskId = 6, token = "tok-late-3")
        assertTrue(ledger.restore(rootA, phoneB).isEmpty())
        assertEquals(mapOf(6 to setOf("tok-late-3")), ledger.restore(rootA, phoneA))
    }
}
