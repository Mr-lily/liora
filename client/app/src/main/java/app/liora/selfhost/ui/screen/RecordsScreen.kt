package app.liora.selfhost.ui.screen

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.TextButton
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.sp
import app.liora.selfhost.ui.theme.LioraIcons
import app.liora.selfhost.ui.theme.LioraType
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import app.liora.selfhost.network.BroadcastLogOut
import app.liora.selfhost.network.ClientErrorOut
import kotlin.math.roundToInt

@Composable
fun RecordsScreen(vm: RecordsViewModel = hiltViewModel()) {
    val state by vm.state.collectAsState()
    var filters by remember { mutableStateOf(false) }
    var details by remember { mutableStateOf(false) }
    val ranges = listOf("30" to "最近 30 分钟", "60" to "最近 1 小时", "180" to "最近 3 小时", "1440" to "最近 24 小时")
    val period = ranges.firstOrNull { it.first == state.sinceMinutes.toString() }?.second ?: "最近 ${state.sinceMinutes} 分钟"
    val task = state.tasks.find { it.id == state.selectedTaskId }
    LazyColumn(
        modifier = Modifier
            .fillMaxSize().background(homeSkyBrush())
            .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Top + WindowInsetsSides.Horizontal)),
        contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 10.dp, bottom = 24.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            ScreenHeader("播报记录", "", onRefresh = vm::refreshTasks) {
                TextButton(onClick = { filters = !filters }) { Text(if (filters) "收起" else "筛选") }
            }
        }
        state.error?.let { item { MessageBanner(it, error = true, onRetry = vm::refreshRecords) } }
        if (filters) item {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                androidx.compose.foundation.layout.Box(Modifier.weight(1f)) {
                    DropdownField(
                        label = "",
                        value = state.selectedTaskId?.toString().orEmpty(),
                        options = state.tasks.map { it.id.toString() to it.name },
                        onSelected = { it.toIntOrNull()?.let(vm::selectTask) },
                        enabled = state.tasks.isNotEmpty(),
                    )
                }
                androidx.compose.foundation.layout.Box(Modifier.weight(1f)) {
                    DropdownField(
                        label = "",
                        value = state.sinceMinutes.toString(),
                        options = ranges,
                        onSelected = { it.toIntOrNull()?.let(vm::setRange) },
                    )
                }
            }
        }
        item {
            val metrics = state.metrics
            Column(Modifier.fillMaxWidth().padding(top = 30.dp, bottom = 28.dp)) {
                task?.let { Text(it.name, style = LioraType.body, maxLines = 2, overflow = TextOverflow.Ellipsis) }
                Text(if (task == null && !state.loading) "本机播完 / 下发" else "$period  ·  本机播完 / 下发", style = LioraType.kicker)
                Spacer(Modifier.height(14.dp))
                Text(
                    metrics?.let { "${it.local_completed} / ${it.dispatched}" } ?: "— / —",
                    style = LioraType.pageTitle.copy(fontSize = 42.sp, lineHeight = 52.sp),
                )
                Spacer(Modifier.height(16.dp))
                Text("本机播放记录无法确认观众收听情况。", style = LioraType.caption)
                if (metrics != null) {
                    TextButton(onClick = { details = !details }, contentPadding = PaddingValues(0.dp)) {
                        Text(if (details) "收起统计" else "查看详细统计")
                    }
                    if (details) {
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                            MetricTile(metrics.dispatched.toString(), "服务端下发", Modifier.weight(1f))
                            MetricTile(metrics.local_completed.toString(), "真播放回报", Modifier.weight(1f))
                            MetricTile(
                                metrics.local_completion_rate?.let { "${(it * 100).roundToInt()}%" } ?: "—",
                                "本地播放率",
                                Modifier.weight(1f),
                            )
                        }
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                            MetricTile(metrics.latency_ms.mean?.let { formatLatency(it) } ?: "—", "平均延迟", Modifier.weight(1f))
                            MetricTile(metrics.latency_ms.p90?.let { formatLatency(it) } ?: "—", "P90 延迟", Modifier.weight(1f))
                            MetricTile(metrics.latency_ms.samples.toString(), "延迟样本", Modifier.weight(1f))
                        }
                    }
                }
            }
        }
        if (state.errors.isNotEmpty()) {
            item { SectionTitle("客户端异常") { StatusBadge("${state.errors.size} 条", BadgeTone.WARNING) } }
            items(state.errors.take(8), key = { "error-${it.id}" }) { error -> ClientErrorRow(error) }
        }
        item { SectionTitle("逐条播报") { Text("${state.logs.size} 条", style = MaterialTheme.typography.bodyMedium) } }
        if (state.loading) {
            item { LoadingLine(true) }
        } else if (state.logs.isEmpty()) {
            item { Text("暂无播报记录，启动任务后可查看播放回报。", style = LioraType.kicker) }
        } else {
            items(state.logs, key = { it.id }) { log -> BroadcastLogRow(log) }
        }
    }
}

@Composable
private fun ClientErrorRow(error: ClientErrorOut) {
    LioraCard {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(error.message.ifBlank { "客户端异常" }, style = MaterialTheme.typography.titleSmall, modifier = Modifier.weight(1f))
                Text(formatServerTime(error.updated_at.ifBlank { error.created_at }), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            if (error.detail.isNotBlank() && error.detail != error.message) Text(error.detail, style = MaterialTheme.typography.bodyMedium)
        }
    }
}

@Composable
private fun BroadcastLogRow(log: BroadcastLogOut) {
    var expanded by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxWidth().clickable { expanded = !expanded }.padding(vertical = 8.dp)) {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 48.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(LioraIcons.Time, null, Modifier.size(20.dp), tint = MaterialTheme.colorScheme.primary)
            Text(log.text, Modifier.weight(1f), style = LioraType.body, fontWeight = FontWeight.Medium,
                maxLines = if (expanded) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis)
            Text(formatServerTime(log.created_at, "HH:mm"), style = LioraType.caption)
        }
        if (expanded) {
            Text("${roleLabel(log.role)} · ${triggerLabel(log.trigger)} · ${if (log.played) "已本地播完" else "未回报"}",
                style = LioraType.meta, color = MaterialTheme.colorScheme.primary)
            val latency = log.latency_ms?.let { " · 延迟 ${formatLatency(it.toDouble())}" }.orEmpty()
            Text(formatServerTime(log.created_at) + latency, style = LioraType.caption)
        }
    }
}

internal fun formatLatency(ms: Double): String = when {
    ms >= 1000 -> "${(ms / 1000).roundToInt()} 秒"
    else -> "${ms.roundToInt()} 毫秒"
}
