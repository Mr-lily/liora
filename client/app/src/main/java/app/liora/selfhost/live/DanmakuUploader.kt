package app.liora.selfhost.live

import android.util.Log
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.DanmakuBatch
import app.liora.selfhost.network.DanmakuItem
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ClosedReceiveChannelException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import javax.inject.Inject
import javax.inject.Singleton

/**
 * 弹幕批量上报：客户端按窗口聚合后 POST 到服务端（去重由服务端按 msg_id 完成）。
 * 每次启动使用独立通道与代际，旧任务的生产者和消费者都不能进入新任务。
 * 上报失败不阻塞本地播放，只打日志。
 */
@Singleton
class DanmakuUploader @Inject constructor(private val api: AiliveApi) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Any()
    private var channel = Channel<DanmakuItem>(capacity = 512)
    private var loopJob: Job? = null
    private var nextGeneration = 0L
    private var activeGeneration = -1L

    /** 只接受当前代际的数据；旧生产者即使延迟回调也只能得到 false。 */
    fun enqueue(generation: Long, item: DanmakuItem): Boolean = synchronized(lock) {
        if (generation != activeGeneration) return@synchronized false
        channel.trySend(item).isSuccess
    }

    fun startLoop(taskId: Int): Long = synchronized(lock) {
        loopJob?.cancel()
        closeAndDrain(channel)
        val generation = ++nextGeneration
        activeGeneration = generation
        val nextChannel = Channel<DanmakuItem>(capacity = 512)
        channel = nextChannel
        loopJob = scope.launch { runLoop(taskId, nextChannel) }
        generation
    }

    fun stop(): Unit = synchronized(lock) {
        activeGeneration = ++nextGeneration
        loopJob?.cancel()
        loopJob = null
        closeAndDrain(channel)
    }

    private suspend fun runLoop(taskId: Int, input: Channel<DanmakuItem>) {
        val window = ArrayList<DanmakuItem>(16)
        try {
            while (true) {
                window.add(input.receive())
                val deadline = System.currentTimeMillis() + WINDOW_MS
                while (true) {
                    val remainingMs = deadline - System.currentTimeMillis()
                    if (remainingMs <= 0) break
                    val next = withTimeoutOrNull(remainingMs) { input.receive() } ?: break
                    window.add(next)
                }
                try {
                    api.uploadMessages(taskId, DanmakuBatch(window.toList()))
                } catch (error: CancellationException) {
                    throw error
                } catch (error: Throwable) {
                    Log.w(TAG, "弹幕上报失败", error)
                }
                window.clear()
            }
        } catch (_: ClosedReceiveChannelException) {
            // stop/start 关闭本代际通道后正常退出；finally 丢弃未上报窗口。
        } finally {
            window.clear()
        }
    }

    private fun closeAndDrain(input: Channel<DanmakuItem>) {
        input.close()
        while (input.tryReceive().isSuccess) {
            // 丢弃本代际的未上报弹幕，避免跨任务串数据。
        }
    }

    companion object {
        private const val TAG = "DanmakuUploader"
        private const val WINDOW_MS = 800L
    }
}
