package app.liora.selfhost.audio

import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioManager
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import androidx.media3.exoplayer.ExoPlayer
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import javax.inject.Singleton
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.map

private val Context.audioOutputDataStore: DataStore<Preferences> by preferencesDataStore(name = "audio_output")

enum class AudioRoute(val key: String, val label: String) {
    AUTO("auto", "跟随系统"),
    SPEAKER("speaker", "手机扬声器"),
    WIRED("wired", "有线耳机"),
    BLUETOOTH("bluetooth", "蓝牙设备"),
    USB("usb", "USB 声卡"),
    ;

    companion object {
        fun fromKey(key: String?): AudioRoute = entries.firstOrNull { it.key == key } ?: AUTO
    }
}

data class AudioOutputSettings(
    val volume: Float = 1f,
    val route: AudioRoute = AudioRoute.AUTO,
)

internal fun sanitizePlaybackVolume(value: Float): Float = value.coerceIn(0.2f, 1f)

internal fun usableRoute(requested: AudioRoute, available: Set<AudioRoute>): AudioRoute =
    if (requested in available) requested else AudioRoute.AUTO

@Singleton
class AudioOutputStore @Inject constructor(@ApplicationContext private val context: Context) {
    private val volumeKey = floatPreferencesKey("playback_volume")
    private val routeKey = stringPreferencesKey("audio_route")

    val settings: Flow<AudioOutputSettings> = context.audioOutputDataStore.data.map { prefs ->
        AudioOutputSettings(
            volume = sanitizePlaybackVolume(prefs[volumeKey] ?: 1f),
            route = AudioRoute.fromKey(prefs[routeKey]),
        )
    }

    suspend fun setVolume(value: Float) {
        context.audioOutputDataStore.edit { it[volumeKey] = sanitizePlaybackVolume(value) }
    }

    suspend fun setRoute(route: AudioRoute) {
        context.audioOutputDataStore.edit { it[routeKey] = route.key }
    }
}

/** 只控制 Liora 自己的输出设备，不碰直播 App 的麦克风或系统全局音量。 */
@Singleton
class AudioOutputManager @Inject constructor(
    @ApplicationContext context: Context,
    val store: AudioOutputStore,
) {
    private val audioManager = context.getSystemService(AudioManager::class.java)

    private val _status = MutableStateFlow<OutputStatus?>(null)
    val status = _status.asStateFlow()

    fun clearStatus() { _status.value = null }

    fun showUnderruns(value: AudioUnderruns?) {
        _status.value = _status.value?.copy(underruns = value)
    }

    fun sample(settings: AudioOutputSettings): OutputStatus {
        val am = audioManager
        val next = OutputStatus(
            runCatching { am?.getStreamVolume(AudioManager.STREAM_MUSIC) }.getOrNull(),
            runCatching { am?.getStreamMaxVolume(AudioManager.STREAM_MUSIC) }.getOrNull(),
            runCatching { am?.isStreamMute(AudioManager.STREAM_MUSIC) }.getOrNull(),
            settings,
            runCatching { availableRoutes() }.getOrNull(),
            _status.value?.underruns,
        )
        _status.value = next
        return next
    }

    fun availableRoutes(): Set<AudioRoute> {
        val available = mutableSetOf(AudioRoute.AUTO, AudioRoute.SPEAKER)
        audioManager?.getDevices(AudioManager.GET_DEVICES_OUTPUTS)?.forEach { device ->
            when (device.type) {
                AudioDeviceInfo.TYPE_WIRED_HEADSET,
                AudioDeviceInfo.TYPE_WIRED_HEADPHONES,
                AudioDeviceInfo.TYPE_LINE_ANALOG,
                AudioDeviceInfo.TYPE_LINE_DIGITAL,
                -> available += AudioRoute.WIRED
                AudioDeviceInfo.TYPE_BLUETOOTH_A2DP,
                AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
                AudioDeviceInfo.TYPE_BLE_HEADSET,
                -> available += AudioRoute.BLUETOOTH
                AudioDeviceInfo.TYPE_USB_DEVICE,
                AudioDeviceInfo.TYPE_USB_HEADSET,
                AudioDeviceInfo.TYPE_USB_ACCESSORY,
                -> available += AudioRoute.USB
            }
        }
        return available
    }

    fun apply(player: ExoPlayer?, settings: AudioOutputSettings) {
        val target = player ?: return
        target.volume = sanitizePlaybackVolume(settings.volume)
        val selected = usableRoute(settings.route, availableRoutes())
        val device = audioManager?.getDevices(AudioManager.GET_DEVICES_OUTPUTS)?.firstOrNull { candidate ->
            when (selected) {
                AudioRoute.AUTO -> false
                AudioRoute.SPEAKER -> candidate.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER
                AudioRoute.WIRED -> candidate.type in wiredTypes
                AudioRoute.BLUETOOTH -> candidate.type in bluetoothTypes
                AudioRoute.USB -> candidate.type in usbTypes
            }
        }
        // AUTO 或设备已拔出时清空偏好，交还系统路由，不把声音静默留在不存在的设备上。
        target.setPreferredAudioDevice(device)
    }

    private companion object {
        val wiredTypes = setOf(
            AudioDeviceInfo.TYPE_WIRED_HEADSET,
            AudioDeviceInfo.TYPE_WIRED_HEADPHONES,
            AudioDeviceInfo.TYPE_LINE_ANALOG,
            AudioDeviceInfo.TYPE_LINE_DIGITAL,
        )
        val bluetoothTypes = setOf(
            AudioDeviceInfo.TYPE_BLUETOOTH_A2DP,
            AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
            AudioDeviceInfo.TYPE_BLE_HEADSET,
        )
        val usbTypes = setOf(
            AudioDeviceInfo.TYPE_USB_DEVICE,
            AudioDeviceInfo.TYPE_USB_HEADSET,
            AudioDeviceInfo.TYPE_USB_ACCESSORY,
        )
    }
}
