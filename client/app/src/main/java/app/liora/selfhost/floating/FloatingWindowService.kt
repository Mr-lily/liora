package app.liora.selfhost.floating

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import androidx.core.app.NotificationCompat
import app.liora.selfhost.ui.MainActivity
import android.app.AlertDialog
import android.app.Service
import android.text.InputFilter
import android.widget.EditText
import android.widget.Toast
import app.liora.selfhost.audio.AudioOutputManager
import app.liora.selfhost.audio.OutputStatus
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.IdentityTag
import app.liora.selfhost.network.ManualSpeakRequest
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.graphics.PixelFormat
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import android.view.Gravity
import android.view.LayoutInflater
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.Button
import android.widget.ScrollView
import android.widget.TextView
import app.liora.selfhost.R
import app.liora.selfhost.live.CollectorPresentationPolicy
import app.liora.selfhost.live.CollectorSnapshot
import app.liora.selfhost.live.CollectorState
import app.liora.selfhost.live.Interaction
import app.liora.selfhost.live.InteractionPolicy
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.live.ReadyKey
import app.liora.selfhost.live.ReadyStage
import app.liora.selfhost.live.ReadyBroadcast
import app.liora.selfhost.live.LiveSession
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.live.SessionPhase
import app.liora.selfhost.live.StatsHealth
import app.liora.selfhost.live.WsState
import app.liora.selfhost.live.terminalReasonText
import app.liora.selfhost.player.PlaybackControl
import app.liora.selfhost.player.PlaybackState
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import javax.inject.Inject
import kotlin.math.abs

/**
 * 单机悬浮监控台：收起时是一个可拖动小球，点按展开面板显示当前播报、互动消息、采集与告警，
 * 并提供暂停/继续、跳过、重试采集、收起与关闭。关闭悬浮窗只移除浮层，不停止直播任务。
 */
@AndroidEntryPoint
class FloatingWindowService : Service() {

    @Inject lateinit var liveManager: LiveManager
    @Inject lateinit var playbackControl: PlaybackControl
    @Inject lateinit var output: AudioOutputManager
    @Inject lateinit var api: AiliveApi

    private var editor: AlertDialog? = null
    private var stopDialog: AlertDialog? = null
    private var lastNightMode: Int? = null
    private var preparedForeground = false
    private var detailsVisible = false
    private var boundReady: ReadyKey? = null
    private var sending: Job? = null

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private lateinit var wm: WindowManager
    private var ballView: View? = null
    private var panelView: View? = null
    private var ballParams: WindowManager.LayoutParams? = null
    private var panelParams: WindowManager.LayoutParams? = null
    private var ballAdded = false
    private var panelAdded = false
    private var expanded = false
    private var started = false
    private var boundKey: SessionKey? = null
    private var renderJob: Job? = null
    private var lastSnapshot: UiSnapshot? = null

    private data class UiSnapshot(
        val session: LiveSession,
        val playback: PlaybackState,
        val queueSize: Int,
        val collectors: Map<Int, CollectorState>,
        val output: OutputStatus?,
    )

    private val permissionWatcher = android.app.AppOpsManager.OnOpChangedListener { op, pkg ->
        if (op == android.app.AppOpsManager.OPSTR_SYSTEM_ALERT_WINDOW && pkg == packageName) {
            scope.launch { if (started) ensurePermission() }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        wm = getSystemService(WindowManager::class.java)
        lastNightMode = resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
        runCatching { getSystemService(android.app.AppOpsManager::class.java).startWatchingMode(
            android.app.AppOpsManager.OPSTR_SYSTEM_ALERT_WINDOW, packageName, permissionWatcher) }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val ready = intent?.readyKey()
        val key = intent?.sessionKey()
        when {
            ready != null && liveManager.prepared.takeOverlay(ready) -> {
                resetBinding()
                boundReady = ready
                if (startPreparedForeground() && mountWindow()) {
                    liveManager.prepared.update(ready) { it.copy(visible = true, message = null) }
                    renderJob = scope.launch {
                        liveManager.prepared.state.collect { state ->
                            if (boundReady != ready) return@collect
                            if (state?.key == ready) {
                                renderPrepared(state)
                            } else {
                                // Promote the visible window in place; the user may already be in Live Companion.
                                val active = liveManager.session.value
                                val liveKey = active.key
                                if (state == null && liveKey != null && liveKey.taskId == ready.taskId &&
                                    liveKey.identityEpoch == ready.identityEpoch && canShowSessionOverlay(active, liveKey)) {
                                    boundReady = null
                                    bindLive(liveKey)
                                } else stopSelf()
                            }
                        }
                    }
                }
            }
            key != null && liveManager.takeOverlayLaunch(key) && canShowSessionOverlay(liveManager.session.value, key) -> {
                if (key != boundKey || !ballAdded) {
                    resetBinding()
                    boundKey = key
                    if (mountWindow()) bindLive(key)
                }
            }
            boundKey == null && boundReady == null -> stopSelf(startId)
        }
        return START_NOT_STICKY
    }

    private fun resetBinding() {
        stopPreparedForeground()
        renderJob?.cancel()
        renderJob = null
        boundReady?.let { key -> liveManager.prepared.update(key) { it.copy(visible = false, opening = false) } }
        boundKey?.let(liveManager::overlayClosed)
        boundKey = null
        boundReady = null
        removeAllSafely()
        ballView = null
        panelView = null
        panelParams = null
        lastSnapshot = null
        detailsVisible = false
        started = false
    }

    /** Keeping a user-visible control on screen is not playback. Do not open an audio session or use mediaPlayback here. */
    private fun startPreparedForeground(): Boolean {
        val ok = runCatching {
            val channel = "liora.overlay.ready"
            val manager = getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(NotificationChannel(channel, "待播悬浮控制", NotificationManager.IMPORTANCE_LOW))
            val home = PendingIntent.getActivity(this, 43, Intent(this, MainActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            val notification = NotificationCompat.Builder(this, channel)
                .setSmallIcon(R.drawable.ic_stat_voice).setContentTitle("Liora 悬浮控制")
                .setContentText("已就绪，等待手动开始播报").setOnlyAlertOnce(true).setSilent(true)
                .setContentIntent(home).setOngoing(true).build()
            startForeground(4103, notification)
            preparedForeground = true
        }.isSuccess
        if (!ok) {
            overlayError("待播悬浮窗未能保持，请回首页手动操作。")
            stopSelf()
        }
        return ok
    }

    private fun stopPreparedForeground() {
        if (preparedForeground) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            preparedForeground = false
        }
    }

    private fun mountWindow(): Boolean {
        if (!ensurePermission()) return false
        if (!runCatching { showBall() }.getOrDefault(false)) {
            overlayError("悬浮窗未显示。可以返回 Liora 手动操作。")
            stopSelf()
            return false
        }
        started = true
        return true
    }

    private fun bindLive(key: SessionKey) {
        stopPreparedForeground()
        renderJob?.cancel()
        boundKey = key
        ballView?.let(::bindBallActions)
        if (expanded) panelView?.let(::bindPanelActions)
        liveManager.updateOverlay(key, true)
        renderJob = scope.launch {
            combine(liveManager.session, playbackControl.state, liveManager.queueSize, liveManager.collectorStates, output.status) { s, p, q, c, audio ->
                UiSnapshot(s, p, q, c, audio)
            }.collect { snap ->
                if (boundKey != key) return@collect
                if (!canShowSessionOverlay(snap.session, key)) {
                    started = false
                    removeAllSafely()
                    stopSelf()
                } else {
                    lastSnapshot = snap
                    render(snap)
                }
            }
        }
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        val night = newConfig.uiMode and Configuration.UI_MODE_NIGHT_MASK
        if (lastNightMode != night && ballAdded) {
            // XML night resources do not refresh an existing WindowManager view.
            val wasExpanded = expanded
            val old = ballParams
            removeAllSafely()
            panelView = null
            panelParams = null
            if (!mountWindow()) return
            ballParams?.let { bp -> old?.let { bp.x = it.x; bp.y = it.y } }
            if (wasExpanded) expandPanel()
        }
        lastNightMode = night
        val ball = ballView ?: return
        val bp = ballParams ?: return
        val (sw, sh) = screenSize()
        val (cx, cy) = OverlayGeometry.clamp(bp.x, bp.y, sw, sh, ball.width, ball.height)
        bp.x = cx
        bp.y = cy
        updateLayoutSafely(ball, bp)
        preparedHere()?.let(::renderPrepared) ?: lastSnapshot?.let(::render)
        if (expanded) panelView?.let { sizePanel(it); anchorPanel(it, bp) }
    }

    private fun screenSize(): Pair<Int, Int> {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val bounds = wm.currentWindowMetrics.bounds
            bounds.width() to bounds.height()
        } else {
            @Suppress("DEPRECATION")
            val dm = resources.displayMetrics
            dm.widthPixels to dm.heightPixels
        }
    }

    private fun overlayParams(width: Int, height: Int, x: Int, y: Int) =
        WindowManager.LayoutParams(
            width,
            height,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            this.x = x
            this.y = y
        }

    private fun showBall(): Boolean {
        val inflater = LayoutInflater.from(this)
        val ball = inflater.inflate(R.layout.floating_window, null)
        ballView = ball
        val density = resources.displayMetrics.density
        val params = overlayParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            (16 * density).toInt(),
            (240 * density).toInt(),
        )
        ballParams = params
        if (!addSafely(ball, params)) return false
        ballAdded = true
        bindBallActions(ball)
        attachBallGestures(ball)
        return true
    }

    private fun bindBallActions(ball: View) {
        val ready = boundReady
        val live = boundKey
        fun current() = ballAdded && ball === ballView && ready == boundReady && live == boundKey
        ball.findViewById<Button>(R.id.btn_ball_primary).setOnClickListener { if (current()) pressPrimary() }
        ball.setOnClickListener { if (current()) togglePanel() }
    }

    private fun attachBallGestures(ball: View) {
        val threshold = (6 * resources.displayMetrics.density).toInt()
        var downRawX = 0f
        var downRawY = 0f
        var startX = 0
        var startY = 0
        var moved = false
        ball.setOnTouchListener { _, event ->
            val params = ballParams ?: return@setOnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    startX = params.x
                    startY = params.y
                    moved = false
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downRawX).toInt()
                    val dy = (event.rawY - downRawY).toInt()
                    if (abs(dx) > threshold || abs(dy) > threshold) moved = true
                    if (moved) {
                        val (sw, sh) = screenSize()
                        val (nx, ny) = OverlayGeometry.dragTo(
                            startX, startY, dx, dy, sw, sh,
                            ball.width.coerceAtLeast(1), ball.height.coerceAtLeast(1),
                        )
                        params.x = nx
                        params.y = ny
                        updateLayoutSafely(ball, params)
                        if (expanded) panelView?.let { anchorPanel(it, params) }
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!moved) {
                        ball.performClick()
                    }
                    true
                }
                MotionEvent.ACTION_CANCEL -> true
                else -> false
            }
        }
    }

    private fun togglePanel() {
        if ((!ownsActiveSession() && preparedHere() == null) || !ensurePermission()) return
        if (expanded) collapsePanel() else expandPanel()
    }

    private fun expandPanel() {
        val ball = ballView ?: return
        val bp = ballParams ?: return
        val panel = panelView ?: LayoutInflater.from(this).inflate(R.layout.floating_panel, null).also { panelView = it }
        bindPanelActions(panel)
        val p = panelParams ?: overlayParams(0, WindowManager.LayoutParams.WRAP_CONTENT, 0, 0).also { panelParams = it }
        sizePanel(panel)
        anchorPanel(panel, bp)
        if (!panelAdded) {
            if (!addSafely(panel, p)) {
                overlayError("悬浮窗面板显示失败，请回到 Liora 点「悬浮控制」重试。")
                stopSelf()
                return
            }
            panelAdded = true
        }
        expanded = true
        preparedHere()?.let(::renderPrepared) ?: renderPanel(lastSnapshot)
        updateDetails(panel)
    }

    private fun sizePanel(panel: View) {
        val p = panelParams ?: return
        val (sw, sh) = screenSize()
        val density = resources.displayMetrics.density
        p.width = (288 * density).toInt().coerceAtMost(sw)
        val maxHeight = (sh - 48 * density).toInt().coerceAtLeast(1)
        panel.measure(
            View.MeasureSpec.makeMeasureSpec(p.width, View.MeasureSpec.EXACTLY),
            View.MeasureSpec.makeMeasureSpec(maxHeight, View.MeasureSpec.AT_MOST),
        )
        p.height = panel.measuredHeight.coerceIn(1, maxHeight)
    }

    private fun anchorPanel(panel: View, bp: WindowManager.LayoutParams) {
        val p = panelParams ?: return
        sizePanel(panel)
        val width = p.width
        val height = p.height
        val (sw, sh) = screenSize()
        val (px, py) = OverlayGeometry.panelAnchor(
            bp.x, bp.y, ballView?.width ?: 0, ballView?.height ?: 0,
            width, height, sw, sh,
        )
        p.x = px
        p.y = py
        if (panelAdded) updateLayoutSafely(panel, p)
    }

    private fun collapsePanel() {
        editor?.dismiss()
        stopDialog?.dismiss()
        val panel = panelView ?: return
        expanded = false
        if (panelAdded) {
            runCatching { wm.removeView(panel) }
            panelAdded = false
        }
    }

    private fun ownsActiveSession(): Boolean =
        boundKey?.let { canShowSessionOverlay(liveManager.session.value, it) } == true

    private fun preparedHere(): ReadyBroadcast? =
        liveManager.prepared.state.value?.takeIf { it.key == boundReady }

    private fun pressPrimary() {
        if (!ensurePermission()) return
        preparedHere()?.let { liveManager.prepared.startFromOverlay(it.key); return }
        if (!ownsActiveSession()) return
        val session = liveManager.session.value
        if (session.controlBusy || session.wsState != WsState.CONNECTED) return
        when (session.phase) {
            SessionPhase.LIVE -> liveManager.pause()
            SessionPhase.PAUSED -> liveManager.resume()
            else -> Unit
        }
    }

    private fun renderPrepared(state: ReadyBroadcast) {
        if (!ensurePermission()) return
        val status = when (state.stage) {
            ReadyStage.READY -> "已就绪，待开始"
            ReadyStage.STARTING -> "正在核对状态"
            ReadyStage.CHECK -> "启动结果待核对"
        }
        val primary = when (state.stage) {
            ReadyStage.READY -> "开始播报"
            ReadyStage.STARTING -> "请稍候"
            ReadyStage.CHECK -> "核对状态"
        }
        ballView?.findViewById<TextView>(R.id.tv_status)?.text = status
        ballView?.findViewById<Button>(R.id.btn_ball_primary)?.apply { text = primary; isEnabled = state.stage != ReadyStage.STARTING }
        if (!expanded) return
        panelView?.let { panel ->
            panel.findViewById<TextView>(R.id.tv_panel_title).text = state.name
            panel.findViewById<TextView>(R.id.tv_panel_status).apply {
                text = status; isSelected = true; isActivated = false
            }
            panel.findViewById<View>(R.id.tv_panel_ready_hint).visibility = View.VISIBLE
            panel.findViewById<Button>(R.id.btn_panel_toggle).apply { text = primary; isEnabled = state.stage != ReadyStage.STARTING }
            panel.findViewById<View>(R.id.panel_active_controls).visibility = View.GONE
            panel.findViewById<View>(R.id.panel_playback_summary).visibility = View.GONE
            panel.findViewById<Button>(R.id.btn_panel_details).visibility = View.GONE
            panel.findViewById<View>(R.id.panel_details).visibility = View.GONE
            panel.findViewById<TextView>(R.id.tv_panel_alarm).apply {
                text = state.message.orEmpty()
                visibility = if (state.message == null) View.GONE else View.VISIBLE
            }
        }
    }

    private fun updateDetails(panel: View) {
        val running = ownsActiveSession()
        panel.findViewById<Button>(R.id.btn_panel_details).apply {
            visibility = if (running) View.VISIBLE else View.GONE
            text = if (detailsVisible) "收起详情" else "弹幕与音频详情"
        }
        panel.findViewById<View>(R.id.panel_details).visibility = if (running && detailsVisible) View.VISIBLE else View.GONE
        if (expanded) panel.post { ballParams?.let { if (expanded && panel === panelView) anchorPanel(panel, it) } }
    }

    private fun confirmStop() {
        val key = boundKey ?: return
        if (!ownsActiveSession() || !ensurePermission() || stopDialog != null) return
        val dialog = AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
            .setTitle("结束这场播报？").setMessage("将结束 Liora 播报和弹幕采集。不会关闭直播伴侣。")
            .setNegativeButton("继续播报", null)
            .setPositiveButton("结束播报") { _, _ -> if (boundKey == key && ownsActiveSession()) liveManager.endFromOverlay(key) }.create()
        dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
        dialog.setOnDismissListener { if (stopDialog === dialog) stopDialog = null }
        if (runCatching { dialog.show() }.isSuccess) stopDialog = dialog
        else Toast.makeText(this, "请回 Liora 首页结束播报", Toast.LENGTH_SHORT).show()
    }

    private fun overlayError(message: String) {
        boundReady?.let { key -> liveManager.prepared.update(key) { it.copy(visible = false, opening = false, message = message) } }
        boundKey?.let { liveManager.updateOverlay(it, false, message) }
    }

    private fun openInterjection() {
        val key = boundKey ?: return
        if (editor != null || sending?.isActive == true || !liveManager.session.value.canInterject(key)) return
        val builder = AlertDialog.Builder(this, android.R.style.Theme_Material_Light_Dialog_Alert)
        val field = EditText(builder.context).apply {
            hint = "输入要播报的内容，最多 100 字"
            filters = arrayOf(InputFilter.LengthFilter(100))
            minLines = 2
            maxLines = 4
        }
        val dialog = builder.setTitle("临时插话").setView(field)
            .setNegativeButton("取消", null).setPositiveButton("发送插话", null).create()
        dialog.window?.apply {
            setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE or
                WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        }
        dialog.setOnDismissListener { if (editor === dialog) editor = null }
        if (runCatching { dialog.show() }.isFailure) {
            Toast.makeText(this, "无法打开输入框，请在播报卡插话", Toast.LENGTH_SHORT).show()
            return
        }
        editor = dialog
        field.requestFocus()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val text = field.text.toString().trim()
            if (text.isBlank()) {
                field.error = "请输入插话内容"
                return@setOnClickListener
            }
            if (sending?.isActive == true || editor !== dialog) return@setOnClickListener
            if (boundKey != key || !liveManager.session.value.canInterject(key)) {
                dialog.dismiss()
                return@setOnClickListener
            }
            dialog.dismiss()
            sending = scope.launch {
                val delivered = try {
                    api.manualSpeak(key.taskId, ManualSpeakRequest(text), IdentityTag(key.identityEpoch)).delivered
                } catch (cancel: kotlinx.coroutines.CancellationException) {
                    throw cancel
                } catch (_: Exception) {
                    null
                }
                if (boundKey != key || liveManager.session.value.key != key) return@launch
                val feedback = when (delivered) {
                    true -> "插话已下发"
                    false -> "插话未送达，请检查播放连接"
                    null -> "未确认送达，请先核对播报记录"
                }
                sending = null
                Toast.makeText(this@FloatingWindowService, feedback, Toast.LENGTH_SHORT).show()
                renderPanel(lastSnapshot)
            }
            renderPanel(lastSnapshot)
        }
    }

    private fun bindPanelActions(panel: View) {
        val ready = boundReady
        val live = boundKey
        fun bind(id: Int, action: () -> Unit) {
            panel.findViewById<Button>(id).setOnClickListener {
                if (expanded && panelAdded && panel === panelView && ready == boundReady && live == boundKey) action()
            }
        }
        bind(R.id.btn_panel_interject, ::openInterjection)
        bind(R.id.btn_panel_toggle, ::pressPrimary)
        bind(R.id.btn_panel_stop, ::confirmStop)
        bind(R.id.btn_panel_details) { detailsVisible = !detailsVisible; updateDetails(panel) }
        bind(R.id.btn_panel_skip) { if (ownsActiveSession()) liveManager.skip() }
        bind(R.id.btn_panel_retry) { if (ownsActiveSession()) live?.taskId?.let(liveManager::retryCollector) }
        bind(R.id.btn_panel_collapse, ::collapsePanel)
        bind(R.id.btn_panel_close) { stopSelf() } // Hide only; keep any active broadcast.
    }

    private fun render(snapshot: UiSnapshot) {
        if (!started) return
        if (!ensurePermission()) return
        val status = if (snapshot.session.waitingForLive && snapshot.session.phase == SessionPhase.LIVE)
            getString(R.string.live_waiting_short) else statusLabel(snapshot.session.status)
        ballView?.findViewById<TextView>(R.id.tv_status)?.text = status
        ballView?.findViewById<Button>(R.id.btn_ball_primary)?.apply {
            text = if (snapshot.session.phase == SessionPhase.PAUSED) "继续" else "暂停"
            isEnabled = !snapshot.session.controlBusy && snapshot.session.wsState == WsState.CONNECTED &&
                snapshot.session.phase in setOf(SessionPhase.LIVE, SessionPhase.PAUSED)
        }
        if (expanded) renderPanel(snapshot)
    }

    /** 每次挂载或更新都检查悬浮窗权限；被系统撤权立即清理，不保留半透明残影。 */
    private fun ensurePermission(): Boolean {
        if (Settings.canDrawOverlays(this)) return true
        overlayError("悬浮窗权限已失效。请回 Liora 操作或重新授权。")
        removeAllSafely()
        stopSelf()
        return false
    }

    private fun statusRes(status: String): Int = when (status) {
        "idle" -> R.string.floating_status_idle
        "connecting" -> R.string.floating_status_connecting
        "live" -> R.string.floating_status_live
        "paused" -> R.string.floating_status_paused
        "stopped" -> R.string.floating_status_stopped
        else -> R.string.floating_status_unknown
    }

    private fun statusLabel(status: String): String = getString(statusRes(status))

    private fun renderPanel(snapshot: UiSnapshot?) {
        val panel = panelView ?: return
        if (snapshot == null) return
        val session = snapshot.session
        panel.findViewById<View>(R.id.panel_active_controls).visibility = View.VISIBLE
        panel.findViewById<View>(R.id.panel_playback_summary).visibility = View.VISIBLE
        updateDetails(panel)
        val status = if (session.waitingForLive && session.phase == SessionPhase.LIVE)
            R.string.live_waiting else statusRes(session.status)
        val label = getString(status)
        val role = getString(
            when (session.currentRole) {
                "anchor" -> R.string.role_anchor
                "assistant" -> R.string.role_assistant
                else -> R.string.role_unknown
            }
        )
        val statusWithRole = getString(R.string.floating_status_with_role, label, role)
        panel.findViewById<TextView>(R.id.tv_panel_title).text = session.taskName.ifBlank { getString(R.string.floating_panel_title) }
        panel.findViewById<TextView>(R.id.tv_panel_status).apply {
            text = statusWithRole; isSelected = false; isActivated = session.phase == SessionPhase.LIVE
        }
        panel.findViewById<View>(R.id.tv_panel_ready_hint).visibility = View.GONE

        // 当前播报：只显示本机播放器真正在播的句子。
        val playback = snapshot.playback
        panel.findViewById<TextView>(R.id.tv_panel_playback).text = when {
            playback.playing && playback.currentText.isNotBlank() -> playback.currentText.take(90)
            session.phase == SessionPhase.PAUSED -> getString(R.string.floating_panel_playback_paused)
            else -> getString(R.string.floating_panel_no_playback)
        }

        // 告警：断流、状态刷新超时、控制错误/提示、采集错误与终态原因。
        panel.findViewById<TextView>(R.id.tv_panel_audio).text = snapshot.output?.summary.orEmpty()
        val alarms = buildList {
            snapshot.output?.warning?.let(::add)
            if (session.wsState == WsState.RECONNECTING) add(session.wsError ?: "直播控制连接已断开，正在重连")
            if (session.statsHealth == StatsHealth.FAILED || session.statsHealth == StatsHealth.STALE) add("任务状态刷新异常，正在重试")
            session.controlError?.takeIf { it.isNotBlank() }?.let(::add)
            session.controlMessage?.takeIf { it.isNotBlank() }?.let(::add)
            session.lastError?.takeIf { it.isNotBlank() }?.let(::add)
            session.collectorError?.takeIf { it.isNotBlank() }?.let(::add)
            session.overlayError?.takeIf { it.isNotBlank() }?.let(::add)
            if (session.phase == SessionPhase.STOPPED) terminalReasonText(session.terminalReason).takeIf { it.isNotBlank() }?.let(::add)
        }.distinct()
        val alarmView = panel.findViewById<TextView>(R.id.tv_panel_alarm)
        alarmView.visibility = if (alarms.isEmpty()) View.GONE else View.VISIBLE
        alarmView.text = alarms.joinToString("\n")

        // 采集状态：人工 / 未采集 / 已结束 / 等待首条事件 / 无帧超时 / 正常；来源徽标明确区分人工与真实。
        val taskId = session.taskId
        val collectorState = snapshot.collectors[taskId]
        val remote = session.lastStats?.danmaku_source
        val configuredSource = session.configuredSource.ifBlank { session.danmakuSource }
        val presentation = CollectorPresentationPolicy.present(
            CollectorSnapshot(
                configuredSource = configuredSource,
                configuredRunning = collectorState?.startRequested,
                remoteKind = remote?.kind,
                remoteRunning = remote?.running,
                alive = remote?.alive,
                reconnects = remote?.reconnects,
                liveEnded = remote?.live_ended,
                lastFrameAgoMs = remote?.last_frame_ago?.let { (it * 1000).toLong() },
                localMounted = collectorState?.mounted,
                localFinished = collectorState?.finished == true,
                localError = collectorState?.lastError,
                actionBusy = collectorState?.busy == true,
                nowMs = System.currentTimeMillis(),
            )
        )
        val badge = InteractionPolicy.sourceLabel(configuredSource)
        panel.findViewById<TextView>(R.id.tv_panel_collector).text =
            getString(R.string.floating_panel_collector_prefix) + "[" + badge + "] " + presentation.text
        val retry = panel.findViewById<Button>(R.id.btn_panel_retry)
        retry.visibility = if (presentation.canRetry) View.VISIBLE else View.GONE
        retry.isEnabled = collectorState?.busy != true && taskId > 0

        // 互动消息：最多 50 条，面板展示最近几条。
        val messages = session.messages
        val interactions = panel.findViewById<TextView>(R.id.tv_panel_interactions)
        interactions.text = if (messages.isEmpty()) {
            getString(R.string.floating_panel_no_interaction)
        } else {
            formatInteractions(messages.takeLast(7))
        }

        // 暂停/继续与跳过按钮仅在对应服务端状态可用时点击。
        val toggle = panel.findViewById<Button>(R.id.btn_panel_toggle)
        val canToggle = !session.controlBusy && session.wsState == WsState.CONNECTED &&
            (session.phase == SessionPhase.LIVE || session.phase == SessionPhase.PAUSED)
        toggle.isEnabled = canToggle
        toggle.text = getString(if (session.phase == SessionPhase.PAUSED) R.string.floating_btn_resume else R.string.floating_btn_pause)
        val skip = panel.findViewById<Button>(R.id.btn_panel_skip)
        skip.isEnabled = session.canSkipCurrent
        val canSend = boundKey?.let(session::canInterject) == true
        if (!canSend) editor?.dismiss()
        panel.findViewById<Button>(R.id.btn_panel_interject).isEnabled = canSend && sending?.isActive != true
    }

    private fun formatInteractions(items: List<Interaction>): String =
        items.joinToString("\n") { item ->
            val source = item.source ?: "人工"
            "[$source] ${item.nickname}：${item.content}"
        }

    private fun addSafely(view: View, params: WindowManager.LayoutParams): Boolean =
        runCatching { wm.addView(view, params) }.isSuccess

    private fun updateLayoutSafely(view: View, params: WindowManager.LayoutParams) {
        runCatching { wm.updateViewLayout(view, params) }.onFailure {
            removeAllSafely()
            stopSelf()
        }
    }

    private fun removeViewSafely(view: View, added: Boolean) {
        if (!added) return
        runCatching { wm.removeView(view) }
    }

    private fun removeAllSafely() {
        sending?.cancel()
        sending = null
        collapsePanel()
        ballView?.let { removeViewSafely(it, ballAdded) }
        ballAdded = false
        panelAdded = false
    }

    override fun onDestroy() {
        runCatching { getSystemService(android.app.AppOpsManager::class.java).stopWatchingMode(permissionWatcher) }
        stopPreparedForeground()
        started = false
        boundKey?.let(liveManager::overlayClosed)
        boundReady?.let { key -> liveManager.prepared.update(key) { it.copy(visible = false, opening = false) } }
        boundKey = null
        boundReady = null
        scope.cancel()
        removeAllSafely()
        super.onDestroy()
    }

    internal companion object {
        private const val PREPARED = "overlay.prepared"
        private const val IDENTITY = "overlay.identity"
        private const val SESSION = "overlay.session"
        private const val TASK = "overlay.task"

        fun intentForPrepared(context: Context, key: ReadyKey): Intent =
            Intent(context, FloatingWindowService::class.java)
                .putExtra(IDENTITY, key.identityEpoch).putExtra(TASK, key.taskId).putExtra(PREPARED, key.token)

        private fun Intent.readyKey(): ReadyKey? {
            val token = getStringExtra(PREPARED) ?: return null
            return ReadyKey(token, getIntExtra(TASK, -1), getLongExtra(IDENTITY, -1))
        }

        fun intentForSession(context: Context, key: SessionKey): Intent =
            Intent(context, FloatingWindowService::class.java)
                .putExtra(IDENTITY, key.identityEpoch)
                .putExtra(SESSION, key.epoch)
                .putExtra(TASK, key.taskId)

        private fun Intent.sessionKey(): SessionKey? {
            if (!hasExtra(IDENTITY) || !hasExtra(SESSION) || !hasExtra(TASK)) return null
            return SessionKey(getLongExtra(IDENTITY, -1), getLongExtra(SESSION, -1), getIntExtra(TASK, -1))
        }
    }
}