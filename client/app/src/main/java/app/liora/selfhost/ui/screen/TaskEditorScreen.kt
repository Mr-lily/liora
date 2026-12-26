package app.liora.selfhost.ui.screen

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.network.ScheduleConfig
import app.liora.selfhost.ui.theme.LioraIcons
import app.liora.selfhost.ui.theme.LioraType

@Composable
fun TaskEditorScreen(
    vm: TaskViewModel,
    taskId: Int?,
    onBack: () -> Unit,
    onSaved: () -> Unit = onBack,
    onOpenManage: () -> Unit = onBack,
) {
    val state by vm.state.collectAsState()
    if (taskId == null) {
        NewTaskEditor(vm = vm, state = state, onBack = onBack, onSaved = onSaved, onOpenManage = onOpenManage)
    } else {
        val task = state.tasks.firstOrNull { it.id == taskId }
        if (task == null) {
            EditTaskMissing(taskId = taskId, onBack = onBack)
        } else {
            EditTaskEditor(vm = vm, state = state, task = task, onBack = onBack)
        }
    }
}

@Composable
private fun EditTaskMissing(taskId: Int, onBack: () -> Unit) {
    Scaffold(topBar = { BackHeader(title = "编辑任务", onBack = onBack, topInset = true) }) { padding ->
        Column(Modifier.fillMaxSize().padding(padding).padding(20.dp)) {
            MessageBanner("任务 #$taskId 已不在列表中，请返回任务管理重新选择。", error = true)
        }
    }
}

/** 设计稿里的底部弹层形态：圆角 32dp 暖白面板，内容可滚动，键盘弹出时整体上移。 */
@Composable
private fun EditorSheet(
    title: String,
    onClose: () -> Unit,
    actions: @Composable () -> Unit,
    content: LazyListScope.() -> Unit,
) {
    Box(
        Modifier
            .fillMaxSize()
            .background(Color(0x66102E3E))
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Top)),
    ) {
        Column(
            Modifier
                .align(Alignment.BottomCenter)
                .fillMaxWidth()
                .fillMaxHeight(0.98f)
                .clip(RoundedCornerShape(topStart = 32.dp, topEnd = 32.dp))
                .background(MaterialTheme.colorScheme.surface)
                .imePadding(),
        ) {
            Row(
                Modifier.fillMaxWidth().padding(start = 24.dp, end = 12.dp, top = 18.dp, bottom = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    title,
                    style = MaterialTheme.typography.headlineSmall.copy(fontSize = 26.sp, fontWeight = FontWeight.Bold),
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = onClose, modifier = Modifier.size(48.dp)) {
                    Icon(
                        LioraIcons.Close,
                        contentDescription = "关闭",
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(24.dp),
                    )
                }
            }
            BoxWithConstraints(Modifier.fillMaxSize().navigationBarsPadding()) {
                val pinned = ScriptDetailLayout.pinChrome(maxHeight.value, LocalDensity.current.fontScale)
                Column(Modifier.fillMaxSize()) {
                    LazyColumn(
                        modifier = Modifier.weight(1f).fillMaxWidth(),
                        contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 8.dp, bottom = 20.dp),
                        verticalArrangement = Arrangement.spacedBy(18.dp),
                    ) {
                        content()
                        if (!pinned) item(key = "task-actions") { actions() }
                    }
                    if (pinned) Box(Modifier.padding(horizontal = 24.dp)) { actions() }
                }
            }
        }
    }
}

@Composable
private fun SheetModeButton(
    text: String,
    selected: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val scheme = MaterialTheme.colorScheme
    val shape = RoundedCornerShape(16.dp)
    Box(
        modifier = modifier
            .heightIn(min = 48.dp)
            .clip(shape)
            .background(if (selected) scheme.primary else scheme.surfaceVariant)
            .clickable(enabled = enabled, onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 12.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            text,
            style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.SemiBold),
            color = if (selected) scheme.onPrimary else scheme.onSurface,
            textAlign = TextAlign.Center,
            fontSize = 15.sp,
        )
    }
}

@Composable
private fun SheetLink(
    text: String,
    enabled: Boolean = true,
    onClick: () -> Unit,
) {
    TextButton(
        onClick = onClick,
        enabled = enabled,
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
    ) {
        Text(
            text,
            style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.SemiBold, fontSize = 16.sp),
            color = MaterialTheme.colorScheme.primary,
        )
    }
}

@Composable
private fun NewTaskEditor(vm: TaskViewModel, state: TaskUiState, onBack: () -> Unit, onSaved: () -> Unit, onOpenManage: () -> Unit) {
    val draft = state.draft
    val inputsEnabled = draft.inputsEnabled
    val clipboard = LocalClipboardManager.current
    val voices = state.voices.filter { it.status == "ready" }
    var showMore by remember { mutableStateOf(false) }
    var editRoomNames by remember(state.editingDraftId, draft.mode) { mutableStateOf(false) }
    val roomInput = draft.parsedRoomInput
    LaunchedEffect(draft.mode, draft.roomInputRevision, roomInput, state.editingDraftId, inputsEnabled) {
        if (inputsEnabled && draft.mode == RoomMode.NEW) vm.previewRoom(draft.roomInputRevision, roomInput, state.editingDraftId)
    }
    LaunchedEffect(voices) { vm.applyVoiceDefaults(voices) }

    val savingStage = draft.stage == SubmitStage.Saving || draft.stage == SubmitStage.Creating
    val handleBack = {
        if (!savingStage) {
            vm.leaveEditor()
            onBack()
        }
    }
    BackHandler { handleBack() }

    EditorSheet(title = "新建任务", onClose = handleBack, actions = {
        Column(
            Modifier
                .fillMaxWidth()
                .padding(top = 8.dp, bottom = 10.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            PrimaryGradientButton(
                text = when {
                    draft.stage == SubmitStage.Creating -> "正在保存任务"
                    draft.stage is SubmitStage.Unknown -> "正在核对保存结果"
                    draft.stage is SubmitStage.NeedsReview -> "请先核对新增任务"
                    else -> "保存任务"
                },
                onClick = { vm.createTaskOnly { onSaved() } },
                enabled = draft.canCreate,
                loading = draft.stage == SubmitStage.Creating,
                modifier = Modifier.fillMaxWidth(),
            )
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                TextButton(
                    onClick = vm::saveDraftFromForm,
                    enabled = draft.inputsEnabled,
                    modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    contentPadding = PaddingValues(horizontal = 4.dp),
                ) {
                    Text(
                        when {
                            draft.stage is SubmitStage.NeedsReview -> "更新待核对草稿"
                            state.editingDraftId != null -> "更新本地草稿"
                            else -> "保存到本地草稿"
                        },
                        fontSize = 14.sp,
                        color = MaterialTheme.colorScheme.primary,
                        textAlign = TextAlign.Center,
                    )
                }
                TextButton(
                    onClick = handleBack,
                    enabled = !savingStage,
                    modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                    contentPadding = PaddingValues(horizontal = 4.dp),
                ) {
                    Text(
                        "返回管理",
                        fontSize = 15.sp,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
            }
        }
    }) {
        state.operationError?.let { error -> item { MessageBanner(error, error = true) } }
        if (state.editingDraftId != null) {
            item { Text("正在编辑本地草稿", style = LioraType.caption) }
        }
        item {
            LioraInputField(
                value = draft.name,
                onValueChange = vm::onTaskNameChange,
                label = "任务名称",
                placeholder = "例如：示例景区周末直播",
                enabled = inputsEnabled,
            )
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("直播间", style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurface)
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    SheetModeButton(
                        text = "选择已有直播间",
                        selected = draft.mode == RoomMode.EXISTING,
                        enabled = inputsEnabled,
                        onClick = { vm.onRoomModeChange(RoomMode.EXISTING) },
                        modifier = Modifier.weight(1f),
                    )
                    SheetModeButton(
                        text = "新建直播间",
                        selected = draft.mode == RoomMode.NEW,
                        enabled = inputsEnabled,
                        onClick = { vm.onRoomModeChange(RoomMode.NEW) },
                        modifier = Modifier.weight(1f),
                    )
                }
                Text("可选择已保存的直播间，或粘贴链接添加一个。", style = LioraType.caption)
            }
        }
        if (draft.mode == RoomMode.EXISTING) {
            item {
                DropdownField(
                    label = "",
                    value = draft.selectedRoomId?.toString().orEmpty(),
                    options = state.rooms.map { it.id.toString() to "${it.title.ifBlank { it.anchor_name }}（${it.room_id}）" },
                    onSelected = { vm.selectRoom(it.toIntOrNull()) },
                    enabled = inputsEnabled,
                )
            }
        } else {
            item {
                LioraInputField(
                    value = draft.roomInput,
                    onValueChange = vm::onRoomInputChange,
                    label = "直播间链接或编号（必填）",
                    placeholder = "粘贴整段抖音分享文字、直播链接或编号",
                    enabled = inputsEnabled,
                    trailing = {
                        TextButton(
                            onClick = {
                                clipboard.getText()?.text?.let { vm.onRoomInputChange(it) }
                            },
                            enabled = inputsEnabled,
                            contentPadding = PaddingValues(horizontal = 6.dp),
                            modifier = Modifier.heightIn(min = 36.dp),
                        ) {
                            Text("粘贴", color = MaterialTheme.colorScheme.primary, fontWeight = FontWeight.SemiBold)
                        }
                    },
                )
            }
            item {
                Column {
                    if (draft.roomTitle.isNotBlank()) Text("直播间：" + draft.roomTitle, style = LioraType.caption)
                    if (draft.roomAnchor.isNotBlank()) Text("主播：" + draft.roomAnchor, style = LioraType.caption)
                    if (draft.roomPreviewHint.isNotBlank()) Text(draft.roomPreviewHint, style = LioraType.caption)
                    if (roomInput == RoomInput.Invalid) Text("没有识别到唯一直播链接，请只贴一条抖音直播链接或直接填房号。", style = LioraType.caption)
                    TextButton(onClick = { editRoomNames = !editRoomNames }, enabled = inputsEnabled) {
                        Text(if (editRoomNames) "收起名称" else "编辑名称（选填）")
                    }
                }
            }
            if (editRoomNames) {
                item {
                    LioraInputField(value = draft.roomTitle, onValueChange = vm::onRoomTitleChange,
                        label = "直播间名称（选填）", enabled = inputsEnabled)
                }
                item {
                    LioraInputField(value = draft.roomAnchor, onValueChange = vm::onRoomAnchorChange,
                        label = "主播名称（选填）", enabled = inputsEnabled)
                }
            }
            item {
                SoftActionButton(
                    text = if (draft.stage == SubmitStage.Saving) "正在保存直播间" else "保存直播间",
                    onClick = vm::addRoom,
                    enabled = draft.canSaveRoom && draft.stage != SubmitStage.Saving,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item { Text("识别不会新建直播间。只有点「保存直播间」才会保存到当前账号。", style = LioraType.caption) }
        }
        item {
            DropdownField(
                label = "主播音色",
                value = draft.anchorVoiceId?.toString().orEmpty(),
                options = voices.map { it.id.toString() to it.name },
                onSelected = { vm.onAnchorVoiceChange(it.toIntOrNull()) },
                enabled = voices.isNotEmpty() && inputsEnabled,
            )
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                DropdownField(
                    label = "弹幕来源",
                    value = draft.danmakuSource,
                    options = listOf("manual" to "人工补录（立即可用）", "authorized_push" to "授权弹幕推送（需先对接）"),
                    onSelected = vm::onDanmakuSourceChange,
                    enabled = inputsEnabled,
                )
                Text(
                    if (draft.danmakuSource == "manual") "当前选择人工弹幕；真实平台弹幕不会被自动读取。"
                    else "授权弹幕须先在自建服务端对接有权使用的数据源，再到「弹幕」页开启接收。",
                    style = LioraType.caption,
                )
            }
        }
        item {
            Column {
                TextButton(
                    onClick = { showMore = !showMore },
                    contentPadding = PaddingValues(horizontal = 0.dp),
                    modifier = Modifier.heightIn(min = 48.dp),
                ) {
                    Text(
                        if (showMore) "收起助播与播报细节" else "展开助播与播报细节",
                        color = MaterialTheme.colorScheme.primary,
                        style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.SemiBold),
                    )
                }
                if (showMore) {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        DropdownField(
                            label = "助播音色",
                            value = draft.assistantVoiceId?.toString().orEmpty(),
                            options = voices.map { it.id.toString() to it.name },
                            onSelected = { vm.onAssistantVoiceChange(it.toIntOrNull()) },
                            enabled = voices.isNotEmpty() && inputsEnabled,
                        )
                        val defaults = ScheduleConfig()
                        Text("播报细节（使用服务端默认值，本页只读）", style = LioraType.caption)
                        Text("助播切换概率：${(defaults.assistant_switch_probability * 100).toInt()}%", style = LioraType.caption)
                        Text("同文案最短间隔：${defaults.min_same_text_interval_seconds} 秒", style = LioraType.caption)
                        Text("播报状态间隔：${defaults.report_time_interval_seconds} 秒", style = LioraType.caption)
                        Text("队列上限：${defaults.max_queue_size} 条", style = LioraType.caption)
                    }
                }
            }
        }
        if (draft.stage is SubmitStage.Unknown) {
            item {
                MessageBanner(
                    state.operationError ?: "创建结果尚未确认，可重新核对任务列表。",
                    error = true,
                    onRetry = vm::refresh,
                )
            }
        }
        if (draft.stage is SubmitStage.NeedsReview) {
            item {
                val stage = draft.stage as SubmitStage.NeedsReview
                val reviewMessage = when {
                    stage.restored -> "上次创建结果尚未确认；本地草稿与待核对标记已保留，不会自动删除。可先修改草稿字段，但需到任务管理刷新核对并点「确认已核对、仍要重试」后才能重新提交。"
                    stage.matchingTaskIds.size == 1 -> "发现与本次提交字段一致的新任务，可能已创建，但无法确认是否本次提交；本地草稿已保留，不会自动删除，核对确认前不能重新提交。"
                    stage.newTaskIds.isNotEmpty() -> "任务列表出现 ${stage.newTaskIds.size} 个新增任务，但无法确认就是本次提交；本地草稿已保留，不会自动删除，核对确认前不能重新提交。"
                    else -> "暂未核对到新增任务，创建结果仍未确认；本地草稿已保留，不会自动删除，请稍后刷新核对，确认没有重复任务后再重试。"
                }
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    MessageBanner(state.operationError ?: reviewMessage, error = true)
                    SoftActionButton(
                        text = "前往任务管理核对",
                        onClick = {
                            vm.leaveEditor()
                            onOpenManage()
                        },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
        if (draft.stage is SubmitStage.PartialCreated) {
            item {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    MessageBanner(state.operationError ?: "任务可能已创建，请到任务管理确认。", error = false)
                    SoftActionButton(
                        text = "前往任务管理",
                        onClick = {
                            vm.leaveEditor()
                            onOpenManage()
                        },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        }
    }
}

@Composable
private fun EditTaskEditor(vm: TaskViewModel, state: TaskUiState, task: LiveTaskOut, onBack: () -> Unit) {
    var name by remember(task.id) { mutableStateOf(task.name) }
    var anchor by remember(task.id) { mutableStateOf(task.anchor_voice_id) }
    var assistant by remember(task.id) { mutableStateOf(task.assistant_voice_id) }
    var danmakuSource by remember(task.id) { mutableStateOf(task.schedule_config.danmaku_source) }
    var showMore by remember(task.id) { mutableStateOf(false) }
    val voices = state.voices.filter {
        it.status == "ready" || it.id == task.anchor_voice_id || it.id == task.assistant_voice_id
    }.distinctBy { it.id }
    fun roleOptions(id: Int?): List<Pair<String, String>> {
        val choices = voices.filter { it.status == "ready" }.map { it.id.toString() to it.name }
        return if (id != null && choices.none { it.first == id.toString() }) {
            listOf(id.toString() to "旧版音色（保留原设置，可另选）") + choices
        } else choices
    }
    val busy = state.actionTaskId == task.id
    val otherBusy = state.actionTaskId != null && !busy
    val roomLabel = HomePolicy.platformRoomNumber(task, state.rooms)
    val handleBack = {
        if (!busy) {
            vm.clearOperationError()
            onBack()
        }
    }
    BackHandler { handleBack() }

    EditorSheet(title = "编辑任务", onClose = handleBack, actions = {
        Column(
            Modifier
                .fillMaxWidth()
                .padding(top = 8.dp, bottom = 10.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            PrimaryGradientButton(
                text = if (busy) "正在保存" else "保存修改",
                onClick = { vm.updateTask(task, name, anchor, assistant, danmakuSource) { onBack() } },
                enabled = name.isNotBlank() && anchor != null && !busy && !otherBusy,
                loading = busy,
                modifier = Modifier.fillMaxWidth(),
            )
            TextButton(
                onClick = handleBack,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
            ) {
                Text(
                    "返回管理",
                    fontSize = 15.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
        }
    }) {
        state.operationError?.let { error -> item { MessageBanner(error, error = true) } }
        item {
            LioraInputField(
                value = name,
                onValueChange = { name = it },
                label = "任务名称",
                placeholder = "例如：示例景区周末直播",
                enabled = !busy && !otherBusy,
            )
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                LioraInputField(
                    value = roomLabel,
                    onValueChange = {},
                    label = "直播间",
                    enabled = false,
                )
                Text(
                    "直播间绑定在新建任务时确定，不可修改；当前状态 ${taskStatusLabel(task.status)}。",
                    style = LioraType.caption,
                )
            }
        }
        item {
            DropdownField(
                label = "主播音色",
                value = anchor?.toString().orEmpty(),
                options = roleOptions(task.anchor_voice_id),
                onSelected = { anchor = it.toIntOrNull() },
                enabled = voices.isNotEmpty() && !busy && !otherBusy,
            )
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                DropdownField(
                    label = "弹幕来源",
                    value = danmakuSource,
                    options = listOf("manual" to "人工补录（立即可用）", "authorized_push" to "授权弹幕推送（需先对接）"),
                    onSelected = { danmakuSource = it },
                    enabled = !busy && !otherBusy,
                )
                Text(
                    "运行中的任务保存后会热更新后续播报；修改授权弹幕来源后，请在弹幕页重新连接。",
                    style = LioraType.caption,
                )
            }
        }
        item {
            Column {
                TextButton(
                    onClick = { showMore = !showMore },
                    enabled = !busy,
                    contentPadding = PaddingValues(horizontal = 0.dp),
                    modifier = Modifier.heightIn(min = 48.dp),
                ) {
                    Text(
                        if (showMore) "收起助播与播报细节" else "展开助播与播报细节",
                        color = MaterialTheme.colorScheme.primary,
                        style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.SemiBold),
                    )
                }
                if (showMore) {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        DropdownField(
                            label = "助播音色",
                            value = assistant?.toString().orEmpty(),
                            options = roleOptions(task.assistant_voice_id),
                            onSelected = { assistant = it.toIntOrNull() },
                            enabled = voices.isNotEmpty() && !busy && !otherBusy,
                        )
                        val cfg = task.schedule_config
                        Text("播报细节（沿用任务配置，本页只读）", style = LioraType.caption)
                        Text("助播切换概率：${(cfg.assistant_switch_probability * 100).toInt()}%", style = LioraType.caption)
                        Text("同文案最短间隔：${cfg.min_same_text_interval_seconds} 秒", style = LioraType.caption)
                        Text("播报状态间隔：${cfg.report_time_interval_seconds} 秒", style = LioraType.caption)
                        Text("欢迎语冷却：${cfg.welcome_cooldown_seconds} 秒", style = LioraType.caption)
                        Text("队列上限：${cfg.max_queue_size} 条", style = LioraType.caption)
                    }
                }
            }
        }
    }
}