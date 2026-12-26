package app.liora.selfhost.danmaku

import app.liora.selfhost.danmaku.impl.ManualDanmakuSource
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton

/** On-device events originate with the operator. Authorized provider callbacks terminate on the server. */
@Module
@InstallIn(SingletonComponent::class)
object DanmakuModule {
    @Provides @Singleton fun manual(): ManualDanmakuSource = ManualDanmakuSource()
    @Provides fun factory(manual: ManualDanmakuSource): DanmakuSourceFactory =
        object : DanmakuSourceFactory { override fun create(): DanmakuSource = manual }
}
