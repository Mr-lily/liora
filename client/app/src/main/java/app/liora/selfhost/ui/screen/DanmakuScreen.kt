package app.liora.selfhost.ui.screen

import androidx.compose.foundation.layout.Arrangement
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
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import app.liora.selfhost.network.DanmakuEventOut

internal fun danmakuTypeLabel(type: String): String = when (type.lowercase()) {
    "chat" -> "评论"
    "enter" -> "进场"
    "follow" -> "关注"
    "like" -> "点赞"
    "gift" -> "礼物"
    "order" -> "订单"
    else -> type.ifBlank { "互动" }
}

@Composable
fun DanmakuScreen(onBack: () -> Unit, vm: DanmakuViewModel = hiltViewModel()) {
    val state by vm.state.collectAsState()
    val snackbar = remember { SnackbarHostState() }
    LaunchedEffect(state.notice) {
        state.notice?.let {
            snackbar.showSnackbar(it)
            vm.consumeNotice()
        }
    }
    val task = state.tasks.firstOrNull { it.id == state.selectedTaskId }
    val configuredSource = task?.schedule_config?.danmaku_source?.takeIf { it.isNotBlank() }
    val statsSource = state.stats.danmaku_source
    val sourceKind = (statsSource?.kind ?: configuredSource ?: "manual").let { if (it == "authorized_push") it else "manual" }
    val sourceRunning = statsSource?.running == true && sourceKind != "manual"
    val sourceAlive = statsSource?.alive
    val sourceReconnects = statsSource?.reconnects ?: 0
    val sourceLiveEnded = statsSource?.live_ended == true
    val sourceLastFrameAgo = statsSource?.last_frame_ago

    Scaffold(snackbarHost = { SnackbarHost(snackbar) }) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(start = 20.dp, end = 20.dp, top = 8.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item { BackHeader("弹幕", "查看互动、连接采集或人工补录", onBack = onBack, onRefresh = vm::refresh) }
            state.error?.let { item { MessageBanner(it, error = true, onRetry = vm::refresh) } }
            item {
                DropdownField(
                    label = "",
                    value = state.selectedTaskId?.toString().orEmpty(),
                    options = state.tasks.map { it.id.toString() to it.name },
                    onSelected = { it.toIntOrNull()?.let(vm::selectTask) },
                    enabled = state.tasks.isNotEmpty(),
                )
            }
            item {
                LioraCard {
                    androidx.compose.foundation.layout.Column(
                        Modifier.padding(16.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            androidx.compose.foundation.layout.Column(Modifier.weight(1f)) {
                                Text("弹幕来源", style = MaterialTheme.typography.titleMedium)
                                task?.let { Text("自建任务编号：${it.id} · 房间编号：${it.room_id}", style = MaterialTheme.typography.bodySmall) }
                                Text(
                                    when {
                                        sourceKind == "manual" -> "人工录入 · 不会自动读取平台弹幕"
                                        sourceRunning && sourceLastFrameAgo == null -> "接收已开启 · 等待首条授权事件"
                                        sourceRunning && sourceAlive != false -> "接收已开启 · 已收到授权事件"
                                        sourceRunning -> "接收已开启 · 近期未收到授权事件"
                                        sourceKind == "authorized_push" -> "授权推送接收未开启"
                                        else -> "未采集"
                                    },
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                            StatusBadge(
                                if (sourceRunning) "采集中" else "未采集",
                                if (sourceRunning) BadgeTone.SUCCESS else BadgeTone.WARNING,
                            )
                        }
                        if (sourceLiveEnded) Text("直播间已结束，采集不会再收到新弹幕。", color = MaterialTheme.colorScheme.error)
                        sourceLastFrameAgo?.let { Text("最近授权事件：${it.toInt()} 秒前", style = MaterialTheme.typography.bodyMedium) }
                        if (sourceReconnects > 0) Text("已重连 $sourceReconnects 次", style = MaterialTheme.typography.bodyMedium)
                        Text(
                            if (task?.status == "running") "连接只负责采集，不会停止正在进行的语音播报。"
                            else "请先回「首页」开始播报，再连接授权弹幕。",
                            style = MaterialTheme.typography.bodyMedium,
                        )
                        if (sourceRunning) {
                            SoftActionButton(
                                text = if (state.connecting) "正在操作" else "断开授权弹幕",
                                onClick = vm::stopCollector,
                                enabled = !state.connecting,
                                modifier = Modifier.fillMaxWidth(),
                            )
                        } else {
                            PrimaryGradientButton(
                                text = if (sourceKind == "manual") "此任务仅配置人工弹幕" else "连接授权弹幕",
                                onClick = vm::startCollector,
                                enabled = task?.status == "running" && !state.connecting && sourceKind != "manual",
                                loading = state.connecting,
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                    }
                }
            }
            item {
                LioraCard {
                    androidx.compose.foundation.layout.Column(
                        Modifier.padding(16.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Text("人工补录", style = MaterialTheme.typography.titleMedium)
                        Text("用于验收关键词回复；这里发出的内容会明确标记为手机人工上报。", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        LioraInputField(
                            value = state.nickname,
                            onValueChange = vm::onNickname,
                            label = "观众昵称",
                            placeholder = "可选",
                        )
                        DropdownField(
                            label = "互动类型",
                            value = state.msgType,
                            options = listOf("chat" to "评论", "enter" to "进场", "follow" to "关注", "like" to "点赞", "gift" to "礼物"),
                            onSelected = vm::onMsgType,
                        )
                        LioraInputField(
                            value = state.content,
                            onValueChange = vm::onContent,
                            label = "弹幕内容",
                            placeholder = "输入要上报的互动内容",
                            singleLine = false,
                            minLines = 2,
                            maxLines = 4,
                        )
                        PrimaryGradientButton(
                            text = if (state.sending) "正在上报" else "上报这条互动",
                            onClick = vm::sendManual,
                            enabled = state.content.isNotBlank() && state.selectedTaskId != null && !state.sending,
                            loading = state.sending,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                }
            }
            item {
                SectionTitle("最近弹幕") {
                    Text("${state.messages.size} 条 · 每 8 秒刷新", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            if (state.loading) {
                item { LoadingLine(true) }
            } else if (state.messages.isEmpty()) {
                item {
                    LioraCard {
                        EmptyState(
                            title = "这个任务还没有弹幕",
                            description = if (sourceKind == "manual") "可先用上方人工补录验收回复链路；自动接收需先对接有权使用的数据源。" else "确认已开播并连接采集后，新弹幕会显示在这里。",
                        )
                    }
                }
            } else {
                items(state.messages, key = { it.id }) { message -> DanmakuRow(message) }
            }
        }
    }
}

@Composable
private fun DanmakuRow(message: DanmakuEventOut) {
    LioraCard {
        Row(Modifier.padding(16.dp), verticalAlignment = Alignment.Top) {
            StatusBadge(danmakuTypeLabel(message.msg_type), if (message.msg_type == "chat") BadgeTone.INFO else BadgeTone.NEUTRAL)
            Spacer(Modifier.width(12.dp))
            androidx.compose.foundation.layout.Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(message.nickname.ifBlank { "观众" }, style = MaterialTheme.typography.titleSmall, modifier = Modifier.weight(1f))
                    Text(formatServerTime(message.ts, "HH:mm:ss", ""), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                if (message.content.isNotBlank()) {
                    Spacer(Modifier.height(4.dp))
                    Text(message.content, style = MaterialTheme.typography.bodyLarge)
                }
            }
        }
    }
}
