package app.liora.selfhost.player

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import app.liora.selfhost.R
import app.liora.selfhost.audio.AudioOutputManager
import app.liora.selfhost.audio.AudioOutputSettings
import kotlinx.coroutines.delay
import app.liora.selfhost.live.AudioQueue
import app.liora.selfhost.live.LiveSessionStore
import app.liora.selfhost.live.QueueItem
import app.liora.selfhost.ui.MainActivity
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.withTimeoutOrNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import javax.inject.Inject
import java.time.LocalTime

/**
 * 前台服务：按可重放目标状态从 AudioQueue 取条目，经 ExoPlayer 播放。
 * 关键保证：暂停目标持久；解析音频途中暂停绝不 play；停止代次 / 会话切换后旧句与旧回调不回报 played。
 */
@AndroidEntryPoint
class AudioPlayerService : Service() {

    @Inject lateinit var queue: AudioQueue
    @Inject lateinit var resolver: AudioUrlResolver
    @Inject lateinit var control: PlaybackControl
    @Inject lateinit var reporter: PlaybackReporter
    @Inject lateinit var output: AudioOutputManager

    private var player: ExoPlayer? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    @Volatile private var currentDone: CompletableDeferred<Boolean>? = null
    @Volatile private var currentItem: QueueItem? = null
    @Volatile private var currentMediaId: String = ""
    @Volatile private var appliedTarget: PlaybackTarget? = null
    @Volatile private var destroyed = false

    private var audioManager: AudioManager? = null
    private var focusRequest: AudioFocusRequest? = null
    @Volatile private var hasFocus = false
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    private var settings = AudioOutputSettings()
    private val recovery = PlayerRecovery()
    private val underruns = UnderrunTracker()

    // 输出缓冲耗尽可能不触发 STATE_BUFFERING。取事件自己的媒体项，避免把迟到回调算到下一句。
    private val audioAnalytics = object : AnalyticsListener {
        // Audio sink position advanced for this item. READY/isPlaying alone is not
        // evidence of local audio output, nor can the sink prove a viewer heard it.
        override fun onAudioPositionAdvancing(
            eventTime: AnalyticsListener.EventTime,
            playoutStartSystemTimeMs: Long,
        ) {
            val item = currentItem ?: return
            if (item.traceId.isBlank() || destroyed || currentDone?.isCompleted != false) return
            val timeline = eventTime.timeline
            if (eventTime.windowIndex !in 0 until timeline.windowCount) return
            val eventId = timeline.getWindow(eventTime.windowIndex, Timeline.Window()).mediaItem.mediaId
            if (!isFirstLocalAudioAdvance(eventId, currentMediaId, firstFrameReportedMediaId)) return
            firstFrameReportedMediaId = eventId
            reporter.firstFrame(item.taskId, item.cmdId, localPlaybackLatency(item.enqueuedAtNanos), item.identityEpoch)
        }

        override fun onAudioUnderrun(
            eventTime: AnalyticsListener.EventTime,
            bufferSize: Int,
            bufferSizeMs: Long,
            elapsedSinceLastFeedMs: Long,
        ) {
            if (destroyed || !startedMedia || currentDone?.isCompleted != false || player?.playWhenReady != true) return
            val timeline = eventTime.timeline
            if (eventTime.windowIndex !in 0 until timeline.windowCount) return
            val eventId = timeline.getWindow(eventTime.windowIndex, Timeline.Window()).mediaItem.mediaId
            if (underruns.record(control.target.value, currentMediaId, eventId, LocalTime.now())) {
                output.showUnderruns(underruns.stats)
            }
        }
    }

    private fun createPlayer(): ExoPlayer {
        val attrs = AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA)
            .setContentType(C.AUDIO_CONTENT_TYPE_SPEECH)
            .build()
        return ExoPlayer.Builder(this)
            .setAudioAttributes(attrs, false)
            .setHandleAudioBecomingNoisy(true)
            .setWakeMode(C.WAKE_MODE_LOCAL)
            .build()
            .also {
                it.addListener(playerListener)
                it.addAnalyticsListener(audioAnalytics)
            }
    }

    // 在主线程的两句之间替换实例，先创建后拆旧，失败时保留原实例。
    private fun recoverBeforeNext(item: QueueItem) {
        if (!recovery.beginIfNeeded(android.os.SystemClock.elapsedRealtime())) return
        val replacement = runCatching { createPlayer() }.getOrElse {
            recovery.failed()
            reporter.error(item.taskId, "playback", "播放器重建失败，稍后再试",
                it.javaClass.simpleName, item.cmdId, item.identityEpoch)
            return
        }
        val old = player
        old?.removeListener(playerListener)
        old?.removeAnalyticsListener(audioAnalytics)
        player = replacement
        runCatching { old?.release() }
        applyOutput()
    }

    private fun applyOutput() {
        runCatching { output.apply(player, settings) }
    }

    override fun onCreate() {
        super.onCreate()
        player = createPlayer()
        audioManager = getSystemService(AudioManager::class.java)
        acquireWakeLock()
        requestFocus()
        startForeground(NOTIF_ID, buildNotification(getString(R.string.playback_ready)))
        // 先订阅目标状态，再启动播放消费循环：服务晚启动也会立即看到当前暂停目标。
        scope.launch { control.target.collect(::onTargetChanged) }
        scope.launch { loop() }
        scope.launch {
            output.store.settings.collect {
                settings = it
                applyOutput()
                output.sample(settings)
            }
        }
        scope.launch {
            while (isActive) {
                val previous = output.status.value
                val current = output.sample(settings)
                if (previous?.available != current.available) applyOutput()
                delay(2_000L)
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int = START_STICKY

    /** 焦点策略：只记录、不暂停（单机开播时直播 App 抢焦点不能造成哑场）。 */
    private val focusListener = AudioManager.OnAudioFocusChangeListener { change ->
        when (change) {
            AudioManager.AUDIOFOCUS_LOSS,
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT,
            AudioManager.AUDIOFOCUS_LOSS_TRANSIENT_CAN_DUCK -> {
                hasFocus = false
                val item = currentItem
                if (item != null) {
                    reporter.error(
                        item.taskId.takeIf { it > 0 },
                        "playback",
                        "音频焦点被其他应用抢占，按单机开播策略继续播报",
                        item.text.take(200),
                        item.cmdId,
                        item.identityEpoch,
                    )
                }
            }
            AudioManager.AUDIOFOCUS_GAIN -> hasFocus = true
        }
    }

    private fun requestFocus() {
        val am = audioManager ?: return
        val request = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
            .setAudioAttributes(
                android.media.AudioAttributes.Builder()
                    .setUsage(android.media.AudioAttributes.USAGE_MEDIA)
                    .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setWillPauseWhenDucked(false)
            .setOnAudioFocusChangeListener(focusListener)
            .build()
        focusRequest = request
        hasFocus = am.requestAudioFocus(request) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
    }

    private fun abandonFocus() {
        val am = audioManager ?: return
        focusRequest?.let { runCatching { am.abandonAudioFocusRequest(it) } }
        focusRequest = null
        hasFocus = false
    }

    private fun acquireWakeLock() {
        val pm = getSystemService(PowerManager::class.java) ?: return
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, WAKE_LOCK_TAG).apply {
            setReferenceCounted(false)
            runCatching { acquire() }
        }
    }

    private var startedMedia = false
    private var firstFrameReportedMediaId: String = ""
    private var bufferingSince: Long? = null
    private val playerListener = object : Player.Listener {
        override fun onIsPlayingChanged(isPlaying: Boolean) {
            if (!isPlaying || player?.currentMediaItem?.mediaId != currentMediaId) return
            startedMedia = true
            val item = currentItem
            val start = bufferingSince ?: return
            bufferingSince = null
            val elapsed = android.os.SystemClock.elapsedRealtime() - start
            if (item == null) return
            if (elapsed >= 500) {
                reporter.error(item.taskId.takeIf { it > 0 }, "playback", "播报中途重新缓冲",
                    "buffer_ms=$elapsed", item.cmdId, item.identityEpoch)
            }
        }

        override fun onPlaybackStateChanged(state: Int) {
            if (state == Player.STATE_BUFFERING && startedMedia && player?.playWhenReady == true &&
                player?.currentMediaItem?.mediaId == currentMediaId && bufferingSince == null) {
                bufferingSince = android.os.SystemClock.elapsedRealtime()
            }
            if (state == Player.STATE_ENDED) {
                val p = player
                val id = p?.currentMediaItem?.mediaId
                if (id != null && id == currentMediaId) {
                    currentDone?.complete(true)
                }
            }
        }

        override fun onPlayerError(error: androidx.media3.common.PlaybackException) {
            val item = currentItem
            if (item != null) {
                reporter.error(
                    item.taskId.takeIf { it > 0 },
                    "playback",
                    "播放失败：" + (error.errorCodeName),
                    item.text.take(200),
                    item.cmdId,
                    item.identityEpoch, terminal = true,
                )
            }
            currentDone?.complete(false)
        }
    }

    /** 目标状态变化：全部由状态流驱动，重复相同目标不重复操作播放器。 */
    private fun onTargetChanged(target: PlaybackTarget) {
        underruns.update(target)
        output.showUnderruns(underruns.stats)
        val previous = appliedTarget
        if (previous?.key != target.key || !target.enabled) recovery.reset()
        appliedTarget = target
        val p = player ?: return
        val generationChanged = previous == null ||
            previous.key != target.key ||
            previous.stopGeneration != target.stopGeneration
        if (generationChanged || !target.enabled) {
            if (previous != null) {
                currentDone?.complete(false)
                currentDone = null
                currentItem = null
                currentMediaId = ""
                runCatching { p.stop() }
                previous.key?.let { control.reportIdle(it, previous.stopGeneration) }
            }
            updateNotification(getString(if (target.enabled) R.string.playback_paused else R.string.playback_ready))
            if (!target.enabled) return
        }
        if (target.paused) {
            bufferingSince = null
            runCatching { p.pause() }
            updateNotification(getString(R.string.playback_paused))
        } else if (target.enabled && previous?.paused == true) {
            val item = currentItem
            if (item != null && p.currentMediaItem != null) {
                runCatching { p.play() }
                updateNotification(getString(R.string.playback_ready))
            }
        }
    }

    private suspend fun loop() {
        while (scope.isActive) {
            val target = control.target.value
            if (!target.enabled || target.paused || target.key == null) {
                control.target.first { it.enabled && !it.paused && it.key != null }
                continue
            }
            val stamp = PlaybackStamp(target.key, target.stopGeneration)
            val item = queue.poll()
            if (item == null) {
                queue.size.first { it > 0 }
                continue
            }
            val sessionKey = stamp.key ?: continue
            if (item.sessionKey != null && item.sessionKey != sessionKey) continue
            if (item.identityEpoch != 0L && item.identityEpoch != sessionKey.identityEpoch) continue
            if (isStale(item)) {
                reportStale(item)
                continue
            }
            // 取消与代次失败各自处理；解析过程不持锁。
            val resolveStarted = android.os.SystemClock.elapsedRealtime()
            val url = runCatching {
                control.resolveForPlayback(stamp, fresh = { !isStale(item) }) { resolver.resolve(item, sessionKey) }
            }.getOrElse { error ->
                if (error is kotlinx.coroutines.CancellationException) throw error
                null
            }
            if (url == null) {
                if (!control.canStart(stamp)) continue
                if (isStale(item)) {
                    reportStale(item)
                } else {
                    reporter.error(
                        item.taskId.takeIf { it > 0 }, "synth", "音频合成或下载失败，本句未播",
                        item.text.take(200), item.cmdId, item.identityEpoch, terminal = true,
                    )
                }
                continue
            }
            val resolveMs = android.os.SystemClock.elapsedRealtime() - resolveStarted
            if (resolveMs >= 800 && control.canStart(stamp)) {
                reporter.error(item.taskId.takeIf { it > 0 }, "playback", "音频准备耗时较长",
                    "resolve_ms=$resolveMs prepared_url=${!item.audioUrl.isNullOrBlank()}",
                    item.cmdId, item.identityEpoch)
            }
            if (isStale(item)) {
                reportStale(item)
                continue
            }
            if (destroyed) continue
            if (!control.canStart(stamp)) continue
            recoverBeforeNext(item)
            if (destroyed || !control.canStart(stamp)) continue
            val completed = try {
                startCurrentItem(item, url, stamp)
                awaitPlayback(item, stamp)
            } catch (error: kotlinx.coroutines.CancellationException) {
                throw error
            } catch (error: RuntimeException) {
                currentDone?.complete(false)
                runCatching { player?.stop() }
                reporter.error(item.taskId, "playback", "播放器异常，已跳过本句",
                    error.javaClass.simpleName, item.cmdId, item.identityEpoch, terminal = true)
                false
            }
            val nowTarget = control.target.value
            if (nowTarget.key == stamp.key && nowTarget.stopGeneration == stamp.stopGeneration) {
                // 跳过、停播、切换任务均会改变代次，不能触发故障恢复。
                if (completed) recovery.completed() else recovery.failed()
                control.reportIdle(stamp.key, stamp.stopGeneration)
            }
            if (completed && nowTarget.key == stamp.key && nowTarget.stopGeneration == stamp.stopGeneration) {
                reporter.played(item.taskId, item.cmdId, localPlaybackLatency(item.enqueuedAtNanos), item.identityEpoch)
            }
            if (currentMediaId == mediaIdFor(item, stamp)) {
                currentItem = null
                currentMediaId = ""
                currentDone = null
            }
        }
    }

    private fun isStale(item: QueueItem): Boolean =
        !item.piece && System.nanoTime() - item.enqueuedAtNanos > AudioQueue.STALE_NS

    private fun reportStale(item: QueueItem) {
        reporter.error(
            item.taskId.takeIf { it > 0 }, "report",
            "排队超过 ${STALE_MS / 1000} 秒，未在本机播放", "queue_expired", item.cmdId, item.identityEpoch,
        )
    }

    private fun mediaIdFor(item: QueueItem, stamp: PlaybackStamp): String =
        "${stamp.stopGeneration}:${item.seq}:${item.cmdId}"

    /** 设置媒体项、prepare、play 与登记 currentDone 之间不挂起，保持原子顺序。 */
    private fun startCurrentItem(item: QueueItem, url: String, stamp: PlaybackStamp) {
        val p = checkNotNull(player)
        if (!hasFocus) requestFocus()
        val done = CompletableDeferred<Boolean>()
        val mediaId = mediaIdFor(item, stamp)
        currentItem = item
        currentMediaId = mediaId
        startedMedia = false
        firstFrameReportedMediaId = ""
        bufferingSince = null
        currentDone = done
        p.setMediaItem(MediaItem.Builder().setUri(url).setMediaId(mediaId).build())
        p.prepare()
        p.play()
        control.reportPlaying(stamp.key!!, stamp.stopGeneration, item, System.currentTimeMillis())
        updateNotification(getString(R.string.playback_ready))
        // 在当前句播放期间仅预下载已具备预合成地址的下一条音频，避免切句空等且不产生额外 TTS 请求。
        val nextItem = queue.peek()
        val key = stamp.key
        if (nextItem != null && !nextItem.audioUrl.isNullOrBlank()) {
            scope.launch(Dispatchers.IO) {
                if (control.target.value.let { it.key == key && it.stopGeneration == stamp.stopGeneration && it.enabled }) {
                    runCatching { resolver.prefetch(nextItem, key) }
                }
            }
        }
    }

    /**
     * 等待当前句结束：总超时按**未暂停**播放时长累计；暂停期间不消耗看门狗预算；
     * 卡死检测沿用 10 秒位置不动；目标代次失效 / 暂停不停止播放但冻结预算。
     */
    private suspend fun awaitPlayback(item: QueueItem, stamp: PlaybackStamp): Boolean {
        val done = currentDone ?: CompletableDeferred<Boolean>().also { currentDone = it }
        val timeoutMs = PlaybackWatchdog.timeoutMsFor(item.text)
        var budgetMs = 0L
        var lastTick = android.os.SystemClock.elapsedRealtime()
        var lastPosition = -1L
        var lastAdvanceAt = android.os.SystemClock.elapsedRealtime()
        var timedOut = false
        var stalled = false
        while (scope.isActive && !done.isCompleted) {
            // 播完/出错即时响应，200 ms 仅用作看门狗采样上限。
            if (withTimeoutOrNull(200L) { done.await() } != null) break
            val target = control.target.value
            if (target.key != stamp.key || target.stopGeneration != stamp.stopGeneration || !target.enabled) {
                done.complete(false)
                break
            }
            val now = android.os.SystemClock.elapsedRealtime()
            val dt = (now - lastTick).coerceAtLeast(0)
            lastTick = now
            if (target.paused) {
                lastAdvanceAt = now
                lastPosition = player?.currentPosition ?: -1L
                continue
            }
            budgetMs += dt
            if (budgetMs > timeoutMs) {
                timedOut = true
                runCatching { player?.stop() }
                done.complete(false)
                break
            }
            val p = player
            if (p != null && p.playWhenReady) {
                val position = p.currentPosition
                if (position > lastPosition) {
                    lastPosition = position
                    lastAdvanceAt = now
                } else if (PlaybackWatchdog.isStalled(lastPosition, position, now - lastAdvanceAt)) {
                    stalled = true
                    runCatching { p.stop() }
                    done.complete(false)
                    break
                }
            } else {
                lastAdvanceAt = now
                lastPosition = p?.currentPosition ?: lastPosition
            }
        }
        val completed = done.await()
        if (timedOut) {
            reporter.error(
                item.taskId.takeIf { it > 0 }, "playback",
                "单句播放超过看门狗上限，已放弃这一句", item.text.take(200), item.cmdId, item.identityEpoch, terminal = true,
            )
        } else if (stalled) {
            reporter.error(
                item.taskId.takeIf { it > 0 }, "playback",
                "播放卡住超过 ${PlaybackWatchdog.DEFAULT_STALL_MS / 1000} 秒，已放弃这一句",
                item.text.take(200), item.cmdId, item.identityEpoch, terminal = true,
            )
        }
        return completed
    }

    override fun onDestroy() {
        destroyed = true
        currentDone?.complete(false)
        currentDone = null
        currentItem = null
        abandonFocus()
        runCatching { wakeLock?.release() }
        wakeLock = null
        output.clearStatus()
        player?.removeAnalyticsListener(audioAnalytics)
        player?.release()
        player = null
        scope.cancel()
        super.onDestroy()
    }

    private fun updateNotification(text: String) {
        runCatching {
            getSystemService(NotificationManager::class.java).notify(NOTIF_ID, buildNotification(text))
        }
    }

    private fun buildNotification(text: String): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, getString(R.string.playback_channel_name), NotificationManager.IMPORTANCE_LOW))
        }
        val pi = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_voice)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setContentIntent(pi)
            .setOngoing(true)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "ailive_playback"
        private const val NOTIF_ID = 1001
        private const val WAKE_LOCK_TAG = "ailive:playback"
        private const val STALE_MS = PlaybackControl.STALE_MS

        const val ACTION_STOP = "app.liora.selfhost.STOP"
    }
}

internal fun isFirstLocalAudioAdvance(eventMedia: String, activeMedia: String, reportedMedia: String): Boolean =
    eventMedia.isNotBlank() && eventMedia == activeMedia && reportedMedia != eventMedia

internal fun localPlaybackLatency(queuedNanos: Long, nowNanos: Long = System.nanoTime()): Long =
    ((nowNanos - queuedNanos) / 1_000_000L).coerceAtLeast(0L)
