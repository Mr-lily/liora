package app.liora.selfhost.danmaku.impl

import app.liora.selfhost.danmaku.DanmakuSource
import app.liora.selfhost.network.DanmakuItem
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * 合规通道：由主播/运营在本地手动输入弹幕与互动事件，或接入官方开放平台 / 合规数据服务的回调。
 *
 * 这是默认通道。它不与平台对抗，无需直接连接第三方平台，代价是数据量取决于人工录入或合规接口的范围。
 */
class ManualDanmakuSource : DanmakuSource {

    override val name = "manual"

    private val buffer = java.util.concurrent.ConcurrentLinkedQueue<DanmakuItem>()

    override suspend fun start(roomId: String) {}

    override suspend fun stop() {
        buffer.clear()
    }

    /** 人工录入一条弹幕或事件（如「用户小明进入了直播间」）。 */
    fun submit(item: DanmakuItem) {
        buffer.add(item)
    }

    override fun events(): Flow<DanmakuItem> = flow {
        while (true) {
            val item = buffer.poll()
            if (item != null) emit(item) else delay(200)
        }
    }
}
