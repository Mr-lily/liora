package app.liora.selfhost.ui.screen

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Divider
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import app.liora.selfhost.network.ScriptOut
import app.liora.selfhost.ui.theme.LioraIcons
import app.liora.selfhost.ui.theme.LioraType
import app.liora.selfhost.wordimport.WordImportViewModel
import app.liora.selfhost.wordimport.WordImportWizardSheet

internal fun roleLabel(role: String): String = if (role == "assistant") "助播" else "主播"
internal fun triggerLabel(trigger: String): String = when (trigger) {
    "keyword" -> "关键词"
    "time" -> "定时"
    else -> "常规轮播"
}

@Composable
fun ScriptScreen(
    vm: ScriptViewModel = hiltViewModel(),
    imports: ScriptImportViewModel = hiltViewModel(),
    word: WordImportViewModel = hiltViewModel(),
    onDetail: (Boolean) -> Unit = {},
) {
    val state by vm.state.collectAsState()
    val wordState by word.state.collectAsState()
    var showCreate by remember { mutableStateOf(false) }
    var showFilters by remember { mutableStateOf(false) }
    var query by remember { mutableStateOf("") }
    var roleFilter by remember { mutableStateOf("all") }
    var roomFilter by remember { mutableStateOf("all") }
    var pendingDelete by remember { mutableStateOf<ScriptOut?>(null) }
    val snackbar = remember { SnackbarHostState() }
    LaunchedEffect(state.message) {
        state.message?.let {
            snackbar.showSnackbar(it)
            vm.consumeMessage()
        }
    }
    val importState by imports.state.collectAsState()
    val spokenState by imports.spoken.state.collectAsState()
    val detail = importState.open || spokenState.ids.isNotEmpty() || wordState.open
    androidx.compose.runtime.DisposableEffect(detail) {
        onDetail(detail)
        onDispose { onDetail(false) }
    }
    if (detail) {
        val refreshImports = {
            query = ""
            roleFilter = "all"
            roomFilter = "all"
            vm.refresh()
        }
        when {
            spokenState.ids.isNotEmpty() -> SpokenScreen(imports.spoken, state.rooms, onRefresh = vm::refresh)
            importState.open -> ScriptImportSheet(imports, state.rooms, refreshImports)
            wordState.open -> WordImportWizardSheet(word, state.rooms, refreshImports)
        }
        return
    }
    val filtered = state.scripts.filter { script ->
        (roleFilter == "all" || script.role == roleFilter) &&
            (roomFilter == "all" || script.room_id?.toString() == roomFilter || (roomFilter == "global" && script.room_id == null)) &&
            (query.isBlank() || script.text.contains(query, ignoreCase = true) || script.keywords.any { it.contains(query, ignoreCase = true) })
    }

    Scaffold(modifier = Modifier.background(homeSkyBrush()), containerColor = Color.Transparent, snackbarHost = { SnackbarHost(snackbar) }) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 10.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item {
                ScreenHeader("话术", "", action = {
                    Box {
                        var expanded by remember { mutableStateOf(false) }
                        TextButton(onClick = { expanded = true }) {
                            Icon(LioraIcons.Plus, null, Modifier.size(18.dp))
                            Text("新增")
                        }
                        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                            DropdownMenuItem(
                                text = { Text("手动输入") },
                                leadingIcon = { Icon(LioraIcons.Book, null, Modifier.size(20.dp)) },
                                onClick = {
                                    expanded = false
                                    showCreate = true
                                },
                            )
                            DropdownMenuItem(
                                text = { Text("文档导入") },
                                leadingIcon = { Icon(LioraIcons.Version, null, Modifier.size(20.dp)) },
                                onClick = {
                                    expanded = false
                                    imports.open(roomFilter.toIntOrNull())
                                },
                            )
                            if (wordState.wizardEnabled) {
                                DropdownMenuItem(
                                    text = { Text("文稿向导（测试）") },
                                    leadingIcon = { Icon(LioraIcons.Version, null, Modifier.size(20.dp)) },
                                    onClick = {
                                        expanded = false
                                        word.open(roomFilter.toIntOrNull())
                                    },
                                )
                            }
                        }
                    }
                })
            }
            state.error?.let { item { MessageBanner(it, error = true, onRetry = vm::refresh) } }
            item {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    BasicTextField(
                        value = query,
                        onValueChange = { query = it },
                        modifier = Modifier.weight(1f).heightIn(min = 48.dp),
                        singleLine = true,
                        textStyle = LioraType.body,
                        cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
                        decorationBox = { field ->
                            Box(contentAlignment = Alignment.CenterStart) {
                                if (query.isEmpty()) Text("搜索话术或关键词", style = LioraType.body, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                field()
                            }
                        },
                    )
                    TextButton(onClick = { showFilters = !showFilters }) {
                        Text(when {
                            showFilters -> "收起"
                            roleFilter != "all" || roomFilter != "all" -> "已筛选"
                            else -> "筛选"
                        })
                    }
                    IconButton(onClick = vm::refresh) {
                        Icon(Icons.Filled.Refresh, "刷新话术", Modifier.size(20.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            if (showFilters) item {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Box(Modifier.weight(1f)) {
                        DropdownField(
                            label = "",
                            value = roleFilter,
                            options = listOf("all" to "全部角色", "anchor" to "主播", "assistant" to "助播"),
                            onSelected = { roleFilter = it },
                        )
                    }
                    Box(Modifier.weight(1f)) {
                        DropdownField(
                            label = "",
                            value = roomFilter,
                            options = listOf("all" to "全部直播间", "global" to "通用话术") + state.rooms.map { it.id.toString() to it.title.ifBlank { it.anchor_name } },
                            onSelected = { roomFilter = it },
                        )
                    }
                }
            }
            if (showFilters || query.isNotBlank()) item { SectionTitle("话术列表") { Text("${filtered.size} / ${state.scripts.size} 条", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant) } }
            if (state.loading) {
                item { LoadingLine(true) }
            } else if (filtered.isEmpty()) {
                item {
                    LioraCard {
                        EmptyState(
                            "没有匹配的话术",
                            "调整筛选条件，或新增一条话术。",
                            actionLabel = if (query.isNotBlank() || roleFilter != "all" || roomFilter != "all") "清除筛选" else null,
                            onAction = if (query.isNotBlank() || roleFilter != "all" || roomFilter != "all") {
                                { query = ""; roleFilter = "all"; roomFilter = "all" }
                            } else null,
                        )
                    }
                }
            } else {
                items(filtered, key = { it.id }) { script ->
                    var expanded by remember { mutableStateOf(false) }
                    Column(
                        Modifier.fillMaxWidth().clickable(onClickLabel = if (expanded) "收起操作" else "展开操作") {
                            expanded = !expanded
                        }.padding(vertical = 16.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Text(
                            script.text,
                            style = LioraType.body.copy(fontSize = 17.sp, lineHeight = 26.sp, fontWeight = FontWeight.Medium),
                            maxLines = if (expanded || query.isNotBlank()) Int.MAX_VALUE else 3,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            val status = if (script.enabled) "已启用" else "已停用"
                            val trigger = if (script.trigger == "always") "" else "  ·  ${triggerLabel(script.trigger)}"
                            Text(
                                "${roleLabel(script.role)}$trigger  ·  $status",
                                modifier = Modifier.weight(1f),
                                style = LioraType.meta,
                                color = if (script.enabled) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Icon(if (expanded) LioraIcons.Minus else LioraIcons.More, null, Modifier.size(20.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        if (expanded) {
                            TextButton(
                                onClick = { imports.spoken.open(listOf(script.id)) },
                                enabled = state.busyScriptId == null,
                            ) { Text("口语化改写与恢复") }
                            if (script.keywords.isNotEmpty()) {
                                Text("关键词：${script.keywords.joinToString("、")}", style = LioraType.caption)
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically) {
                                SoftActionButton(
                                    text = if (script.enabled) "停用" else "启用",
                                    onClick = { vm.toggle(script) },
                                    enabled = state.busyScriptId == null,
                                    modifier = Modifier.weight(1f),
                                )
                                TextButton(
                                    onClick = { pendingDelete = script },
                                    enabled = state.busyScriptId == null,
                                    modifier = Modifier.heightIn(min = 48.dp),
                                ) { Text("删除", color = MaterialTheme.colorScheme.error) }
                            }
                        }
                    }
                }
            }
        }
    }

    if (showCreate) {
        AddScriptSheet(
            state = state,
            onDismiss = { if (!state.saving) showCreate = false },
            onCreate = { room, role, trigger, text, keywords ->
                vm.create(room, role, trigger, text, keywords) { showCreate = false }
            },
        )
    }
    pendingDelete?.let { script ->
        AlertDialog(
            onDismissRequest = { pendingDelete = null },
            title = { Text("删除这条话术？") },
            text = { Text(script.text, maxLines = 4) },
            confirmButton = {
                TextButton(onClick = { vm.delete(script); pendingDelete = null }) { Text("删除", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { pendingDelete = null }) { Text("取消") } },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AddScriptSheet(
    state: ScriptUiState,
    onDismiss: () -> Unit,
    onCreate: (Int?, String, String, String, String) -> Unit,
) {
    var room by remember { mutableStateOf("global") }
    var role by remember { mutableStateOf("anchor") }
    var trigger by remember { mutableStateOf("always") }
    var text by remember { mutableStateOf("") }
    var keywords by remember { mutableStateOf("") }
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        // 键盘和大字号同时出现时，标题、输入框和保存操作共用可滚动区域。
        LazyColumn(
            modifier = Modifier.fillMaxHeight(0.92f).imePadding().navigationBarsPadding(),
            contentPadding = PaddingValues(start = 24.dp, end = 24.dp, top = 8.dp, bottom = 20.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            item { SheetHeader("新增话术", onClose = onDismiss) }
            item {
                DropdownField(
                    label = "适用直播间",
                    value = room,
                    options = listOf("global" to "全部直播间（通用）") + state.rooms.map { it.id.toString() to it.title.ifBlank { it.anchor_name } },
                    onSelected = { room = it },
                )
            }
            item {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Box(Modifier.weight(1f)) {
                        DropdownField("播报角色", role, listOf("anchor" to "主播", "assistant" to "助播"), { role = it })
                    }
                    Box(Modifier.weight(1f)) {
                        DropdownField("触发方式", trigger, listOf("always" to "常规轮播", "time" to "定时", "keyword" to "关键词"), { trigger = it })
                    }
                }
            }
            item {
                LioraInputField(
                    value = text,
                    onValueChange = { text = it },
                    label = "话术内容（必填）",
                    placeholder = "输入播报时要说的话",
                    singleLine = false,
                    minLines = 4,
                    maxLines = 8,
                )
            }
            if (trigger == "keyword") {
                item {
                    LioraInputField(
                        value = keywords,
                        onValueChange = { keywords = it },
                        label = "关键词，用逗号分隔",
                    )
                }
            }
            item {
                state.error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error)
                    Spacer(Modifier.height(8.dp))
                }
                PrimaryGradientButton(
                    text = "保存话术",
                    onClick = { onCreate(if (room == "global") null else room.toIntOrNull(), role, trigger, text, keywords) },
                    enabled = text.isNotBlank() && !state.saving,
                    loading = state.saving,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}
