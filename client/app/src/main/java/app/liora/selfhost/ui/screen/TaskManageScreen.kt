package app.liora.selfhost.ui.screen

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.liora.selfhost.network.LiveTaskOut
import app.liora.selfhost.ui.theme.LioraIcons

@Composable
fun TaskManageScreen(
    vm: TaskViewModel,
    onBack: () -> Unit,
    onNewTask: () -> Unit,
    onOpenDraft: (String) -> Unit,
    onEditTask: (Int) -> Unit,
) {
    val state by vm.state.collectAsState()
    val session by vm.session.collectAsState()
    val snackbar = remember { SnackbarHostState() }
    var pendingDelete by remember { mutableStateOf<LiveTaskOut?>(null) }
    var pendingDeleteDraft by remember { mutableStateOf<LocalTaskDraft?>(null) }
    var pendingRetryDraft by remember { mutableStateOf<LocalTaskDraft?>(null) }

    LaunchedEffect(state.message) {
        state.message?.let {
            snackbar.showSnackbar(it)
            vm.consumeMessage()
        }
    }

    val sorted = HomePolicy.sortTasksByRecent(state.tasks, state.recentTaskIds)
    val sessionActive = HomePolicy.isSessionActive(session.phase.name) && session.taskId > 0
    val actionBusy = state.actionTaskId != null
    val draftStage = state.draft.stage
    val draftOperationLocked = draftStage is SubmitStage.Unknown || draftStage is SubmitStage.Saving || draftStage is SubmitStage.Creating
    val newTaskLocked = draftOperationLocked || draftStage is SubmitStage.NeedsReview || state.drafts.any { it.needsReview }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        snackbarHost = { SnackbarHost(snackbar) },
        bottomBar = {
            Box(
                Modifier
                    .fillMaxWidth()
                    .background(MaterialTheme.colorScheme.background)
                    .navigationBarsPadding()
                    .padding(start = 24.dp, end = 24.dp, top = 10.dp, bottom = 16.dp),
            ) {
                PrimaryGradientButton(
                    text = "新建任务",
                    onClick = onNewTask,
                    enabled = !actionBusy && !newTaskLocked,
                    leadingIcon = LioraIcons.Plus,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
    ) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 6.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(0.dp),
        ) {
            item {
                BackHeader(
                    title = "任务管理",
                    subtitle = null,
                    onBack = onBack,
                    onRefresh = vm::refresh,
                    closeOnRight = true,
                )
            }
            item {
                Text(
                    "编辑任务不会切换当前直播间。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(bottom = 8.dp),
                )
            }
            state.operationError?.let { error ->
                item { MessageBanner(error, error = true); Spacer(Modifier.height(10.dp)) }
            }
            val stage = state.draft.stage
            if (stage is SubmitStage.Unknown || stage is SubmitStage.NeedsReview || state.drafts.any { it.needsReview }) {
                item {
                    MessageBanner("上一项创建结果尚未确认，待核对草稿已保留在本机；请刷新核对任务列表，确认没有重复任务后再点「确认已核对、仍要重试」，草稿不会自动删除。")
                    Spacer(Modifier.height(10.dp))
                }
            }
            state.error?.let { error ->
                item { MessageBanner(error, error = true, onRetry = vm::refresh); Spacer(Modifier.height(10.dp)) }
            }
            if (state.loading && state.tasks.isEmpty()) item { LoadingLine(true) }
            if (state.tasks.isEmpty() && state.drafts.isEmpty() && !state.loading) {
                item {
                    Column(
                        Modifier.fillMaxWidth().padding(top = 48.dp, bottom = 24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                    ) {
                        Text("还没有任务", style = MaterialTheme.typography.titleMedium)
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "新建后在这里编辑、复制或删除；保存后不会自动切换首页任务。",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center,
                        )
                    }
                }
            }
            items(sorted, key = { it.id }) { task ->
                val deletable = HomePolicy.canDeleteTask(task, session.taskId, sessionActive)
                val busy = state.actionTaskId == task.id
                val room = state.rooms.firstOrNull { it.id == task.room_id }?.room_id?.trim()?.takeIf { it.isNotBlank() }
                    ?: HomePolicy.roomLabel(task, state.rooms)
                TaskManageRow(
                    task = task,
                    roomMeta = room,
                    isSelected = task.id == state.selectedTaskId,
                    busy = busy,
                    anyBusy = actionBusy,
                    deletable = deletable,
                    onEdit = { onEditTask(task.id) },
                    onDuplicate = { vm.duplicateTask(task) { } },
                    onDelete = { pendingDelete = task },
                )
            }
            if (state.drafts.isNotEmpty()) {
                item {
                    Spacer(Modifier.height(18.dp))
                    SectionTitle("本地草稿") {
                        Text("${state.drafts.size} 份 · 仅保存在本机", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                items(state.drafts, key = { "draft-${it.id}" }) { draft ->
                    LioraCard {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Column {
                                Text(HomePolicy.draftNamePreview(draft), style = MaterialTheme.typography.titleMedium)
                                Spacer(Modifier.height(2.dp))
                                Text(
                                    "直播间：${HomePolicy.draftRoomPreview(draft, state.rooms)} · " +
                                        if (draft.needsReview) "创建结果待核对" else "尚未创建任务",
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = if (draft.needsReview) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                SoftActionButton(
                                    text = "继续编辑",
                                    onClick = { onOpenDraft(draft.id) },
                                    enabled = !actionBusy && !draftOperationLocked,
                                    modifier = Modifier.weight(1f),
                                )
                                TextButton(
                                    onClick = { pendingDeleteDraft = draft },
                                    enabled = !actionBusy && !draftOperationLocked,
                                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                                    modifier = Modifier.heightIn(min = 48.dp),
                                ) { Text("删除草稿") }
                            }
                            if (draft.needsReview) {
                                SoftActionButton(
                                    text = "确认已核对、仍要重试",
                                    onClick = { pendingRetryDraft = draft },
                                    enabled = !actionBusy && !draftOperationLocked,
                                    modifier = Modifier.fillMaxWidth(),
                                )
                            }
                        }
                    }
                    Spacer(Modifier.height(10.dp))
                }
            }
        }
    }

    pendingDelete?.let { task ->
        AlertDialog(
            onDismissRequest = { if (!actionBusy) pendingDelete = null },
            title = { Text("删除「${task.name}」？") },
            text = { Text("删除前会停止该任务，并一并删除关联弹幕、播报日志、异常、场次和未答记录。此操作不可撤销。") },
            confirmButton = {
                TextButton(
                    onClick = {
                        pendingDelete = null
                        vm.deleteTask(task) { }
                    },
                    enabled = !actionBusy,
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text("确认删除") }
            },
            dismissButton = {
                TextButton(onClick = { pendingDelete = null }, enabled = !actionBusy) { Text("取消") }
            },
        )
    }
    pendingDeleteDraft?.let { draft ->
        AlertDialog(
            onDismissRequest = { pendingDeleteDraft = null },
            title = { Text("删除这份本地草稿？") },
            text = {
                Text(
                    if (draft.needsReview) {
                        "「${HomePolicy.draftNamePreview(draft)}」仅从本机移除待核对标记与草稿，不会删除服务器上可能已创建的任务；如已创建请到任务列表手动删除。"
                    } else {
                        "「${HomePolicy.draftNamePreview(draft)}」将只从本机移除，不影响服务器上的任务。"
                    }
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        vm.deleteDraft(draft.id)
                        pendingDeleteDraft = null
                    },
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text("删除草稿") }
            },
            dismissButton = {
                TextButton(onClick = { pendingDeleteDraft = null }) { Text("取消") }
            },
        )
    }
    pendingRetryDraft?.let { draft ->
        AlertDialog(
            onDismissRequest = { pendingRetryDraft = null },
            title = { Text("确认已核对任务列表？") },
            text = {
                Text("请先确认任务列表中没有这次创建的重复任务。确认后这份草稿会允许重新提交；若服务器实际已经创建，再次保存可能产生重复任务。")
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        pendingRetryDraft = null
                        if (vm.confirmReviewAndRetry(draft.id)) onOpenDraft(draft.id)
                    },
                ) { Text("已核对，仍要重试") }
            },
            dismissButton = {
                TextButton(onClick = { pendingRetryDraft = null }) { Text("取消") }
            },
        )
    }
}

@Composable
private fun TaskManageRow(
    task: LiveTaskOut,
    roomMeta: String,
    isSelected: Boolean,
    busy: Boolean,
    anyBusy: Boolean,
    deletable: Boolean,
    onEdit: () -> Unit,
    onDuplicate: () -> Unit,
    onDelete: () -> Unit,
) {
    val meta = if (isSelected) "当前 · $roomMeta" else roomMeta
    var menuOpen by remember(task.id) { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(min = 64.dp)
                .clickable(enabled = !anyBusy, onClick = onEdit)
                .padding(vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(LioraIcons.Wave, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(23.dp))
            Spacer(Modifier.size(12.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    task.name,
                    style = MaterialTheme.typography.titleMedium,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    meta,
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (busy) {
                CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                Spacer(Modifier.size(6.dp))
            } else {
                Spacer(Modifier.size(4.dp))
                Text("编辑", style = MaterialTheme.typography.bodyMedium.copy(fontWeight = FontWeight.SemiBold), color = MaterialTheme.colorScheme.primary)
                Icon(LioraIcons.Next, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(18.dp))
            }
            Box {
                IconButton(
                    onClick = { menuOpen = true },
                    enabled = !anyBusy,
                    modifier = Modifier.size(44.dp),
                ) {
                    Icon(
                        LioraIcons.More,
                        contentDescription = "更多操作",
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(22.dp),
                    )
                }
                DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                    DropdownMenuItem(
                        text = { Text("复制任务") },
                        enabled = !anyBusy,
                        onClick = {
                            menuOpen = false
                            onDuplicate()
                        },
                    )
                    DropdownMenuItem(
                        text = { Text(if (deletable) "删除任务" else "播报中不可删除") },
                        enabled = deletable && !anyBusy,
                        onClick = {
                            menuOpen = false
                            onDelete()
                        },
                    )
                }
            }
        }
    }
}