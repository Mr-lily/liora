package app.liora.selfhost.ui.screen

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.material3.HorizontalDivider
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.BuildConfig
import app.liora.selfhost.R
import app.liora.selfhost.audio.AudioOutputManager
import app.liora.selfhost.audio.AudioOutputSettings
import app.liora.selfhost.audio.AudioRoute
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.ClientConfig
import app.liora.selfhost.network.ServerProbeTag
import app.liora.selfhost.network.ServerUrls
import app.liora.selfhost.network.toUserMessage
import app.liora.selfhost.ui.theme.BrandMark
import app.liora.selfhost.ui.theme.LioraIcons
import app.liora.selfhost.ui.theme.LioraType
import app.liora.selfhost.update.UpdateCheckState
import app.liora.selfhost.update.UpdateViewModel
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

data class SettingsUiState(
    val baseUrl: String = "",
    val savedBaseUrl: String = "",
    val config: ClientConfig? = null,
    val error: String? = null,
    val savingBaseUrl: Boolean = false,
    val baseUrlSaved: Boolean = false,
    val feedback: String? = null,
    val feedbackId: Int = 0,
)

@HiltViewModel
class SettingsViewModel @Inject constructor(
    private val api: AiliveApi,
    private val store: TokenStore,
    private val audio: AudioOutputManager,
    private val live: LiveManager,
) : ViewModel() {
    private val _state = MutableStateFlow(SettingsUiState())
    val state: StateFlow<SettingsUiState> = _state
    val audioSettings = audio.store.settings
    val phone = store.phone
    val session = live.session
    private var actionVersion = 0L
    private var inputVersion = 0L

    init {
        viewModelScope.launch {
            val base = store.effectiveBaseUrl()
            _state.value = _state.value.copy(baseUrl = base, savedBaseUrl = base)
            refreshConfig()
        }
    }

    fun refreshConfig() {
        viewModelScope.launch {
            runCatching { api.config() }
                .onSuccess { _state.value = _state.value.copy(config = it, error = null) }
                .onFailure { _state.value = _state.value.copy(error = it.toUserMessage("服务端配置加载失败，请稍后重试")) }
        }
    }

    fun onBaseUrl(value: String) {
        inputVersion += 1
        _state.value = _state.value.copy(baseUrl = value, error = null, baseUrlSaved = false, feedback = null)
    }

    fun saveBaseUrl() {
        if (_state.value.savingBaseUrl) return
        val input = _state.value.baseUrl.ifBlank { BuildConfig.API_BASE_URL }
        val action = actionVersion
        val inputVersionAtStart = inputVersion
        _state.value = _state.value.copy(savingBaseUrl = true, error = null, baseUrlSaved = false, feedback = null)
        viewModelScope.launch {
            var persisted = false
            var targetRoot: String? = null
            var stampEpoch = -1L
            var serverChanged = false
            runCatching {
                val target = ServerUrls.root(input)
                targetRoot = target
                val before = store.snapshot()
                if (action != actionVersion) return@launch
                serverChanged = target != before.root
                // 先匿名探测目标服务器：不可达时保持当前登录与设置页，不能先退出再把错误丢在旧页面。
                api.probeClientLatest(ServerProbeTag(target))
                if (action != actionVersion) return@launch
                if (inputVersionAtStart != inputVersion) {
                    _state.value = _state.value.copy(savingBaseUrl = false)
                    return@launch
                }
                if (serverChanged) live.onIdentityChanged(before)
                store.replaceServer(input)
                persisted = true
                val after = store.snapshot()
                stampEpoch = after.identityEpoch
                if (after.root != target) error("服务器地址变更未生效")
            }.onSuccess {
                val now = store.snapshot()
                if (action != actionVersion || now.root != targetRoot || now.identityEpoch != stampEpoch) return@onSuccess
                if (inputVersionAtStart != inputVersion) {
                    _state.value = _state.value.copy(
                        savingBaseUrl = false,
                        savedBaseUrl = now.root,
                        baseUrlSaved = false,
                    )
                    return@onSuccess
                }
                _state.value = _state.value.copy(
                    baseUrl = now.root,
                    savedBaseUrl = now.root,
                    savingBaseUrl = false,
                    baseUrlSaved = true,
                    feedback = "服务器地址已保存，连接正常",
                    feedbackId = _state.value.feedbackId + 1,
                )
                refreshConfig()
            }.onFailure { err ->
                if (action != actionVersion) return@onFailure
                if (persisted) {
                    val now = runCatching { store.snapshot() }.getOrNull()
                    if (now == null || now.root != targetRoot || now.identityEpoch != stampEpoch) return@onFailure
                }
                if (inputVersionAtStart != inputVersion) {
                    _state.value = _state.value.copy(savingBaseUrl = false)
                    return@onFailure
                }
                val message = when {
                    persisted -> "地址已保存，但服务器暂时连不上，请检查网络"
                    serverChanged -> "新服务器连接检查失败，当前登录状态未改变：${err.toUserMessage("请检查地址或网络")}"
                    else -> err.toUserMessage("服务端地址检查失败，请检查地址或网络")
                }
                val resolved = if (persisted) runCatching { store.snapshot().root }.getOrElse { input } else input
                _state.value = _state.value.copy(
                    baseUrl = resolved,
                    savedBaseUrl = if (persisted) resolved else _state.value.savedBaseUrl,
                    savingBaseUrl = false,
                    baseUrlSaved = persisted,
                    error = message,
                    feedback = message,
                    feedbackId = _state.value.feedbackId + 1,
                )
            }
        }
    }

    fun audioOptions(): Set<AudioRoute> = audio.availableRoutes()
    fun setVolume(value: Float) { viewModelScope.launch { audio.store.setVolume(value) } }
    fun setRoute(route: AudioRoute) { viewModelScope.launch { audio.store.setRoute(route) } }
    fun logout() {
        actionVersion += 1
        viewModelScope.launch {
            val identity = runCatching { store.snapshot() }.getOrNull()
            live.onIdentityChanged(identity)
            store.logout()
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    onManageVoices: () -> Unit,
    onOpenSelfCheck: () -> Unit,
    vm: SettingsViewModel = hiltViewModel(),
    updates: UpdateViewModel = hiltViewModel(),
) {
    val state by vm.state.collectAsState()
    val update by updates.state.collectAsState()
    val audio by vm.audioSettings.collectAsState(initial = AudioOutputSettings())
    val phone by vm.phone.collectAsState(initial = null)
    val session by vm.session.collectAsState()
    var availableRoutes by remember { mutableStateOf(vm.audioOptions()) }
    var volume by remember(audio.volume) { mutableFloatStateOf(audio.volume) }
    var confirmLogout by remember { mutableStateOf(false) }
    var confirmSaveUrl by remember { mutableStateOf(false) }
    var openVolumeSheet by remember { mutableStateOf(false) }
    var openServerSheet by remember { mutableStateOf(false) }
    var openReleaseNotes by remember { mutableStateOf(false) }
    val snackbar = remember { SnackbarHostState() }
    val keyboard = LocalSoftwareKeyboardController.current
    val focus = LocalFocusManager.current
    val sessionActive = session.taskId > 0 && session.status != "stopped" && session.status != "idle" &&
        HomePolicy.isSessionActive(session.phase.name)
    val activeTaskName = session.taskName.ifBlank {
        session.taskId.takeIf { it > 0 }?.let { "任务 #$it" }.orEmpty()
    }
    val routeLabel = availableRoutes.firstOrNull { it.key == audio.route.key }?.label ?: audio.route.label

    LaunchedEffect(state.feedbackId) {
        if (state.feedbackId > 0) state.feedback?.let { snackbar.showSnackbar(it) }
    }
    LaunchedEffect(Unit) {
        while (true) {
            availableRoutes = vm.audioOptions()
            delay(500)
        }
    }

    Scaffold(
        modifier = Modifier.background(homeSkyBrush()),
        containerColor = Color.Transparent,
        snackbarHost = { SnackbarHost(snackbar) },
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState())
                .padding(top = 10.dp, bottom = 22.dp),
        ) {
            Box(Modifier.padding(horizontal = 24.dp)) { ScreenHeader("我的", "") }
            AccountHeader(phone)
            Column(Modifier.padding(horizontal = 20.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                SettingsGroup {
                    SettingsRow(LioraIcons.Mic, "音色管理", "查看内置与克隆音色", onManageVoices)
                    SettingsDivider()
                    SettingsRow(LioraIcons.Wave, "音量与设备", "${(volume * 100).roundToInt()}% · $routeLabel") {
                        openVolumeSheet = true
                    }
                }
                SettingsGroup {
                    SettingsRow(LioraIcons.Shield, "本机自检", "开播权限与后台保活", onOpenSelfCheck)
                    SettingsDivider()
                    val connection = when {
                        state.error != null -> "连接异常"
                        state.config != null -> "已连接"
                        else -> "查看连接状态"
                    }
                    SettingsRow(LioraIcons.Version, "服务器与版本", "$connection · 版本 ${update.currentVersion}") {
                        openServerSheet = true
                    }
                    SettingsDivider()
                    SettingsRow(LioraIcons.Version, "更新说明", "查看每个版本具体改了什么") {
                        openReleaseNotes = true
                        updates.check(auto = true)
                    }
                }
            }
            Spacer(Modifier.weight(1f))
            Spacer(Modifier.height(28.dp))
            TextButton(
                onClick = { confirmLogout = true },
                shape = RoundedCornerShape(18.dp),
                border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.onSurface.copy(alpha = .08f)),
                colors = ButtonDefaults.textButtonColors(
                    containerColor = MaterialTheme.colorScheme.surface,
                    contentColor = MaterialTheme.colorScheme.error,
                ),
                modifier = Modifier.padding(horizontal = 20.dp).fillMaxWidth().heightIn(min = 52.dp),
            ) {
                Text("退出登录", fontSize = 15.sp, fontWeight = FontWeight.Medium)
            }
        }
    }

    if (openVolumeSheet) {
        ModalBottomSheet(
            onDismissRequest = { openVolumeSheet = false },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
            containerColor = MaterialTheme.colorScheme.surface,
            shape = RoundedCornerShape(topStart = 32.dp, topEnd = 32.dp),
            dragHandle = null,
        ) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState())
                    .navigationBarsPadding()
                    .padding(horizontal = 24.dp)
                    .padding(bottom = 28.dp),
            ) {
                SheetHeader("音量与设备", onClose = { openVolumeSheet = false })
                Text(
                    "这里只调 Liora 的播报音量和首选输出，实际路由由系统决定。它不能过滤抖音麦克风收到的环境声。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(16.dp))
                Text("播报音量 ${(volume * 100).roundToInt()}%", style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.SemiBold))
                Slider(
                    value = volume,
                    onValueChange = { volume = it },
                    onValueChangeFinished = { vm.setVolume(volume) },
                    valueRange = 0.2f..1f,
                    steps = 15,
                )
                Spacer(Modifier.height(8.dp))
                Text("首选播放设备", style = LioraType.kicker)
                Spacer(Modifier.height(4.dp))
                availableRoutes.sortedBy { it.ordinal }.forEach { route ->
                    val selected = route.key == audio.route.key
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 3.dp)
                            .clip(RoundedCornerShape(16.dp))
                            .background(if (selected) MaterialTheme.colorScheme.surfaceVariant else Color.Transparent)
                            .clickable { vm.setRoute(route) }
                            .padding(horizontal = 14.dp, vertical = 13.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            route.label,
                            style = MaterialTheme.typography.bodyLarge.copy(
                                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                            ),
                            color = if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurface,
                            modifier = Modifier.weight(1f),
                        )
                        if (selected) {
                            Icon(LioraIcons.Check, contentDescription = "已选首选设备", tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(20.dp))
                        }
                    }
                }
                Spacer(Modifier.height(16.dp))
                Text("同机试播自查", style = MaterialTheme.typography.titleMedium)
                Spacer(Modifier.height(4.dp))
                Text(
                    "用平台允许的测试直播，保持手机位置、音量和输出不变。先暂停 Liora 听底声，再恢复并播一句测试句。等观众端音频跟上再对照；只有一台手机时，下播后听抖音回放（如有）。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(8.dp))
                Text(
                    "在直播伴侣选择本机音频，先关麦克风试播，再开麦对照同一句。只在开麦时有杂音，检查环境声和外放回采。始终有杂音，先核对合成原音，再检查混音与增益。媒体音量和首选设备不能证明观众已听到。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }

    if (openReleaseNotes) {
        ModalBottomSheet(
            onDismissRequest = { openReleaseNotes = false },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
            containerColor = MaterialTheme.colorScheme.surface,
            shape = RoundedCornerShape(topStart = 32.dp, topEnd = 32.dp),
            dragHandle = null,
        ) {
            Column(
                modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
                    .navigationBarsPadding().padding(start = 24.dp, end = 24.dp, bottom = 28.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                SheetHeader("更新说明", onClose = { openReleaseNotes = false })
                Text("本机已安装 " + update.currentVersion, style = LioraType.meta)
                when (update.checkState) {
                    UpdateCheckState.IDLE, UpdateCheckState.CHECKING -> Text("正在读取版本说明…")
                    UpdateCheckState.FAILED -> Text("读不到更新说明。请检查网络后重试。")
                    UpdateCheckState.NOT_PUBLISHED -> Text("这台服务器尚未发布客户端版本。")
                    else -> update.releaseNotes.forEach { entry ->
                        HorizontalDivider()
                        Text(entry.heading, style = MaterialTheme.typography.titleMedium)
                        if (entry.date.isNotBlank()) Text(entry.date, style = LioraType.meta)
                        entry.lines.forEach { line -> Text(line, style = MaterialTheme.typography.bodyMedium) }
                    }
                }
                TextButton(onClick = { updates.check(auto = true) }, enabled = !update.checking && !update.downloading) {
                    Text(if (update.checkState == UpdateCheckState.FAILED) "重试" else "刷新说明")
                }
            }
        }
    }

    if (openServerSheet) {
        ModalBottomSheet(
            onDismissRequest = { openServerSheet = false },
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
            containerColor = MaterialTheme.colorScheme.surface,
            shape = RoundedCornerShape(topStart = 32.dp, topEnd = 32.dp),
            dragHandle = null,
        ) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .imePadding()
                    .navigationBarsPadding()
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = 24.dp)
                    .padding(bottom = 28.dp),
            ) {
                SheetHeader("服务器与版本", onClose = { openServerSheet = false })
                Row(verticalAlignment = Alignment.CenterVertically) {
                    BrandMark(size = 56.dp)
                    Spacer(Modifier.width(14.dp))
                    Column {
                        Text("Liora", style = MaterialTheme.typography.titleMedium.copy(fontSize = 18.sp))
                        Spacer(Modifier.height(2.dp))
                        Text("安卓客户端 · 当前版本 ${update.currentVersion}", style = LioraType.meta)
                    }
                }
                Spacer(Modifier.height(14.dp))
                Text(
                    when {
                        state.error != null -> "连接检查未通过"
                        state.config != null -> "已连接 · 服务端 ${state.config?.version.orEmpty()}"
                        else -> "正在读取服务器配置…"
                    },
                    style = MaterialTheme.typography.bodyMedium,
                    color = if (state.error != null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(14.dp))
                OutlinedTextField(
                    value = state.baseUrl,
                    onValueChange = vm::onBaseUrl,
                    label = { Text("服务端根地址") },
                    isError = state.error != null,
                    supportingText = {
                        Text(state.error ?: if (state.baseUrlSaved) "已保存，服务器连接正常" else "保存后会自动检查连接")
                    },
                    singleLine = true,
                    shape = RoundedCornerShape(16.dp),
                    colors = sheetFieldColors(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(4.dp))
                SoftActionButton(
                    text = if (state.savingBaseUrl) "正在保存并检查" else "保存并检查连接",
                    onClick = {
                        val target = ServerUrls.rootOrNull(state.baseUrl)
                        val saved = ServerUrls.rootOrNull(state.savedBaseUrl) ?: storeRootFallback()
                        if (target != null && target != saved) {
                            confirmSaveUrl = true
                        } else {
                            keyboard?.hide(); focus.clearFocus(); vm.saveBaseUrl()
                        }
                    },
                    enabled = state.baseUrl.isNotBlank() && !state.savingBaseUrl,
                    modifier = Modifier.fillMaxWidth(),
                )
                state.config?.let { config ->
                    Spacer(Modifier.height(8.dp))
                    Text(audioModeHint(config.audio_mode), style = MaterialTheme.typography.bodyMedium)
                    Text("服务端 ${config.version}", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Spacer(Modifier.height(2.dp))
                    Text(
                        stringResource(R.string.danmaku_batch_window, config.danmaku_batch_window_ms),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }

                Spacer(Modifier.height(22.dp))
                Text("应用更新", style = MaterialTheme.typography.titleMedium)
                Spacer(Modifier.height(6.dp))
                Text(
                    when (update.checkState) {
                        UpdateCheckState.IDLE -> "尚未检查更新"
                        UpdateCheckState.CHECKING -> "正在检查更新…"
                        UpdateCheckState.UPDATE_AVAILABLE -> "发现新版本 ${update.remoteVersion}"
                        UpdateCheckState.UP_TO_DATE -> "已是最新版本"
                        UpdateCheckState.NOT_PUBLISHED -> "服务器尚未发布新版本"
                        UpdateCheckState.FAILED -> "检查更新失败，请检查网络后重试"
                    },
                    style = MaterialTheme.typography.bodyLarge.copy(fontWeight = FontWeight.Medium),
                    color = when (update.checkState) {
                        UpdateCheckState.FAILED -> MaterialTheme.colorScheme.error
                        UpdateCheckState.UPDATE_AVAILABLE -> MaterialTheme.colorScheme.primary
                        else -> MaterialTheme.colorScheme.onSurface
                    },
                )
                if (update.hasUpdate && update.notes.isNotBlank()) {
                    Spacer(Modifier.height(4.dp))
                    Text(update.notes, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                if (update.downloading) {
                    Spacer(Modifier.height(8.dp))
                    LinearProgressIndicator(progress = { update.progress / 100f }, modifier = Modifier.fillMaxWidth())
                    Spacer(Modifier.height(4.dp))
                    Text("下载 ${update.progress}%", style = MaterialTheme.typography.bodyMedium)
                }
                update.message?.let {
                    if (it != "已是最新版本" && it != "检查更新失败，请检查网络后重试" && it != "服务器尚未发布新版本") {
                        Spacer(Modifier.height(4.dp))
                        Text(it, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                Spacer(Modifier.height(14.dp))
                PrimaryGradientButton(
                    text = if (update.checkState == UpdateCheckState.FAILED) "重试检查" else "检查更新",
                    onClick = { updates.check() },
                    enabled = !update.checking && !update.downloading,
                    loading = update.checking,
                    modifier = Modifier.fillMaxWidth(),
                )
                if (update.hasUpdate) {
                    Spacer(Modifier.height(10.dp))
                    SoftActionButton(
                        text = if (update.hasDownloaded) "安装新版本" else "下载并安装",
                        onClick = { if (update.hasDownloaded) updates.installDownloaded() else updates.downloadAndInstall() },
                        enabled = !update.downloading && !update.checking,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Spacer(Modifier.height(10.dp))
                Text(
                    "检查更新会查询当前服务器；播报中不会弹出系统安装器。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }

    if (confirmLogout) {
        AlertDialog(
            onDismissRequest = { confirmLogout = false },
            title = { Text("退出登录？") },
            text = {
                Text(
                    if (sessionActive) "当前正在播报（$activeTaskName），退出会结束本地播报与监控，并清除本机登录状态、选中任务与本地草稿。"
                    else "退出会关闭自动登录并清除选中任务与本地草稿。已记住的账号密码可在登录页取消保存。",
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmLogout = false
                        vm.logout()
                    },
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text("退出登录") }
            },
            dismissButton = { TextButton(onClick = { confirmLogout = false }) { Text("取消") } },
        )
    }
    if (confirmSaveUrl) {
        AlertDialog(
            onDismissRequest = { confirmSaveUrl = false },
            title = { Text("更换服务器地址？") },
            text = {
                Text(
                    if (sessionActive) "当前正在播报（$activeTaskName）；更换地址会清除本机登录、选中任务与本地草稿，并结束本地播报与监控。"
                    else "更换地址会退出当前账号，并清除本机登录、选中任务与本地草稿。",
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        confirmSaveUrl = false
                        keyboard?.hide(); focus.clearFocus(); vm.saveBaseUrl()
                    },
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text("更换并退出登录") }
            },
            dismissButton = { TextButton(onClick = { confirmSaveUrl = false }) { Text("取消") } },
        )
    }
}

@Composable
private fun AccountHeader(phone: String?) {
    val dark = isSystemInDarkTheme()
    Box(Modifier.fillMaxWidth().heightIn(min = 144.dp)) {
        Canvas(Modifier.matchParentSize()) {
            val w = size.width
            val h = size.height
            val sun = Offset(w * .81f, h * .44f)
            val radius = minOf(w * .069f, h * .17f)
            drawCircle(
                Brush.radialGradient(listOf(Color(0x66FFC78D), Color.Transparent), sun, radius * 2.3f),
                radius * 2.3f, sun,
            )
            drawCircle(
                Brush.verticalGradient(listOf(Color(0xFFFFF4CF), Color(0xFFFFAE75)), sun.y - radius, sun.y + radius),
                radius, sun, alpha = if (dark) .6f else .88f,
            )
            fun wave(left: Float, right: Float, color: Color) {
                val path = Path().apply {
                    moveTo(0f, h * left)
                    cubicTo(w * .36f, h * (left - .25f), w * .55f, h * (right + .56f), w, h * right)
                }
                drawPath(path, Color.White.copy(alpha = if (dark) .18f else .78f), style = Stroke(1.dp.toPx()))
                path.lineTo(w, h)
                path.lineTo(0f, h)
                path.close()
                drawPath(path, Brush.verticalGradient(listOf(color, color.copy(alpha = 0f)), h * right, h))
            }
            wave(.79f, .21f, Color(0x8898C9DF))
            wave(.65f, .38f, Color(0x9962B9BA))
            wave(.82f, .54f, Color(0x994EB3AD))
        }
        Row(
            Modifier.padding(start = 24.dp, end = 24.dp, top = 22.dp, bottom = 48.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(60.dp).background(Color(0xEBFFFFFF), CircleShape), contentAlignment = Alignment.Center) {
                BrandMark(size = 40.dp)
            }
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f)) {
                Text(HomePolicy.maskPhone(phone), style = LioraType.brand.copy(fontSize = 21.sp, lineHeight = 28.sp))
                Spacer(Modifier.height(3.dp))
                Text(if (phone.isNullOrBlank()) "管理员账号" else "当前账号", style = LioraType.caption)
            }
        }
    }
}

@Composable
private fun SettingsGroup(content: @Composable () -> Unit) {
    val colors = MaterialTheme.colorScheme
    val shape = RoundedCornerShape(22.dp)
    Column(
        Modifier.fillMaxWidth().clip(shape)
            .border(1.dp, colors.primary.copy(alpha = .07f), shape)
            .background(androidx.compose.ui.graphics.lerp(colors.surface, colors.tertiaryContainer, .08f)),
    ) { content() }
}

@Composable
private fun SettingsDivider() {
    HorizontalDivider(
        Modifier.padding(start = 68.dp, end = 16.dp),
        color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = .12f),
    )
}

@Composable
private fun SettingsRow(icon: ImageVector, title: String, detail: String, onClick: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    Row(
        Modifier.fillMaxWidth().heightIn(min = 76.dp).clickable(onClick = onClick)
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(40.dp).background(colors.primary.copy(alpha = .08f), RoundedCornerShape(14.dp)),
            contentAlignment = Alignment.Center) {
            Icon(icon, null, Modifier.size(22.dp), tint = colors.primary)
        }
        Spacer(Modifier.width(12.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = LioraType.body, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.height(2.dp))
            Text(detail, style = LioraType.caption, color = colors.onSurfaceVariant,
                maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        Spacer(Modifier.width(8.dp))
        Icon(LioraIcons.Next, null, Modifier.size(18.dp), tint = colors.onSurfaceVariant)
    }
}

@Composable
private fun sheetFieldColors() = OutlinedTextFieldDefaults.colors(
    focusedContainerColor = MaterialTheme.colorScheme.surfaceVariant,
    unfocusedContainerColor = MaterialTheme.colorScheme.surfaceVariant,
    disabledContainerColor = MaterialTheme.colorScheme.surfaceVariant,
    focusedBorderColor = Color.Transparent,
    unfocusedBorderColor = Color.Transparent,
    disabledBorderColor = Color.Transparent,
    errorBorderColor = MaterialTheme.colorScheme.error,
    cursorColor = MaterialTheme.colorScheme.primary,
    focusedLabelColor = MaterialTheme.colorScheme.primary,
    unfocusedLabelColor = MaterialTheme.colorScheme.onSurfaceVariant,
    focusedSupportingTextColor = MaterialTheme.colorScheme.primary,
    unfocusedSupportingTextColor = MaterialTheme.colorScheme.onSurfaceVariant,
    errorSupportingTextColor = MaterialTheme.colorScheme.error,
)

private fun storeRootFallback(): String = ServerUrls.rootOrNull(BuildConfig.API_BASE_URL) ?: BuildConfig.API_BASE_URL.trim()
