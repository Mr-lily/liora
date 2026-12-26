package app.liora.selfhost.ui.screen

import android.content.Intent
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.ui.layout.layout
import androidx.compose.ui.unit.offset
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.liora.selfhost.R
import app.liora.selfhost.device.DeviceInfo
import app.liora.selfhost.floating.OverlayOpenDecision
import app.liora.selfhost.live.ReadyBroadcast
import app.liora.selfhost.live.ReadyKey
import app.liora.selfhost.live.ReadyStage
import app.liora.selfhost.live.LiveSession
import app.liora.selfhost.live.SessionKey
import app.liora.selfhost.live.SessionPhase
import app.liora.selfhost.live.StatsHealth
import app.liora.selfhost.live.WsState
import app.liora.selfhost.live.terminalReasonText
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.ScheduleConfig
import app.liora.selfhost.ui.theme.LioraIcons
import app.liora.selfhost.ui.theme.LioraPalette
import app.liora.selfhost.ui.theme.LioraType

@Composable
fun TaskScreen(
    vm: TaskViewModel,
    onOpenSelfCheck: () -> Unit,
    onOpenManage: () -> Unit,
    onNewTask: () -> Unit,
    onEditTask: (Int) -> Unit,
    onOpenDanmaku: (Int?) -> Unit,
) {
    val state by vm.state.collectAsState()
    val ready by vm.preparedBroadcast.collectAsState()
    val session by vm.session.collectAsState()
    val queueSize by vm.queueSize.collectAsState()
    val output by vm.outputStatus.collectAsState()
    val context = LocalContext.current
    val snackbar = remember { SnackbarHostState() }
    var showSwitch by remember { mutableStateOf(false) }
    var showManual by remember { mutableStateOf(false) }
    var stopTarget by remember { mutableStateOf<LiveTaskOut?>(null) }
    var overlayAllowed by remember { mutableStateOf(Settings.canDrawOverlays(context)) }
    var overlayPermissionKey by remember { mutableStateOf<SessionKey?>(null) }
    var preparedPermissionKey by remember { mutableStateOf<ReadyKey?>(null) }
    val overlayLauncher = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        val key = overlayPermissionKey
        overlayPermissionKey = null
        overlayAllowed = Settings.canDrawOverlays(context)
        if (key != null && overlayAllowed) vm.openOverlay(key)
        val preparedKey = preparedPermissionKey
        preparedPermissionKey = null
        if (preparedKey != null && overlayAllowed) vm.openPreparedOverlay(preparedKey)
    }
    LifecycleResumeEffect(Unit) {
        overlayAllowed = Settings.canDrawOverlays(context)
        if (!overlayAllowed) vm.preparedPermissionLost()
        onPauseOrDispose {}
    }

    LaunchedEffect(state.message) {
        state.message?.let {
            snackbar.showSnackbar(it)
            vm.consumeMessage()
        }
    }

    val activeSession = session.taskId > 0 && session.status != "stopped" && session.status != "idle"
    val activeTask = state.tasks.firstOrNull { it.id == session.taskId } ?: if (activeSession) {
        LiveTaskOut(
            id = session.taskId,
            room_id = 0,
            name = "任务 #${session.taskId}",
            status = "running",
            anchor_voice_id = null,
            assistant_voice_id = null,
            schedule_config = ScheduleConfig(),


            createdAt = "",
        )
    } else {
        null
    }
    val selected = state.selectedTask
    val sessionBusyForOther = activeSession && selected != null && selected.id != session.taskId

    Box(Modifier.fillMaxSize().background(homeSkyBrush())) {
        Scaffold(
            containerColor = Color.Transparent,
            snackbarHost = { SnackbarHost(snackbar) },
        ) { scaffoldPadding ->
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(scaffoldPadding),
                contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 4.dp, bottom = 14.dp),
                verticalArrangement = Arrangement.spacedBy(0.dp),
            ) {
                item {
                    Row(
                        Modifier.fillMaxWidth().heightIn(min = 56.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        BrandWord(Modifier.weight(1f), markSize = 25.dp)
                        TextButton(
                            onClick = onOpenManage,
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                        ) {
                            Text(
                                "任务管理",
                                color = MaterialTheme.colorScheme.primary,
                                fontSize = 15.sp,
                                fontWeight = FontWeight.SemiBold,
                            )
                        }
                    }
                }
                if (state.refreshing && state.tasks.isNotEmpty()) item { LoadingLine(true) }
                state.error?.let { error -> item { Spacer(Modifier.height(10.dp)); MessageBanner(error, error = true, onRetry = vm::refresh) } }
                state.operationError?.let { error -> item { Spacer(Modifier.height(10.dp)); MessageBanner(error, error = true) } }
                if (session.taskId > 0 && session.status == "stopped") {
                    item { Spacer(Modifier.height(10.dp)); MessageBanner("任务 #${session.taskId}：" + terminalReasonText(session.terminalReason), error = false) }
                }
                if (activeSession && activeTask != null) {
                    val roomNumber = HomePolicy.platformRoomNumber(activeTask, state.rooms)
                    item {
                        Spacer(Modifier.height(18.dp))
                        Column(Modifier.fillMaxWidth()) {
                            Text(
                                when (session.status) {
                                    "paused" -> "已暂停"
                                    "connecting" -> "正在核对状态"
                                    else -> if (session.waitingForLive) stringResource(R.string.live_waiting) else "正在播报"
                                },
                                style = LioraType.kicker,
                            )
                            Spacer(Modifier.height(5.dp))
                            Text(activeTask.name, style = LioraType.pageTitle, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Spacer(Modifier.height(4.dp))
                            Text("直播间 $roomNumber", style = LioraType.kicker)
                        }
                    }
                    item { Spacer(Modifier.height(16.dp)) }
                    item {
                        ActiveLiveCard(
                            session = session,
                            queueSize = queueSize,
                            output = output,
                            busy = state.actionTaskId == activeTask.id,
                            onToggle = { if (session.phase == SessionPhase.PAUSED) vm.resume() else vm.pause() },
                            onSkip = vm::skip,
                            overlayAllowed = overlayAllowed,
                            onFloating = {
                                session.key?.let { key ->
                                    if (overlayPermissionKey == null && vm.openOverlay(key) == OverlayOpenDecision.NEED_PERMISSION) {
                                        overlayPermissionKey = key
                                        val opened = runCatching { overlayLauncher.launch(DeviceInfo.overlaySettingsIntent(context)) }.isSuccess ||
                                            runCatching { overlayLauncher.launch(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION)) }.isSuccess
                                        if (!opened) {
                                            overlayPermissionKey = null
                                            vm.reportOverlayPermissionUnavailable(key)
                                        }
                                    }
                                }
                            },
                            onDanmaku = { onOpenDanmaku(activeTask.id) },
                            onManualSpeak = { showManual = true },
                            onStop = { stopTarget = activeTask },
                        )
                    }
                    if (sessionBusyForOther) {
                        item {
                            Spacer(Modifier.height(12.dp))
                            MessageBanner("下次待播任务已切为「${selected?.name ?: "其他任务"}」，结束当前播报后可准备。")
                        }
                    }
                } else if (state.loading && state.tasks.isEmpty()) {
                    item { Spacer(Modifier.height(24.dp)); LoadingLine(true) }
                } else if (state.tasks.isEmpty()) {
                    item {
                        HappyEmptyHome(Modifier.heightIn(130.dp, 286.dp).fillParentMaxHeight(0.31f), onNewTask)
                    }
                } else if (selected != null) {
                    item {
                        HomeTaskHero(
                            artModifier = Modifier.heightIn(130.dp, 286.dp).fillParentMaxHeight(0.31f),
                            onOpenSelfCheck = onOpenSelfCheck,
                            onChange = { voice, source, done ->
                                vm.updateTask(selected, selected.name, voice, selected.assistant_voice_id, source, done)
                            },
                            task = selected,
                            state = state,
                            activeSession = activeSession,
                            sessionBusyForOther = sessionBusyForOther,
                            activeSessionTaskId = session.taskId,
                            onSwitch = { showSwitch = true },
                            ready = ready?.takeIf { it.key.taskId == selected.id },
                            overlayAllowed = overlayAllowed,
                            onOpenReady = { key ->
                                if (vm.openPreparedOverlay(key) == OverlayOpenDecision.NEED_PERMISSION) {
                                    preparedPermissionKey = key
                                    val opened = runCatching { overlayLauncher.launch(DeviceInfo.overlaySettingsIntent(context)) }.isSuccess ||
                                        runCatching { overlayLauncher.launch(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION)) }.isSuccess
                                    if (!opened) preparedPermissionKey = null
                                }
                            },
                            onPrepare = vm::prepareSelected,
                            onCancelPrepared = vm::cancelPrepared,
                            onStart = vm::startFromPage,
                            onAttach = { vm.attach(selected) },
                            onStop = { stopTarget = selected },
                            onEdit = { onEditTask(selected.id) },
                        )
                    }
                }
            }
        }
    }

    val interrupted = state.tasks.firstOrNull {
        it.id == state.interruptedPlaybackTaskId && (it.status == "running" || it.status == "paused")
    }
    if (interrupted != null && !activeSession && stopTarget == null && !showSwitch && !showManual && state.actionTaskId == null) {
        val remoteState = if (interrupted.status == "paused") "已暂停" else "仍在运行"
        AlertDialog(
            onDismissRequest = vm::dismissInterruptedPlayback,
            title = { Text("上次本机播报已中断") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("系统将上次退出记为“用户请求”，无法判断是谁操作。")
                    Text("「${interrupted.name}」在服务器上$remoteState。可点「接入播报」接回本机，或点「结束播报」停止任务。")
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    if (selected?.id != interrupted.id) vm.selectTask(interrupted.id)
                    vm.dismissInterruptedPlayback()
                }) { Text(if (selected?.id == interrupted.id) "知道了" else "查看这项任务") }
            },
            dismissButton = {
                if (selected?.id != interrupted.id) TextButton(onClick = vm::dismissInterruptedPlayback) { Text("稍后") }
            },
        )
    }

    if (showSwitch) {
        TaskSwitchSheet(
            state = state,
            activeTaskName = if (activeSession) session.taskName.ifBlank {
                state.tasks.firstOrNull { it.id == session.taskId }?.name ?: "任务 #${session.taskId}"
            } else null,
            onSelect = { id ->
                vm.selectTask(id)
                showSwitch = false
            },
            onDismiss = { showSwitch = false },
        )
    }
    if (showManual) {
        ManualSpeakDialog(
            value = state.manualText,
            busy = state.manualBusy,
            onValueChange = vm::onManualText,
            onSend = {
                vm.manualTrigger()
                showManual = false
            },
            onDismiss = {
                if (!state.manualBusy) showManual = false
            },
        )
    }
    stopTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { if (state.actionTaskId == null) stopTarget = null },
            title = { Text("结束这场播报？") },
            text = { Text("结束后会断开本机播报控制与悬浮窗，服务端任务也会停止。") },
            confirmButton = {
                TextButton(
                    onClick = {
                        stopTarget = null
                        vm.stop(target)
                    },
                    enabled = state.actionTaskId == null,
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text("结束播报") }
            },
            dismissButton = {
                TextButton(onClick = { stopTarget = null }, enabled = state.actionTaskId == null) { Text("继续播报") }
            },
        )
    }
}

@Composable
internal fun homeSkyBrush(): Brush {
    val scheme = MaterialTheme.colorScheme
    if (isSystemInDarkTheme()) return Brush.verticalGradient(listOf(scheme.background, scheme.background))
    return Brush.verticalGradient(
        0f to Color(0xFFE0F0F7),
        0.36f to Color(0xFFF0F6F4),
        0.72f to LioraPalette.Canvas,
        1f to LioraPalette.Canvas,
    )
}

@Composable
private fun HappyEmptyHome(artModifier: Modifier, onNewTask: () -> Unit) {
    Column(Modifier.fillMaxWidth()) {
        Spacer(Modifier.height(18.dp))
        Text("开始使用", style = LioraType.kicker)
        Spacer(Modifier.height(6.dp))
        Text("还没有直播任务", style = LioraType.pageTitle)
        Spacer(Modifier.height(8.dp))
        Text("先选择直播间和音色，创建后即可在这里准备开播。", style = LioraType.body, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Spacer(Modifier.height(10.dp))
        LakeMorningArt(artModifier)
        Spacer(Modifier.height(28.dp))
        PrimaryGradientButton(
            text = "创建首个任务",
            onClick = onNewTask,
            modifier = Modifier.fillMaxWidth(),
            leadingIcon = LioraIcons.Plus,
        )
        Spacer(Modifier.height(10.dp))
        Text(
            "准备开播后，点开始才会出声",
            style = LioraType.caption,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

@Composable
private fun HomeTaskHero(
    artModifier: Modifier,
    onOpenSelfCheck: () -> Unit,
    onChange: (Int?, String, () -> Unit) -> Unit,
    task: LiveTaskOut,
    state: TaskUiState,
    activeSession: Boolean,
    sessionBusyForOther: Boolean,
    activeSessionTaskId: Int,
    onSwitch: () -> Unit,
    onPrepare: () -> Unit,
    ready: ReadyBroadcast?,
    overlayAllowed: Boolean,
    onOpenReady: (ReadyKey) -> Unit,
    onCancelPrepared: (ReadyKey) -> Unit,
    onStart: (ReadyKey) -> Unit,
    onAttach: () -> Unit,
    onStop: () -> Unit,
    onEdit: () -> Unit,
) {
    val prepared = ready != null
    val busy = state.actionTaskId != null || ready?.stage == ReadyStage.STARTING
    val anchorVoice = state.voices.firstOrNull { it.id == task.anchor_voice_id }?.name ?: "未设置"
    val source = task.schedule_config.danmaku_source
    var picker by remember(task.id) { mutableStateOf<HomePicker?>(null) }
    val roomNumberRaw = HomePolicy.platformRoomNumber(task, state.rooms)
    val roomNumber = if (roomNumberRaw == "未加载") "开播后可补填" else roomNumberRaw
    val serverRunning = task.status == "running" || task.status == "paused"
    val canSwitch = !prepared && !serverRunning && !activeSession

    Column(Modifier.fillMaxWidth()) {
        Spacer(Modifier.height(18.dp))
        Text(
            when {
                prepared -> "已就绪，待开始"
                serverRunning -> taskStatusLabel(task.status)
                else -> "上次使用"
            },
            style = LioraType.kicker,
        )
        Spacer(Modifier.height(5.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                task.name,
                style = LioraType.pageTitle,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (canSwitch) {
                TextButton(
                    onClick = onSwitch,
                    enabled = state.tasks.isNotEmpty() && state.actionTaskId == null,
                    contentPadding = PaddingValues(start = 8.dp, end = 0.dp),
                    modifier = Modifier.heightIn(min = 48.dp),
                ) {
                    Icon(LioraIcons.Swap, contentDescription = null, modifier = Modifier.size(19.dp))
                    Spacer(Modifier.width(5.dp))
                    Text("切换", color = MaterialTheme.colorScheme.primary, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }
        Spacer(Modifier.height(3.dp))
        Text(
            if (roomNumber == "开播后可补填") "开播后可补填直播间" else "直播间 $roomNumber",
            style = LioraType.kicker,
        )
        Spacer(Modifier.height(10.dp))
        LakeMorningArt(artModifier)
        Spacer(Modifier.height(8.dp))

        when {
            sessionBusyForOther -> {
                MessageBanner("正在播报「${state.tasks.firstOrNull { it.id == activeSessionTaskId }?.name ?: "其他任务"}」，结束后才能准备此任务。")
                Spacer(Modifier.height(14.dp))
                SoftActionButton(
                    text = "编辑任务",
                    onClick = onEdit,
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            ready != null -> {
                MessageBanner(ready.message ?: if (ready.visible)
                    "保持静音。切到直播伴侣，准备好后点悬浮窗里的「开始播报」。"
                else "还没有打开悬浮窗。你可以打开它，或在本页手动开始。")
                Spacer(Modifier.height(12.dp))
                if (!ready.visible) {
                    PrimaryGradientButton(
                        text = if (!overlayAllowed) "开启悬浮窗权限" else "打开悬浮窗",
                        onClick = { onOpenReady(ready.key) }, enabled = !busy && !ready.opening,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    TextButton(onClick = { onStart(ready.key) }, enabled = !busy,
                        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
                        Text(if (ready.stage == ReadyStage.CHECK) "核对任务状态" else "在本页开始播报")
                    }
                }
                SoftActionButton(
                    text = "取消准备", onClick = { onCancelPrepared(ready.key) },
                    enabled = !busy, modifier = Modifier.fillMaxWidth(),
                )
            }
            serverRunning -> {
                val remoteState = if (task.status == "paused") "服务器上的任务已暂停" else "服务器上的任务仍在运行"
                MessageBanner("$remoteState，本机尚未接入。接入不会重复开播，也可以直接结束任务。")
                Spacer(Modifier.height(16.dp))
                PrimaryGradientButton(
                    text = "接入播报",
                    onClick = onAttach,
                    enabled = !busy,
                    loading = busy,
                    leadingIcon = LioraIcons.Play,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(6.dp))
                TextButton(
                    onClick = onStop,
                    enabled = !busy,
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                ) { Text("结束播报") }
            }
            else -> {
                val context = LocalContext.current
                var report by remember { mutableStateOf(DeviceInfo.collect(context)) }
                LifecycleResumeEffect(Unit) {
                    report = DeviceInfo.collect(context)
                    onPauseOrDispose {}
                }
                val check = HomePolicy.checkLabel(report)
                ConfigLine(LioraIcons.Mic, "播报音色", anchorVoice, !busy) { picker = HomePicker.VOICE }
                ConfigLine(LioraIcons.Msg, "弹幕来源", HomePolicy.sourceLabel(source), !busy) { picker = HomePicker.SOURCE }
                ConfigLine(LioraIcons.Shield, "开播检查", check, true, onOpenSelfCheck)
                picker?.let { field ->
                    HomePickerSheet(field, state, task, onDismiss = { picker = null }, onChange = onChange)
                }
                Spacer(Modifier.height(14.dp))
                PrimaryGradientButton(
                    text = "开播",
                    onClick = onPrepare,
                    enabled = !busy,
                    loading = busy,
                    trailingIcon = LioraIcons.Arrow,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(10.dp))
                Text(
                    "开播只打开悬浮窗，不会出声。切到直播伴侣后，点悬浮窗里的「开始播报」。",
                    style = LioraType.caption,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

private enum class HomePicker { VOICE, SOURCE }

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun HomePickerSheet(
    field: HomePicker,
    state: TaskUiState,
    task: LiveTaskOut,
    onDismiss: () -> Unit,
    onChange: (Int?, String, () -> Unit) -> Unit,
) {
    val voiceMode = field == HomePicker.VOICE
    val source = task.schedule_config.danmaku_source
    val options = if (voiceMode) {
        state.voices.filter { it.status == "ready" }.map { it.id.toString() to it.name }
    } else {
        listOf(HomePolicy.DANMAKU_MANUAL to "人工补录", HomePolicy.DANMAKU_AUTHORIZED to "授权弹幕")
    }
    val current = if (voiceMode) task.anchor_voice_id?.toString() else source
    val busy = state.actionTaskId != null
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(topStart = 32.dp, topEnd = 32.dp),
        dragHandle = null,
    ) {
        LazyColumn(contentPadding = PaddingValues(horizontal = 24.dp, vertical = 16.dp)) {
            item {
                SheetHeader(if (voiceMode) "播报音色" else "弹幕来源", onClose = onDismiss)
                Text(
                    if (voiceMode) "选择后保存为当前任务的主播音色。"
                    else "选择后保存到当前任务。自动接收需先对接授权服务，人工补录仅使用手动添加的内容。",
                    style = LioraType.caption,
                )
                if (busy) LoadingLine(true)
                state.operationError?.let { MessageBanner(it, error = true) }
                if (options.isEmpty()) Text("暂无可用音色", style = LioraType.body)
            }
            items(options, key = { it.first }) { (key, label) ->
                LioraFlatRow(
                    title = label,
                    meta = if (key == current) "已选" else null,
                    onClick = if (busy) null else ({
                        when {
                            key == current -> onDismiss()
                            voiceMode -> onChange(key.toInt(), source, onDismiss)
                            else -> onChange(task.anchor_voice_id, key, onDismiss)
                        }
                    }),
                )
            }
        }
    }
}

@Composable
private fun ConfigLine(icon: ImageVector, label: String, value: String, enabled: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 52.dp).clickable(enabled = enabled, onClick = onClick),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(23.dp))
        Spacer(Modifier.width(12.dp))
        Text(
            label,
            style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.SemiBold),
        )
        Spacer(Modifier.width(8.dp))
        Text(
            value,
            style = LioraType.meta,
            textAlign = TextAlign.End,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f),
        )
        Spacer(Modifier.width(4.dp))
        Icon(LioraIcons.Next, null, Modifier.size(18.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

/** 首页「湖面晨光」：山岚湖面与声波曲线，对应设计稿 art SVG（392×246）。 */
@Composable
internal fun LakeMorningArt(modifier: Modifier) {
    val dark = isSystemInDarkTheme()
    val fade = if (dark) MaterialTheme.colorScheme.background else LioraPalette.Canvas
    // 原型插画跨过内容区两侧各 24dp 的留白，文字与按钮仍留在安全区内。
    Canvas(modifier = modifier.layout { measurable, constraints ->
        val gutter = 24.dp.roundToPx()
        val art = measurable.measure(constraints.offset(horizontal = gutter * 2))
        layout(constraints.maxWidth, art.height) { art.place(-gutter, 0) }
    }.fillMaxWidth()) {
        val w = size.width
        val h = size.height
        fun x(v: Float) = w * v / 392f
        fun y(v: Float) = h * v / 246f

        // 柔光与杏色太阳
        drawCircle(
            brush = Brush.radialGradient(
                colors = listOf(Color(0xCCFFD392), Color(0x00FFF2D6)),
                center = Offset(x(262f), y(94f)),
                radius = x(99f),
            ),
            radius = x(99f),
            center = Offset(x(262f), y(94f)),
        )
        drawCircle(
            brush = Brush.linearGradient(
                colors = listOf(Color(0xFFFFF7D8), Color(0xFFFFAE72)),
                start = Offset(x(262f), y(50f)),
                end = Offset(x(262f), y(138f)),
            ),
            radius = minOf(x(44f), y(52f)),
            center = Offset(x(262f), y(94f)),
        )

        // 远山雾蓝 -> 杏色
        val far = Path().apply {
            moveTo(x(0f), y(84f))
            cubicTo(x(63f), y(65f), x(111f), y(135f), x(171f), y(114f))
            cubicTo(x(231f), y(93f), x(248f), y(101f), x(301f), y(93f))
            cubicTo(x(354f), y(85f), x(363f), y(58f), x(392f), y(56f))
            lineTo(x(392f), y(157f))
            lineTo(x(0f), y(157f))
            close()
        }
        drawPath(
            far,
            Brush.linearGradient(
                colors = listOf(Color(0xFF94C8DF), Color(0xFFBBD8E0), Color(0xFFFFD6B1)),
                start = Offset(x(0f), y(37f)),
                end = Offset(x(392f), y(106f)),
            ),
        )

        // 中景青色波带
        val mid = Path().apply {
            moveTo(x(0f), y(98f))
            cubicTo(x(65f), y(78f), x(95f), y(116f), x(139f), y(129f))
            quadraticTo(x(185f), y(143f), x(220f), y(143f))
            cubicTo(x(311f), y(142f), x(324f), y(89f), x(392f), y(84f))
            lineTo(x(392f), y(162f))
            lineTo(x(0f), y(162f))
            close()
        }
        drawPath(mid, Color(0xFF83BFC8).copy(alpha = 0.7f))

        // 湖面淡青向下融入画布
        val lake = Path().apply {
            moveTo(x(0f), y(134f))
            quadraticTo(x(42f), y(117f), x(109f), y(133f))
            quadraticTo(x(176f), y(149f), x(266f), y(141f))
            quadraticTo(x(341f), y(125f), x(392f), y(138f))
            lineTo(x(392f), y(246f))
            lineTo(x(0f), y(246f))
            close()
        }
        drawPath(
            lake,
            Brush.verticalGradient(
                colors = listOf(Color(0xFFE3F5F1), fade.copy(alpha = 0f)),
                startY = y(134f),
                endY = y(246f),
            ),
        )

        val nearBrush = Brush.verticalGradient(
            0f to Color(0xFF4CA8B1), 0.6f to Color(0xFFA5DEDA), 1f to fade.copy(alpha = 0f),
            startY = y(108f),
            endY = h,
        )
        // 近景两层波峰
        val near1 = Path().apply {
            moveTo(x(0f), y(114f))
            cubicTo(x(90f), y(77f), x(158f), y(196f), x(264f), y(153f))
            quadraticTo(x(355f), y(105f), x(392f), y(109f))
            lineTo(x(392f), y(246f))
            lineTo(x(0f), y(246f))
            close()
        }
        drawPath(near1, nearBrush, alpha = 0.86f)
        val near2 = Path().apply {
            moveTo(x(0f), y(157f))
            cubicTo(x(88f), y(113f), x(206f), y(231f), x(392f), y(132f))
            lineTo(x(392f), y(246f))
            lineTo(x(0f), y(246f))
            close()
        }
        drawPath(near2, nearBrush, alpha = 0.36f)

        // 白色水纹
        val strokeColor = Color.White.copy(alpha = 0.72f)
        val rippleWidth = 1.1.dp.toPx()
        val line1 = Path().apply {
            moveTo(x(0f), y(114f))
            cubicTo(x(90f), y(77f), x(158f), y(196f), x(264f), y(153f))
            quadraticTo(x(355f), y(105f), x(392f), y(109f))
        }
        drawPath(line1, strokeColor, style = Stroke(width = rippleWidth))
        val line2 = Path().apply {
            moveTo(x(0f), y(157f))
            cubicTo(x(88f), y(113f), x(206f), y(231f), x(392f), y(132f))
        }
        drawPath(line2, strokeColor, style = Stroke(width = rippleWidth))
        drawLine(strokeColor, Offset(x(216f), y(141f)), Offset(x(288f), y(141f)), strokeWidth = rippleWidth)
        drawLine(strokeColor, Offset(x(228f), y(146f)), Offset(x(260f), y(146f)), strokeWidth = rippleWidth)
        drawLine(strokeColor, Offset(x(250f), y(136f)), Offset(x(273f), y(136f)), strokeWidth = rippleWidth)

        // 归鸟
        val birdColor = if (dark) Color(0xFF9BB8BF) else Color(0xFF466970)
        val birds = Path().apply {
            moveTo(x(98f), y(60f))
            quadraticTo(x(104f), y(58f), x(108f), y(63f))
            quadraticTo(x(111f), y(57f), x(117f), y(56f))
            moveTo(x(108f), y(47f))
            quadraticTo(x(112f), y(46f), x(115f), y(49f))
            quadraticTo(x(117f), y(45f), x(121f), y(45f))
        }
        drawPath(
            birds,
            birdColor,
            style = Stroke(width = 1.5.dp.toPx(), cap = StrokeCap.Round),
        )
    }
}

@Composable
private fun ActiveLiveCard(
    session: LiveSession,
    queueSize: Int,
    output: app.liora.selfhost.audio.OutputStatus?,
    busy: Boolean,
    onToggle: () -> Unit,
    onSkip: () -> Unit,
    overlayAllowed: Boolean,
    onFloating: () -> Unit,
    onDanmaku: () -> Unit,
    onManualSpeak: () -> Unit,
    onStop: () -> Unit,
) {
    val waiting = session.waitingForLive
    val statusText = if (waiting && session.phase == SessionPhase.LIVE) stringResource(R.string.live_waiting) else when (session.status) {
        "live" -> "正在播报"
        "paused" -> "已暂停"
        "connecting" -> "正在连接"
        else -> session.status
    }
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(26.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("播报控制", style = MaterialTheme.typography.titleMedium)
                    Spacer(Modifier.height(2.dp))
                    Text(
                        "队列 $queueSize 条 · 当前${if (session.currentRole == "anchor") "主播" else "助播"}",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                StatusBadge(statusText, if (session.phase == SessionPhase.LIVE && !waiting) BadgeTone.SUCCESS else BadgeTone.INFO)
            }
            output?.let {
                Text(it.summary, style = LioraType.caption, color = MaterialTheme.colorScheme.onSurfaceVariant)
                it.underruns?.takeIf { events -> events.count > 1 }?.let { events ->
                    Text(stringResource(R.string.playback_review_times, events.timeline),
                        style = LioraType.caption, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                it.warning?.let { warning -> MessageBanner(warning, error = true) }
            }
            if (waiting && session.phase == SessionPhase.LIVE) MessageBanner(stringResource(R.string.live_waiting_hint))
            session.lastError?.let { if (it.isNotBlank()) MessageBanner(it, error = true) }
            if (session.wsState == WsState.RECONNECTING) {
                MessageBanner(session.wsError ?: "直播控制连接已断开，正在重连", error = true)
            }
            if (session.statsHealth == StatsHealth.STALE || session.statsHealth == StatsHealth.FAILED) {
                MessageBanner("任务状态刷新异常，正在重试", error = true)
            }
            session.controlError?.let { if (it.isNotBlank()) MessageBanner(it, error = true) }
            session.controlMessage?.let { if (it.isNotBlank()) MessageBanner(it, error = false) }
            session.overlayError?.let { if (it.isNotBlank()) MessageBanner(it) }
            val wsReady = session.wsState == WsState.CONNECTED
            val canToggle = !session.controlBusy && wsReady &&
                (session.phase == SessionPhase.LIVE || session.phase == SessionPhase.PAUSED)
            PrimaryGradientButton(
                text = when (session.phase) {
                    SessionPhase.LIVE -> "暂停播报"
                    SessionPhase.PAUSED -> "继续播报"
                    SessionPhase.CONNECTING -> "正在核对任务状态"
                    else -> "播报已停止"
                },
                onClick = onToggle,
                enabled = canToggle,
                loading = false,
                leadingIcon = if (session.phase == SessionPhase.PAUSED) LioraIcons.Play else LioraIcons.Pause,
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                SoftActionButton("跳过本条", onSkip, Modifier.weight(1f), enabled = session.canSkipCurrent)
                SoftActionButton(if (overlayAllowed) "悬浮控制" else "开启悬浮窗权限", onFloating, Modifier.weight(1f))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                SoftActionButton("弹幕", onDanmaku, Modifier.weight(1f))
                SoftActionButton("临时插话", onManualSpeak, Modifier.weight(1f), enabled = !waiting)
            }
            TextButton(
                onClick = onStop,
                enabled = !busy,
                colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
            ) { Text("结束播报", fontWeight = FontWeight.SemiBold) }
        }
    }
}

@Composable
private fun ManualSpeakDialog(
    value: String,
    busy: Boolean,
    onValueChange: (String) -> Unit,
    onSend: () -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("临时插话") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("会作为高优先级内容播报，发送后保留明确结果反馈。", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                OutlinedTextField(
                    value = value,
                    onValueChange = onValueChange,
                    label = { Text("插话内容") },
                    minLines = 2,
                    maxLines = 4,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            TextButton(onClick = onSend, enabled = value.isNotBlank() && !busy) { Text("发送插话") }
        },
        dismissButton = {
            TextButton(onClick = onDismiss, enabled = !busy) { Text("取消") }
        },
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TaskSwitchSheet(
    state: TaskUiState,
    activeTaskName: String?,
    onSelect: (Int) -> Unit,
    onDismiss: () -> Unit,
) {
    val sorted = HomePolicy.sortTasksByRecent(state.tasks, state.recentTaskIds)
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = MaterialTheme.colorScheme.surface,
        shape = RoundedCornerShape(topStart = 32.dp, topEnd = 32.dp),
        dragHandle = null,
    ) {
        Column(Modifier.padding(horizontal = 24.dp)) {
            SheetHeader("切换任务", onClose = onDismiss)
            Text(
                if (activeTaskName != null) "正在播报「$activeTaskName」；切换只决定下一次准备的任务，不会启动或打断当前播报。"
                else "只列任务名与直播间；选中后返回首页，不会启动任务。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        LazyColumn(
            contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 8.dp, bottom = 32.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
            modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
        ) {
            items(sorted, key = { it.id }) { task ->
                val isSelected = task.id == state.selectedTaskId
                val statusLabel = taskStatusLabel(task.status)
                LioraFlatRow(
                    title = task.name,
                    subtitle = stringResource(R.string.task_details, statusLabel, HomePolicy.platformRoomNumber(task, state.rooms)) + if (isSelected) " · 当前" else "",
                    icon = LioraIcons.Wave,
                    meta = if (isSelected) "当前" else null,
                    onClick = if (state.actionTaskId == null) ({ onSelect(task.id) }) else null,
                )
            }
        }
    }
}

@Composable
internal fun taskStatusLabel(status: String): String = stringResource(when (status) {
    "idle" -> R.string.task_status_pending
    "running" -> R.string.task_status_running
    "paused" -> R.string.task_status_paused
    "stopped" -> R.string.task_status_stopped
    else -> R.string.task_status_unknown
})
