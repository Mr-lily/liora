package app.liora.selfhost.wordimport

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import app.liora.selfhost.network.LiveRoomOut
import app.liora.selfhost.ui.screen.BadgeTone
import app.liora.selfhost.ui.screen.DropdownField
import app.liora.selfhost.ui.screen.LioraCard
import app.liora.selfhost.ui.screen.LoadingLine
import app.liora.selfhost.ui.screen.MessageBanner
import app.liora.selfhost.ui.screen.PrimaryGradientButton
import app.liora.selfhost.ui.screen.BackHeader
import app.liora.selfhost.ui.screen.ScriptDetailPage
import app.liora.selfhost.ui.screen.SoftActionButton
import app.liora.selfhost.ui.screen.StatusBadge
import app.liora.selfhost.ui.theme.LioraType

@Composable
fun WordImportWizardSheet(
    vm: WordImportViewModel,
    rooms: List<LiveRoomOut>,
    refresh: () -> Unit,
) {
    val state by vm.state.collectAsState()
    if (!state.open) return

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) vm.pickFile(uri)
    }

    val close = { if (!state.busy) vm.dismiss() }
    BackHandler(onBack = close)
    val list = rememberLazyListState()
    LaunchedEffect(state.stage) { list.scrollToItem(0) }
    ScriptDetailPage(
        state = list,
        header = { BackHeader(headerTitle(state), onBack = close) },
        actions = { BottomActions(state, vm, picker) },
    ) {
        state.error?.let { item { MessageBanner(it.userMessage(), error = true) } }
        if (state.conflict) item { MessageBanner("内容已更新，请重新核对后再提交", error = true) }
        when (state.stage) {
            WordImportPolicy.WizardStage.PICK -> pickStage(state, rooms, vm)
            WordImportPolicy.WizardStage.PROGRESS -> progressStage(state, vm)
            WordImportPolicy.WizardStage.REVIEW -> reviewStage(state, vm)
            WordImportPolicy.WizardStage.DONE -> doneStage(state, vm)
        }
    }

    LaunchedEffect(state.stage, state.receipt) {
        if (state.stage == WordImportPolicy.WizardStage.DONE && state.receipt != null) refresh()
    }

    state.source?.let { source ->
        AlertDialog(
            onDismissRequest = vm::closeSource,
            title = { Text("原文出处") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    val path = source.section_path.joinToString(" / ")
                    Text(path.ifBlank { "原文片段" }, style = LioraType.caption)
                    Text(source.text.ifBlank { "暂无原文" }, style = LioraType.body)
                }
            },
            confirmButton = { TextButton(onClick = vm::closeSource) { Text("关闭") } },
        )
    }

    PreviewPlayer(state.previewAudioUrl)
}

private fun headerTitle(state: WordUiState): String = when (state.stage) {
    WordImportPolicy.WizardStage.PICK -> "文稿向导（测试）"
    WordImportPolicy.WizardStage.PROGRESS -> "正在处理文档"
    WordImportPolicy.WizardStage.REVIEW -> "逐条核对话术"
    WordImportPolicy.WizardStage.DONE -> "导入回执"
}

// ------------------------------------------------------------ 选文件与房间

private fun androidx.compose.foundation.lazy.LazyListScope.pickStage(
    state: WordUiState,
    rooms: List<LiveRoomOut>,
    vm: WordImportViewModel,
) {
    val roomOptions = rooms.map { it.id.toString() to roomLabel(it) }
    item {
        DropdownField(
            label = "导入到测试直播间",
            value = state.roomId?.toString() ?: "",
            options = roomOptions,
            onSelected = { vm.selectRoom(it.toIntOrNull() ?: return@DropdownField) },
        )
    }
    val templates = state.config?.templates.orEmpty()
    if (templates.isNotEmpty()) {
        item {
            DropdownField(
                label = "话术模板",
                value = state.templateId,
                options = templates.map { it.template_id to templateLabel(it) },
                onSelected = vm::selectTemplate,
            )
        }
    }
    item {
        LioraCard {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("选择文档", style = MaterialTheme.typography.titleMedium)
                Text(state.fileName.ifBlank { "支持 DOCX，先预览核对，确认后才保存" }, style = LioraType.caption)
                Text("不写入通用话术池；仅可导入所选测试直播间。", style = LioraType.caption)
            }
        }
    }
}

private fun roomLabel(room: LiveRoomOut): String {
    val title = room.title.ifBlank { room.anchor_name }.ifBlank { "直播间" }
    return "$title · ${room.room_id}"
}

private fun templateLabel(template: WordTemplate): String {
    val product = template.product_type.ifBlank { template.template_id }
    return if (template.version.isBlank()) product else "$product · ${template.version}"
}

// ------------------------------------------------------------ 进度

private fun androidx.compose.foundation.lazy.LazyListScope.progressStage(
    state: WordUiState,
    vm: WordImportViewModel,
) {
    val job = state.job
    item {
        LoadingLine(state.busy || job == null)
        Text(
            job?.let { WordImportPolicy.stageLabel(it.stage, it.status) } ?: "正在排队…",
            style = LioraType.body,
        )
        Text("可以先离开本页，回来后继续核对；任务在后台保留。", style = LioraType.caption)
    }
    job?.reasons.orEmpty().values.flatten().distinct().forEach { reason ->
        if (reason.isNotBlank()) {
            item { Text(reason, style = LioraType.caption, color = MaterialTheme.colorScheme.error) }
        }
    }
}

// ------------------------------------------------------------ 核对

private fun androidx.compose.foundation.lazy.LazyListScope.reviewStage(
    state: WordUiState,
    vm: WordImportViewModel,
) {
    val job = state.job ?: return
    if (state.expiredNotice) {
        item { MessageBanner("任务已过期，原文不再展示，请以成稿与核对结果为准", error = true) }
    }
    val highRisk = job.facts.filter { WordImportPolicy.isHighRiskFact(it) }
    if (highRisk.isNotEmpty()) {
        item { Text("优先核对：事实冲突或已排除", style = MaterialTheme.typography.titleMedium) }
        items(highRisk, key = { it.fact_id }) { fact ->
            FactRow(fact, vm)
        }
    }
    item {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("成稿条目", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
            Text("已选 ${state.selected.size} / ${WordImportPolicy.selectableIds(job).size}", style = LioraType.caption)
        }
        Text(
            "本次费用 ${WordImportPolicy.formatMoney(job.cost.amount_cny)}" +
                if (job.cost.budget_exhausted) "（预算已耗尽）" else "",
            style = LioraType.caption,
        )
    }
    items(job.items, key = { it.item_id }) { entry ->
        ItemCard(entry, state, vm)
    }
    if (job.review_items.isNotEmpty()) {
        item {
            Text("FAQ 审核稿（只读，不可提交）", style = MaterialTheme.typography.titleMedium)
        }
        items(job.review_items, key = { it.faq_id }) { review ->
            ReviewDraftCard(review)
        }
    }
    if (job.items.size >= WordImportPolicy.PAGE_SIZE) {
        item {
            TextButton(onClick = vm::loadMore) { Text("加载更多") }
        }
    }
}

@Composable
private fun FactRow(fact: WordFact, vm: WordImportViewModel) {
    LioraCard {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    listOfNotNull(
                        fact.product.ifBlank { null },
                        fact.attribute.ifBlank { null },
                    ).joinToString(" · "),
                    Modifier.weight(1f),
                    style = LioraType.body,
                )
                StatusBadge(WordImportPolicy.factStatusLabel(fact.status), BadgeTone.WARNING)
            }
            Text(listOfNotNull(fact.raw_value, fact.normalized_value?.takeIf { it.isNotBlank() })
                .joinToString(" · "), style = LioraType.body)
            if (fact.conditions.isNotEmpty()) {
                Text("条件：${fact.conditions.joinToString("；")}", style = LioraType.caption)
            }
            if (fact.note.isNotBlank()) Text(fact.note, style = LioraType.caption)
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                SoftActionButton(text = "确认事实", onClick = { vm.patchFact(fact, "confirmed") })
                SoftActionButton(text = "排除", onClick = { vm.patchFact(fact, "rejected") })
            }
        }
    }
}

@Composable
private fun ItemCard(item: WordItem, state: WordUiState, vm: WordImportViewModel) {
    val job = state.job ?: return
    val blocked = WordImportPolicy.isBlocked(item)
    val usageReason = WordImportPolicy.usageBlockedReason(item)
    val itemReasons = WordImportPolicy.reasonsFor(item, job)
    val selectable = WordImportPolicy.isSelectable(item, job.committable_ids.toSet())
    val checked = item.item_id in state.selected
    val previewAllowed = WordImportPolicy.realPreviewAllowed(state.config)
    LioraCard {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(
                    checked = checked,
                    enabled = selectable,
                    onCheckedChange = { vm.toggleItem(item) },
                )
                Spacer(Modifier.width(8.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        listOfNotNull(
                            WordImportPolicy.usageLabel(WordImportPolicy.usageOf(item)).takeIf { it != "话术" },
                            item.step.ifBlank { null },
                            roleLabel(item.role),
                        ).joinToString(" · "),
                        style = LioraType.caption,
                    )
                    when {
                        usageReason != null -> StatusBadge(usageReason, BadgeTone.ERROR)
                        blocked -> StatusBadge(
                            if (itemReasons.isEmpty()) "已阻断" else itemReasons.first(),
                            BadgeTone.ERROR,
                        )
                    }
                }
            }
            if (usageReason != null) {
                Text(usageReason, style = LioraType.caption, color = MaterialTheme.colorScheme.error)
            }
            if (blocked && itemReasons.isNotEmpty()) {
                itemReasons.forEach { reason ->
                    if (reason.isNotBlank()) {
                        Text("阻断原因：$reason", style = LioraType.caption, color = MaterialTheme.colorScheme.error)
                    }
                }
            }
            if (item.source_text.isBlank() && state.expiredNotice) {
                Text("原文已过期，不再展示", style = LioraType.caption, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Section("原文", item.source_text)
            Section("事实与出处", item.facts_text)
            Section("成稿", item.draft_text)
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                if (item.source_ids.isNotEmpty()) {
                    SoftActionButton(text = "查来源", onClick = { vm.lookupSource(item.source_ids.first()) })
                }
                SoftActionButton(
                    text = when {
                        state.previewItemId == item.item_id && state.previewBusy -> "试听中…"
                        !previewAllowed -> "试听（模拟音）"
                        else -> "试听"
                    },
                    enabled = item.draft_text.isNotBlank(),
                    onClick = { vm.previewItem(item) },
                )
                SoftActionButton(
                    text = "重做",
                    enabled = !blocked && usageReason == null,
                    onClick = { vm.regenerate(item) },
                )
            }
            if (state.previewItemId == item.item_id && state.previewSimulated) {
                Text("试听暂用缓存/模拟音，未调用真实配音", style = LioraType.caption)
            }
        }
    }
}

/** FAQ 审核稿卡片：只读展示，不提供勾选、提交或重做入口。 */
@Composable
private fun ReviewDraftCard(review: WordReviewItem) {
    LioraCard {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    listOfNotNull(
                        review.product.ifBlank { null },
                        WordImportPolicy.usageLabel("faq"),
                    ).joinToString(" · "),
                    Modifier.weight(1f),
                    style = LioraType.body,
                )
                StatusBadge(
                    WordImportPolicy.reviewStatusLabel(review.status),
                    BadgeTone.WARNING,
                )
            }
            if (review.question_variants.isNotEmpty()) {
                Text("问法：${review.question_variants.joinToString("；")}", style = LioraType.body)
            }
            if (review.answer_text.isNotBlank()) {
                Text("答案：${review.answer_text}", style = LioraType.body)
            }
            if (review.keywords.isNotEmpty()) {
                Text("关键词：${review.keywords.joinToString("、")}", style = LioraType.caption)
            }
            if (review.notes.isNotBlank()) Text(review.notes, style = LioraType.caption)
        }
    }
}

@Composable
private fun Section(label: String, text: String) {
    if (text.isBlank()) return
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(label, style = LioraType.caption, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(text, style = LioraType.body)
    }
}

private fun roleLabel(role: String): String = if (role == "assistant") "助播" else "主播"

// ------------------------------------------------------------ 回执

private fun androidx.compose.foundation.lazy.LazyListScope.doneStage(
    state: WordUiState,
    vm: WordImportViewModel,
) {
    val receipt = state.receipt
    item {
        Text("导入完成", style = MaterialTheme.typography.titleMedium)
        if (receipt != null) {
            Text("新增 ${receipt.created_ids.size} 条", style = LioraType.body)
            if (receipt.skipped.isNotEmpty()) Text("跳过 ${receipt.skipped.size} 条", style = LioraType.caption)
            if (receipt.blocked.isNotEmpty()) Text("阻断 ${receipt.blocked.size} 条", style = LioraType.caption)
        } else {
            Text("任务已结束", style = LioraType.body)
        }
        if (state.committedWithoutReceipt) {
            Text("任务已入库，但回执明细暂未取回，可稍后重新进入查看", style = LioraType.caption)
        }
    }
}

// ------------------------------------------------------------ 底部操作

@Composable
private fun BottomActions(
    state: WordUiState,
    vm: WordImportViewModel,
    picker: androidx.activity.result.ActivityResultLauncher<Array<String>>,
) {
    when (state.stage) {
        WordImportPolicy.WizardStage.PICK -> {
            val hasFile = state.fileName.isNotBlank()
            PrimaryGradientButton(
                text = if (hasFile) "开始解析" else "选择 DOCX 文档",
                onClick = {
                    if (hasFile) vm.startJob() else picker.launch(
                        arrayOf("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                    )
                },
                modifier = Modifier.fillMaxWidth(),
                enabled = state.roomId != null &&
                    state.templateId.isNotBlank() && !state.busy,
                loading = state.busy,
            )
        }
        WordImportPolicy.WizardStage.PROGRESS -> {
            TextButton(onClick = { vm.cancelJob() }, modifier = Modifier.fillMaxWidth()) {
                Text("取消任务")
            }
        }
        WordImportPolicy.WizardStage.REVIEW -> {
            PrimaryGradientButton(
                text = "确认导入 ${state.selected.size} 条",
                onClick = vm::commit,
                modifier = Modifier.fillMaxWidth(),
                enabled = state.selected.isNotEmpty() && !state.busy,
                loading = state.busy,
            )
            TextButton(onClick = { vm.cancelJob() }, modifier = Modifier.fillMaxWidth()) {
                Text("取消任务")
            }
        }
        WordImportPolicy.WizardStage.DONE -> {
            PrimaryGradientButton(
                text = "完成",
                onClick = { vm.dismiss() },
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

/** 试听：仅复用既有 TTS 接口取回音频，本地免播放器画面播放；离开即释放。 */
@Composable
private fun PreviewPlayer(url: String?) {
    if (url.isNullOrBlank()) return
    val context = LocalContext.current
    val player = remember(url) { ExoPlayer.Builder(context).build() }
    DisposableEffect(player) {
        onDispose { player.release() }
    }
    LaunchedEffect(url) {
        player.setMediaItem(MediaItem.fromUri(url))
        player.prepare()
        player.playWhenReady = true
    }
}
