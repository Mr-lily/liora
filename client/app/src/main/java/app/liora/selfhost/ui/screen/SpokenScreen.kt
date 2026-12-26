package app.liora.selfhost.ui.screen

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.activity.compose.BackHandler
import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.network.SpokenRow
import app.liora.selfhost.ui.theme.LioraType

@Composable
internal fun SpokenScreen(vm: SpokenController, rooms: List<LiveRoomOut>, onRefresh: () -> Unit) {
    val state by vm.state.collectAsState()
    if (state.ids.isEmpty()) return
    val preview = state.preview
    val count = preview?.items?.count { it.reason.isBlank() } ?: 0
    var confirm by remember(state.offset) { mutableStateOf("") }
    val list = rememberLazyListState()
    LaunchedEffect(state.generated, state.offset, state.error, state.receipt) { list.scrollToItem(0) }
    fun leave(action: String) {
        if (state.busy) return
        if (state.decisions.isNotEmpty() || state.edits.isNotEmpty()) confirm = action
        else if (action == "next") vm.next() else vm.close()
    }

    BackHandler(onBack = { leave("close") })
    ScriptDetailPage(
        state = list,
        header = {
            BackHeader(if (state.generated) "核对口语稿" else "口语化改写",
                onBack = { leave("close") })
        },
        actions = {
            val full = Modifier.fillMaxWidth()
            when {
                state.busy -> LoadingLine(true)
                state.receipt != null -> PrimaryGradientButton("完成", vm::close, full)
                state.decisions.isNotEmpty() -> PrimaryGradientButton(
                    if (state.changes == 0) "确认保留原句" else "核对并应用 ${state.changes} 条",
                    { confirm = "apply" }, full)
                preview == null -> PrimaryGradientButton("重新加载", { vm.load() }, full)
                !state.generated && count > 0 && preview.model.isNotBlank() ->
                    PrimaryGradientButton("生成口语稿 · $count 条", { vm.load(true) }, full)
                state.generated && count > 0 -> Text("请选择要使用的口语稿，或保留原句。", style = LioraType.caption)
                else -> SoftActionButton("返回话术", vm::close, full)
            }
        },
    ) {
        state.error?.let { error ->
            item { MessageBanner(error, error = true) }
        }
        if (state.receipt != null) {
            item {
                Text(state.receipt.orEmpty(), style = LioraType.pageTitle)
                Text("在话术列表展开该条，进入口语化改写可恢复上次原句。", style = LioraType.caption)
            }
        } else if (preview != null) {
            item {
                val roomId = preview.items.firstOrNull()?.room_id
                val target = if (roomId == null) "通用话术 · 全部直播间" else
                    rooms.find { it.id == roomId }?.let { it.title.ifBlank { it.room_id } }
                        ?: "直播间编号 $roomId"
                Text(target, style = LioraType.body)
                Text("第 ${state.offset + 1}–${state.offset + state.page.size} 条，共 ${state.ids.size} 条",
                    style = LioraType.caption)
                Spacer(Modifier.height(10.dp))
                if (state.generated) {
                    Text("逐条核对事实和语气。未选中的话术保持原样。", style = LioraType.caption)
                } else if (preview.model.isBlank()) {
                    MessageBanner("尚未配置兼容的语言模型。原句保留，可恢复已有版本。")
                } else {
                    Text("按用途改写 $count 条，跳过 ${preview.items.size - count} 条",
                        style = MaterialTheme.typography.titleMedium)
                    Text("仅在点生成后，将可改写的正文与表达偏好发送给 ${preview.model}，可能产生费用。", style = LioraType.caption)
                }
            }
            items(preview.items, key = { it.id }) { row ->
                SpokenEntry(row, state, vm)
                HorizontalDivider(Modifier.padding(top = 14.dp))
            }
        }
        if (state.next && !state.busy) item {
            TextButton(onClick = { leave("next") }, modifier = Modifier.fillMaxWidth()) {
                Text("查看下一组")
            }
        }
    }
    if (confirm.isNotEmpty()) {
        val applying = confirm == "apply"
        AlertDialog(
            onDismissRequest = { confirm = "" },
            title = { Text(if (applying) "确认本次选择？" else "放弃未应用的修改？") },
            text = {
                Text(if (!applying) "未应用的建议和手动修改将丢失，库内话术不变。"
                    else "更新 ${state.changes} 条，记录 ${state.decisions.size - state.changes} 条保留选择。其余话术不变。更新会重新合成语音，可能产生费用。播报中或暂停时无法应用。")
            },
            confirmButton = {
                TextButton(onClick = {
                    when (confirm) {
                        "apply" -> vm.apply(onRefresh)
                        "next" -> vm.next()
                        else -> vm.close()
                    }
                    confirm = ""
                }) { Text(if (applying) "确认应用" else "放弃修改") }
            },
            dismissButton = { TextButton(onClick = { confirm = "" }) { Text("继续核对") } },
        )
    }
}

@Composable
private fun SpokenEntry(row: SpokenRow, state: SpokenState, vm: SpokenController) {
    val choice = state.decisions[row.id]?.action
    val draft = state.draft(row)
    var editing by remember { mutableStateOf(false) }
    val active = !state.busy
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text("${row.scene} · ${roleLabel(row.role)} · 当前话术", style = LioraType.caption)
        Text(row.text, style = LioraType.body)
        if (row.reason.isNotEmpty()) Text(row.reason, style = LioraType.caption)
        if (row.restore_text.isNotEmpty() && !state.generated) {
            Text("上次原句", style = LioraType.caption)
            Text(row.restore_text, style = LioraType.body)
            SoftActionButton(if (choice == "restore") "已选恢复 · 取消" else "恢复原句",
                { vm.choose(row, "restore") }, Modifier.fillMaxWidth(), enabled = active)
        }
        if (row.alternatives.isNotEmpty()) {
            Surface(shape = RoundedCornerShape(18.dp), color = MaterialTheme.colorScheme.secondaryContainer) {
                Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("口语稿", style = MaterialTheme.typography.titleMedium)
                    if (editing) {
                        OutlinedTextField(value = draft, onValueChange = { vm.edit(row, it) },
                            modifier = Modifier.fillMaxWidth(), enabled = active, maxLines = 6,
                            label = { Text("修改建议 · 最多 300 字") })
                    } else Text(draft, style = LioraType.body)
                    Row(Modifier.fillMaxWidth()) {
                        TextButton({ editing = !editing }, enabled = active, modifier = Modifier.weight(1f)) {
                            Text(if (editing) "完成编辑" else "手动修改")
                        }
                        if (!editing && row.alternatives.size > 1) {
                            TextButton({
                                vm.edit(row, row.alternatives.first { it != draft })
                            }, enabled = active, modifier = Modifier.weight(1f)) { Text("换个说法") }
                        }
                    }
                }
            }
            val selected = choice == "edit" || choice == "accept"
            SoftActionButton(if (selected) "已选口语稿 · 取消" else "用口语稿",
                { vm.choose(row, "accept") }, Modifier.fillMaxWidth(),
                enabled = active && draft.isNotBlank() && draft.trim() != row.text)
            TextButton({ vm.choose(row, "keep") }, enabled = active, modifier = Modifier.fillMaxWidth()) {
                Text(if (choice == "keep") "已选保留 · 取消" else "保留原句")
            }
        }
    }
}
