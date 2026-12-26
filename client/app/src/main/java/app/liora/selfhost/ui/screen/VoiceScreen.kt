package app.liora.selfhost.ui.screen

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SheetValue
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import app.liora.selfhost.network.VoiceOut

@Composable
fun VoiceScreen(
    onBack: () -> Unit,
    onVoicesChanged: (Long) -> Unit,
    vm: VoiceViewModel = hiltViewModel(),
) {
    val state by vm.state.collectAsState()
    var audition by remember { mutableStateOf<VoiceOut?>(null) }
    DisposableEffect(vm) { onDispose { vm.stopPreview() } }
    LifecycleEventEffect(Lifecycle.Event.ON_STOP) { vm.stopPreview() }
    var askReview by remember { mutableStateOf(false) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> vm.picked(uri) }

    Scaffold(
        topBar = {
            BackHeader(title = "音色管理", onBack = onBack, onRefresh = vm::refresh, topInset = true)
        },
    ) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(start = 20.dp, end = 20.dp, top = 8.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item { Text(audioModeHint(state.audioMode), style = MaterialTheme.typography.bodyMedium) }
            state.listError?.let { item { MessageBanner(it, error = true, onRetry = vm::refresh) } }
            state.actionError?.let { item { MessageBanner(it, error = true) } }
            state.notice?.let { item { MessageBanner(it) } }
            if (state.needsReview) {
                item {
                    LioraCard {
                        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("上次创建结果待核对", style = MaterialTheme.typography.titleMedium)
                            Text("请先刷新音色列表核对。未收到回执不代表创建失败。")
                            SoftActionButton(
                                text = "刷新列表核对",
                                onClick = vm::refresh,
                                enabled = !state.loading && !state.working,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            if (state.reviewLoaded) {
                                TextButton(onClick = { askReview = true }, enabled = !state.loading && !state.working) {
                                    Text("已核对，解除限制")
                                }
                            }
                        }
                    }
                }
            } else if (state.canOpenClone) {
                item {
                    SoftActionButton(
                        text = "新建克隆音色",
                        onClick = vm::openClone,
                        modifier = Modifier.fillMaxWidth(),
                        enabled = !state.loading && !state.working,
                    )
                }
            }
            if (state.loading) {
                item { LoadingLine(true) }
            }
            if (state.voices.isEmpty()) {
                if (!state.loading && state.listError == null) {
                    item { LioraCard { EmptyState("暂无音色", "点右上角刷新重试。") } }
                }
            } else {
                val groups = state.voices.groupBy { if (it.is_cloned) "我的克隆" else it.group.ifBlank { "内置音色" } }
                if (state.voices.any { it.model == "qwen-audio-3.1-tts-flash" }) {
                    item { Text("音色名称末尾标有模型名的，按该模型合成；权限和费用以服务商为准。", style = MaterialTheme.typography.bodySmall) }
                }
                for ((group, voices) in groups) {
                    item { Text("$group · ${voices.size}", style = MaterialTheme.typography.titleSmall) }
                    items(voices, key = { it.id }) { voice ->
                        VoiceCard(
                            voice = voice,
                            previewing = state.previewId == voice.id,
                            canPreview = state.audioMode == "configured" && !state.working,
                            onPreview = { if (state.previewId == voice.id) vm.stopPreview() else audition = voice },
                            checking = state.refreshingVoiceId == voice.id,
                            canCheck = !state.loading && !state.working,
                            onCheck = { vm.refreshVoice(voice.id, onVoicesChanged) },
                        )
                    }
                }
            }
        }
    }

    audition?.let { voice ->
        AlertDialog(onDismissRequest = { audition = null }, title = { Text("试听所选音色？") },
            text = { Text("只会在本机播放固定的示例句，不插入播报。外部服务商可能按合成用量计费。") },
            confirmButton = { TextButton(onClick = { audition = null; vm.startPreview(voice.id) }) { Text("开始试听") } },
            dismissButton = { TextButton(onClick = { audition = null }) { Text("取消") } })
    }
    if (askReview && state.needsReview && state.reviewLoaded) {
        AlertDialog(
            onDismissRequest = { askReview = false },
            title = { Text("确认已核对音色列表？") },
            text = { Text("如果已经看到这条音色，请直接使用，不要再创建。同一录音再次提交可能生成重复音色。") },
            confirmButton = {
                TextButton(onClick = { askReview = false; vm.confirmReviewed() }) { Text("确认已核对") }
            },
            dismissButton = { TextButton(onClick = { askReview = false }) { Text("返回") } },
        )
    }

    state.form?.let { form ->
        VoiceCloneSheet(
            form = form,
            state = state,
            vm = vm,
            onPick = { if (vm.beginPicker()) picker.launch(arrayOf("audio/*")) },
            onSubmit = { vm.submitClone(onVoicesChanged) },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun VoiceCloneSheet(
    form: VoiceCloneForm,
    state: VoiceUiState,
    vm: VoiceViewModel,
    onPick: () -> Unit,
    onSubmit: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = vm::dismissClone,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true, confirmValueChange = {
            it != SheetValue.Hidden || !vm.state.value.submitting
        }),
        containerColor = MaterialTheme.colorScheme.surface,
    ) {
        LazyColumn(
            modifier = Modifier.fillMaxWidth().fillMaxHeight(0.88f).imePadding(),
            contentPadding = PaddingValues(start = 24.dp, end = 24.dp, bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            item { Text("新建克隆音色", style = MaterialTheme.typography.titleLarge) }
            form.error?.let { item { MessageBanner(it, error = true) } }
            item {
                LioraInputField(
                    value = form.name,
                    onValueChange = vm::setName,
                    label = "音色名称",
                    placeholder = "填写 1 到 40 个字符",
                    enabled = !state.working,
                )
                if (form.name.isNotBlank() && voiceCloneName(form.name) == null) {
                    Text("音色名称须为 1 到 40 个字符", style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.error)
                }
            }
            item {
                SoftActionButton(
                    text = when {
                        state.readingSampleInfo -> "正在读取文件信息…"
                        form.sample == null -> "选择参考音频"
                        else -> "更换参考音频"
                    },
                    onClick = onPick,
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !state.working,
                )
            }
            form.sample?.let { item { Text(it.displayName, style = MaterialTheme.typography.bodyMedium) } }
            item {
                Text(
                    "支持 WAV、MP3、M4A，大小不超过 8 MB。建议使用 10 到 20 秒的清晰人声。",
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            item {
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp).toggleable(
                        value = form.authorized, enabled = !state.working, role = Role.Checkbox,
                        onValueChange = vm::setAuthorization,
                    ),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Checkbox(checked = form.authorized, onCheckedChange = null, enabled = !state.working)
                    Text("我确认这是我的声音，或我已获本人授权用于克隆。", style = MaterialTheme.typography.bodyMedium)
                }
            }
            item {
                Text("仅在确认创建后，录音才会上传到当前服务器并交给音色服务处理。", style = MaterialTheme.typography.bodyMedium)
            }
            item {
                PrimaryGradientButton(
                    text = if (state.submitting) "正在提交，请勿重复操作" else "创建克隆",
                    onClick = onSubmit,
                    modifier = Modifier.fillMaxWidth(),
                    enabled = state.canSubmit,
                    loading = state.submitting,
                )
            }
            item {
                TextButton(onClick = vm::dismissClone, enabled = !state.submitting) { Text("取消") }
            }
        }
    }
}

@Composable
private fun VoiceCard(voice: VoiceOut, previewing: Boolean, canPreview: Boolean, onPreview: () -> Unit, checking: Boolean, canCheck: Boolean, onCheck: () -> Unit) {
    val (label, tone) = when (voice.status) {
        "ready" -> "可使用" to BadgeTone.SUCCESS
        "unavailable" -> "当前模型不可用" to BadgeTone.WARNING
        "pending" -> "处理中" to BadgeTone.WARNING
        "failed" -> "处理失败" to BadgeTone.ERROR
        else -> "状态未知" to BadgeTone.NEUTRAL
    }
    LioraCard {
        Column(Modifier.padding(16.dp)) {
            Row(
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(voice.name, style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
                StatusBadge(label, tone)
            }
            if (voice.status == "ready") {
                TextButton(onClick = onPreview, enabled = canPreview || previewing,
                           modifier = Modifier.align(Alignment.End).heightIn(min = 48.dp)) {
                    Text(if (previewing) "停止试听" else "试听这一音色")
                }
            }
            if (voice.is_cloned && voice.status != "ready") {
                TextButton(
                    onClick = onCheck,
                    enabled = canCheck,
                    modifier = Modifier.align(Alignment.End).heightIn(min = 48.dp),
                ) {
                    Text(if (checking) "正在查询…" else "刷新状态")
                }
            }
        }
    }
}
