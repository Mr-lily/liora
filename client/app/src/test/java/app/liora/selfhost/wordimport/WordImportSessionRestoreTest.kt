package app.liora.selfhost.wordimport

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import okhttp3.MultipartBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * 在途任务恢复 / 提交回执先行 / 取消清理 / 键前置落盘 / 勾选保留的 JVM 单测。
 * 网关与会话存储均用假实现固定时序，不触碰 Android 框架与真实网络。
 */
@OptIn(ExperimentalCoroutinesApi::class)
class WordImportSessionRestoreTest {

    private val root = "https://liora.example.invalid/"
    private val identity = WordIdentity(epoch = 1L, root = root)

    private class FakeGateway : WordGateway {
        override val identityEpoch = MutableStateFlow(1L)
        var current: WordIdentity = WordIdentity(1L, "https://liora.example.invalid/")
        var config: WordImportConfig = WordImportConfig(enabled = true, paid_enabled = false)

        val createCalls = mutableListOf<String>()
        var created: WordJobCreated? = null
        var createError: Throwable? = null

        val detailCalls = mutableListOf<String>()
        var detail: WordJobDetail? = null
        var reconcileDetail: WordJobDetail? = null
        var detailError: Throwable? = null

        val findKeyCalls = mutableListOf<String>()
        var findByKeyDetail: WordJobDetail? = null
        var findByKeyError: Throwable? = null

        val commitCalls = mutableListOf<WordCommitBody>()
        var commitResult: WordCommitResult? = null
        var commitError: Throwable? = null

        val cancelCalls = mutableListOf<String>()

        override suspend fun identity(): WordIdentity = current

        override suspend fun fetchConfig(id: WordIdentity): WordImportConfig = config

        override suspend fun createJob(
            id: WordIdentity,
            file: MultipartBody.Part,
            roomId: Int,
            templateId: String,
            idempotencyKey: String,
        ): WordJobCreated {
            createCalls += idempotencyKey
            createError?.let { throw it }
            return created ?: WordJobCreated(job_id = "j-new", status = "queued")
        }

        override suspend fun jobDetail(
            id: WordIdentity,
            jobId: String,
            offset: Int,
            limit: Int,
        ): WordJobDetail {
            detailCalls += jobId
            detailError?.let { throw it }
            if (commitCalls.isNotEmpty() && reconcileDetail != null) return reconcileDetail!!
            return detail ?: WordJobDetail(job_id = jobId, status = "pending", revision = 1)
        }

        override suspend fun findJobByKey(
            id: WordIdentity,
            key: String,
        ): WordJobDetail? {
            findKeyCalls += key
            findByKeyError?.let { throw it }
            return findByKeyDetail
        }

        override suspend fun source(
            id: WordIdentity,
            jobId: String,
            sourceId: String,
        ): WordSource = WordSource(source_id = sourceId)

        override suspend fun patchFact(
            id: WordIdentity,
            jobId: String,
            factId: String,
            body: WordFactPatchBody,
        ): WordFactPatchAck = WordFactPatchAck(revision = body.revision)

        override suspend fun regenerate(
            id: WordIdentity,
            jobId: String,
            itemId: String,
            body: WordRegenBody,
        ): WordRegenAck = WordRegenAck(revision = body.revision)

        override suspend fun commit(
            id: WordIdentity,
            jobId: String,
            body: WordCommitBody,
        ): WordCommitResult {
            commitCalls += body
            commitError?.let { throw it }
            return commitResult ?: WordCommitResult(receipt = WordCommitReceipt(), revision = 1)
        }

        override suspend fun cancel(id: WordIdentity, jobId: String) {
            cancelCalls += jobId
        }

        override suspend fun synthesizePreview(id: WordIdentity, text: String) =
            throw UnsupportedOperationException("费用门槛未放开时不应调用真实 TTS")
    }

    private fun progressingJob(jobId: String, stage: String = "parsing") = WordJobDetail(
        job_id = jobId,
        status = "queued",
        stage = stage,
        revision = 1,
        room_id = 7,
    )

    private fun committableJob(jobId: String, vararg itemIds: String) = WordJobDetail(
        job_id = jobId,
        status = "committable",
        stage = "committable",
        revision = 3,
        room_id = 7,
        items = itemIds.map {
            WordItem(item_id = it, job_id = jobId, draft_text = "成稿 $it", status = "committable")
        },
        committable_ids = itemIds.toList(),
    )

    @After
    fun tearDown() {
        Dispatchers.resetMain()
    }

    // ------------------------------------------------------------ 建单侧

    @Test
    fun `建单回包丢失 建单键先落盘 重试复用同一键不换键重传`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        gateway.createError = IOException("network lost")
        val store = InMemoryWordSessionStore()
        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()
            vm.selectRoom(7)
            vm.selectTemplate("tpl-1")
            vm.seedFileForTest("a.docx", ByteArray(16))
            vm.startJob()
            testScheduler.runCurrent()

            assertEquals(1, gateway.createCalls.size)
            assertNull(vm.state.value.jobId)
            // 发请求之前已落盘建单键；任务号暂缺，键保留在凭据里。
            val firstSession = store.load(identity)
            assertTrue(firstSession != null)
            assertTrue(firstSession!!.createKey.isNotBlank())
            assertEquals("", firstSession.jobId)
            assertTrue(vm.state.value.error is WordImportError.Unknown)

            // 回包丢失后重试：复用同一把建单键，不生成新键、不换键重传。
            vm.startJob()
            testScheduler.runCurrent()
            assertEquals(2, gateway.createCalls.size)
            assertEquals(gateway.createCalls[0], gateway.createCalls[1])
            assertEquals(firstSession.createKey, vm.debugJobKey())
        } finally {
            vm.disposeForTest()
        }
    }

    @Test
    fun `杀进程后凭建单键找回在途任务 不重新上传`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        // 上一进程只落了建单键、任务号回包丢失；服务端任务实际已入队。
        gateway.findByKeyDetail = progressingJob("j-9")
        gateway.detail = progressingJob("j-9")
        val store = InMemoryWordSessionStore()
        store.save(identity, WordSession(jobId = "", createKey = "wi-old", commitKey = ""))

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()

            assertTrue(gateway.createCalls.isEmpty())
            // 按键找回：建单键被带去查询，不按任务号查。
            assertEquals(listOf("wi-old"), gateway.findKeyCalls)
            assertEquals("j-9", vm.state.value.jobId)
            assertTrue(vm.state.value.job != null)
            assertEquals("wi-old", vm.debugJobKey())
            assertEquals(WordImportPolicy.WizardStage.PROGRESS, vm.state.value.stage)
            // 找回后任务号回写凭据，下次直接按任务号查。
            assertEquals("j-9", store.load(identity)?.jobId)
        } finally {
            vm.disposeForTest()
        }
    }

    @Test
    fun `杀进程后凭提交键找回已入库任务与回执`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        // 任务号详情回包丢失；提交键仍在凭据里，凭提交键回查到已入库任务与真实回执。
        gateway.detailError = IOException("detail lost")
        val receipt = WordCommitReceipt(created_ids = listOf("i1"), skipped = emptyList(), blocked = emptyList())
        gateway.findByKeyDetail = WordJobDetail(
            job_id = "j-9",
            status = "committed",
            revision = 4,
            room_id = 7,
            receipt = receipt,
        )
        val store = InMemoryWordSessionStore()
        // 只有提交键（任务号与建单键均已随回包丢失）：凭提交键回查已入库任务。
        store.save(identity, WordSession(jobId = "", createKey = "", commitKey = "wc-old"))

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()

            assertEquals(listOf("wc-old"), gateway.findKeyCalls)
            assertEquals(WordImportPolicy.WizardStage.DONE, vm.state.value.stage)
            assertEquals(receipt, vm.state.value.receipt)
            assertFalse(vm.state.value.committedWithoutReceipt)
            assertNull(store.load(identity))
        } finally {
            vm.disposeForTest()
        }
    }

    @Test
    fun `取消在途任务后清除本机恢复凭据`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        gateway.detail = progressingJob("j-9")
        val store = InMemoryWordSessionStore()
        store.save(identity, WordSession(jobId = "j-9", createKey = "wi-old"))

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()
            vm.open(7)
            testScheduler.runCurrent()

            vm.cancelJob()
            testScheduler.runCurrent()

            assertEquals(listOf("j-9"), gateway.cancelCalls)
            assertNull(store.load(identity))
            assertNull(vm.state.value.jobId)
            assertTrue(vm.state.value.canceled)
        } finally {
            vm.disposeForTest()
        }
    }

    // ------------------------------------------------------------ 提交与回执

    @Test
    fun `提交回包丢失 回查以服务端回执为准 不从条目页拼 ID`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        gateway.detail = committableJob("j-9", "i1")
        gateway.commitError = IOException("response lost")
        val serverReceipt = WordCommitReceipt(
            created_ids = listOf("i1"),
            skipped = emptyList(),
            blocked = emptyList(),
        )
        // 回查详情：任务已落库并带回真实回执；条目页里另混一条 committed 条目，
        // 用来证明客户端不会把它拼进 created_ids。
        gateway.reconcileDetail = WordJobDetail(
            job_id = "j-9",
            status = "committed",
            revision = 4,
            room_id = 7,
            receipt = serverReceipt,
            items = listOf(
                WordItem(item_id = "i1", job_id = "j-9", draft_text = "成稿 i1", status = "committed"),
                WordItem(item_id = "i3", job_id = "j-9", draft_text = "成稿 i3", status = "committed"),
            ),
        )
        val store = InMemoryWordSessionStore()
        store.save(identity, WordSession(jobId = "j-9", createKey = "wi-old", commitKey = "wc-old"))

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()
            vm.toggleItem(WordItem(item_id = "i1", job_id = "j-9", draft_text = "成稿 i1"))
            vm.commit()
            testScheduler.runCurrent()

            assertEquals(1, gateway.commitCalls.size)
            // 提交键与建单键区分；提交请求带的是提交键（入库后内存键被清理，只断言前缀与非空）。
            val commitKeyUsed = gateway.commitCalls.single().idempotency_key
            assertTrue(commitKeyUsed.startsWith("wc-"))
            assertTrue(commitKeyUsed.isNotBlank())
            // 未知结果后必须回查一次任务详情 / 回执。
            assertTrue(gateway.detailCalls.size >= 2)
            val receipt = vm.state.value.receipt
            assertTrue(receipt != null)
            // 权威回执只含服务端登记的 i1，不含页面上的 i3。
            assertEquals(listOf("i1"), receipt?.created_ids)
            assertEquals(WordImportPolicy.WizardStage.DONE, vm.state.value.stage)
            assertFalse(vm.state.value.committedWithoutReceipt)
            assertNull(store.load(identity))
        } finally {
            vm.disposeForTest()
        }
    }

    @Test
    fun `详情回执缺失时进入回执页并给中文提示 不拼条目 ID`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        gateway.detail = committableJob("j-9", "i1")
        gateway.commitError = IOException("response lost")
        // 已落库但详情未带回执字段：兼容兜住，标记缺失提示，不自行拼条目。
        gateway.reconcileDetail = WordJobDetail(
            job_id = "j-9",
            status = "committed",
            revision = 4,
            room_id = 7,
            items = listOf(
                WordItem(item_id = "i1", job_id = "j-9", draft_text = "成稿 i1", status = "committed"),
            ),
        )
        val store = InMemoryWordSessionStore()
        store.save(identity, WordSession(jobId = "j-9", createKey = "wi-old", commitKey = "wc-old"))

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()
            vm.toggleItem(WordItem(item_id = "i1", job_id = "j-9", draft_text = "成稿 i1"))
            vm.commit()
            testScheduler.runCurrent()

            assertEquals(1, gateway.commitCalls.size)
            assertEquals(WordImportPolicy.WizardStage.DONE, vm.state.value.stage)
            assertTrue(vm.state.value.committedWithoutReceipt)
            // 回执为空兜底，不把 i1 拼进 created_ids。
            assertTrue(vm.state.value.receipt?.created_ids.isNullOrEmpty())
        } finally {
            vm.disposeForTest()
        }
    }

    // ------------------------------------------------------------ 勾选保留

    @Test
    fun `刷新后仍在服务端可提交集合内的勾选不丢`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        // 第一页：i1、i2 均可勾选，都被选中。
        gateway.detail = committableJob("j-9", "i1", "i2")
        val store = InMemoryWordSessionStore()
        store.save(identity, WordSession(jobId = "j-9", createKey = "wi-old"))

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()
            vm.toggleItem(WordItem(item_id = "i1", job_id = "j-9", draft_text = "成稿 i1"))
            vm.toggleItem(WordItem(item_id = "i2", job_id = "j-9", draft_text = "成稿 i2"))
            assertEquals(setOf("i1", "i2"), vm.state.value.selected)

            // 刷新回包只带回第一页 i1；i2 不在当前页，但仍在服务端可提交集合内。
            gateway.detail = WordJobDetail(
                job_id = "j-9",
                status = "committable",
                stage = "committable",
                revision = 3,
                room_id = 7,
                items = listOf(
                    WordItem(item_id = "i1", job_id = "j-9", draft_text = "成稿 i1", status = "committable"),
                ),
                committable_ids = listOf("i1", "i2"),
            )
            vm.open(7)
            testScheduler.runCurrent()

            // i2 保留；不在可提交集合内的才剔除。
            assertEquals(setOf("i1", "i2"), vm.state.value.selected)
        } finally {
            vm.disposeForTest()
        }
    }

    @Test
    fun `跨身份恢复丢弃旧会话 不回查旧任务`() = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val gateway = FakeGateway()
        val store = InMemoryWordSessionStore()
        store.save(identity, WordSession(jobId = "j-old", createKey = "wi-old"))
        // 换账号 / 换服务器：代次前进。
        gateway.current = WordIdentity(epoch = 2L, root = root)
        gateway.identityEpoch.value = 2L

        val vm = WordImportViewModel.forTest(gateway, store)
        try {
            testScheduler.runCurrent()

            assertTrue(gateway.detailCalls.isEmpty())
            assertTrue(gateway.findKeyCalls.isEmpty())
            assertNull(store.load(gateway.current))
            assertNull(vm.state.value.jobId)
        } finally {
            vm.disposeForTest()
        }
    }
}
