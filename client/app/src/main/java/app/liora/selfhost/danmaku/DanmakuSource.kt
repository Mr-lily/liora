package app.liora.selfhost.danmaku

import app.liora.selfhost.network.DanmakuItem
import kotlinx.coroutines.flow.Flow

/** 弹幕源抽象：本机仅提供手动录入，外部授权事件由服务端接收。 */
interface DanmakuSource {
    val name: String
    fun events(): Flow<DanmakuItem>
    suspend fun start(roomId: String)
    suspend fun stop()
}

/** 弹幕源工厂：按服务端配置选择实现。 */
interface DanmakuSourceFactory {
    fun create(): DanmakuSource
}
