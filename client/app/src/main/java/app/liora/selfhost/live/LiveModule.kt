package app.liora.selfhost.live

import app.liora.selfhost.network.ScheduleConfig
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object LiveModule {

    @Provides
    @Singleton
    fun provideAudioQueue(): AudioQueue = AudioQueue(ScheduleConfig())
}
