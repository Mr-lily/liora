package app.liora.selfhost.ui.screen

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.res.stringResource
import app.liora.selfhost.R
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.activity.compose.BackHandler
import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.ui.theme.LioraType

@Composable
fun ScriptImportSheet(vm: ScriptImportViewModel, rooms: List<LiveRoomOut>, refresh: () -> Unit) {
    val state by vm.state.collectAsState()
    var useAi by rememberSaveable { mutableStateOf(true) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) vm.preview(uri, useAi)
    }
    if (!state.open) return
    val preview = state.preview
    var showExcluded by remember(preview) { mutableStateOf(false) }
    val destinations = listOf("global" to "通用话术（全部直播间）") + rooms.map {
        it.id.toString() to (it.title.ifBlank { it.anchor_name }.ifBlank { "直播间" } + " · " + it.room_id)
    }
    val key = state.room?.toString() ?: "global"
    val target = destinations.firstOrNull { it.first == key }?.second
    var confirm by remember(preview) { mutableStateOf(false) }
    BackHandler(onBack = vm::dismiss)
    val list = rememberLazyListState()
    LaunchedEffect(preview, state.receipt) { list.scrollToItem(0) }
    ScriptDetailPage(
        state = list,
        header = {
            BackHeader(when {
                state.receipt != null -> "导入结果"
                preview != null -> "核对话术"
                else -> "文档导入"
            }, onBack = vm::dismiss, action = {
                if (preview != null && !state.busy) TextButton(onClick = { vm.open(state.room) }) { Text("重选") }
            })
        },
        actions = {
            if (!state.busy) {
                when {
                    state.receipt != null -> {
                        if (state.createdIds.isNotEmpty()) {
                            PrimaryGradientButton("口语化改写", onClick = {
                                val importedIds = state.createdIds
                                vm.spoken.open(importedIds)
                                vm.dismiss()
                            }, modifier = Modifier.fillMaxWidth())
                            TextButton(onClick = vm::dismiss, modifier = Modifier.fillMaxWidth()) { Text("完成") }
                        } else PrimaryGradientButton("完成", onClick = vm::dismiss, modifier = Modifier.fillMaxWidth())
                    }
                    preview == null -> {
                        PrimaryGradientButton("选择文档并用 AI 筛选", onClick = {
                            useAi = true
                            picker.launch(arrayOf("*/*"))
                        }, modifier = Modifier.fillMaxWidth(), enabled = target != null)
                        TextButton(onClick = {
                            useAi = false
                            picker.launch(arrayOf("*/*"))
                        }, modifier = Modifier.fillMaxWidth(), enabled = target != null) { Text("选择文档，仅规则解析") }
                    }
                    else -> {
                        Text("导入后立即启用，运行中的任务也会更新。", style = LioraType.caption)
                        Spacer(Modifier.height(8.dp))
                        PrimaryGradientButton("确认导入 ${state.selected.size} 条", onClick = { confirm = true },
                            modifier = Modifier.fillMaxWidth(), enabled = target != null && state.selected.isNotEmpty())
                    }
                }
            }
        },
    ) {
        state.error?.let { item { MessageBanner(it, error = true) } }
        when {
            state.receipt != null -> item {
                Text("导入完成", style = LioraType.pageTitle)
                Text(state.receipt.orEmpty(), style = LioraType.body)
                if (state.createdIds.isNotEmpty()) {
                    Spacer(Modifier.height(22.dp))
                    Text("把话术改得更口语化", style = MaterialTheme.typography.titleMedium)
                    Text("仅处理本次新增的常规轮播，按场景生成建议。核对并确认后才替换原句。", style = LioraType.caption)
                }
            }
            state.busy -> item {
                LoadingLine(true)
                Text(when {
                    preview != null -> "正在保存已勾选的话术…"
                    state.ai -> "正在解析文档并请求 AI 筛选…"
                    else -> "正在解析文档…"
                })
            }
            preview == null -> item {
                DropdownField(label = "导入到", value = key, options = destinations,
                    onSelected = { vm.open(it.toIntOrNull()) })
                Spacer(Modifier.height(22.dp))
                Text("支持的文档", style = MaterialTheme.typography.titleMedium)
                Text(stringResource(R.string.import_formats), style = LioraType.caption)
                Spacer(Modifier.height(18.dp))
                LioraCard {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("先预览，再导入", style = MaterialTheme.typography.titleMedium)
                        Text(stringResource(R.string.import_privacy), style = LioraType.caption)
                        Text("仅规则解析不会调用模型。两种方式都需确认后才保存。", style = LioraType.caption)
                    }
                }
            }
            else -> {
                item {
                    Text(state.file, style = MaterialTheme.typography.titleMedium)
                    Text("导入到 · ${target ?: "直播间已失效"}", style = LioraType.caption)
                    val status = when {
                        preview.ai_status == "complete" -> "AI 筛选完成，请复核"
                        !state.ai -> "仅规则解析，请逐条勾选"
                        preview.items.isEmpty() -> "没有可导入的话术"
                        else -> "AI 未完成，仅规则解析，请逐条勾选"
                    }
                    if (preview.ai_status != "complete") Text(status, color = MaterialTheme.colorScheme.primary)
                    if (showExcluded) {
                        Text("候选 ${preview.items.size} 条 · 文件内重复 ${preview.duplicates_in_file} 条 · 已存在 ${preview.already_exists} 条", style = LioraType.caption)
                        preview.warnings.forEach { Text(it, style = LioraType.caption) }
                        if (preview.excluded.isNotEmpty()) Text("排除示例（${preview.excluded.size}）", style = LioraType.caption)
                    }
                }
                item {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("已选 ${state.selected.size} / ${state.eligible.size}", Modifier.weight(1f))
                        if (state.selected.isNotEmpty()) {
                            TextButton(onClick = { vm.select(emptySet()) }) { Text("清空") }
                        } else if (state.eligible.isNotEmpty() && (!state.ai || preview.ai_status == "complete")) {
                            TextButton(onClick = { vm.select(state.eligible) }) { Text("全选") }
                        }
                        TextButton(onClick = { showExcluded = !showExcluded }) {
                            Text(if (showExcluded) "收起详情" else "筛选详情")
                        }
                    }
                    if (state.eligible.isEmpty()) Text("没有新的有效话术，请检查文档内容与编码。")
                    HorizontalDivider()
                }
                if (showExcluded) items(preview.excluded) { excluded ->
                    Text(excluded.reason + " · " + excluded.text, style = LioraType.caption)
                }
                itemsIndexed(preview.items) { i, candidate ->
                    val enabled = i in state.eligible
                    val selected = i in state.selected
                    Row(Modifier.fillMaxWidth().clickable(enabled = enabled) {
                        vm.select(if (selected) state.selected - i else state.selected + i)
                    }.padding(vertical = 6.dp)) {
                        Checkbox(checked = selected, enabled = enabled, onCheckedChange = null)
                        Spacer(Modifier.width(12.dp))
                        Column(Modifier.weight(1f)) {
                            Text(candidate.text, style = LioraType.body)
                            Text(listOfNotNull(roleLabel(candidate.role), triggerLabel(candidate.trigger),
                                candidate.keywords.takeIf { it.isNotEmpty() }?.joinToString(" / "),
                                if (candidate.priority != 0) "优先级 ${candidate.priority}" else null,
                                if (!enabled) "重复或无效，已跳过" else null
                            ).joinToString(" · "), style = LioraType.caption)
                        }
                    }
                }
            }
        }
    }
    if (confirm) AlertDialog(
        onDismissRequest = { confirm = false },
        title = { Text("立即启用 ${state.selected.size} 条话术？") },
        text = { Text("将导入到 ${target ?: "已失效的直播间"}，并更新运行中的任务。后续口语化改写须另行确认。") },
        confirmButton = {
            TextButton(onClick = { confirm = false; vm.commit(refresh) }, enabled = target != null) { Text("导入并启用") }
        },
        dismissButton = { TextButton(onClick = { confirm = false }) { Text("返回核对") } },
    )
}
