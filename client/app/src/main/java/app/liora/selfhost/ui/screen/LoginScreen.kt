package app.liora.selfhost.ui.screen

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.Checkbox
import androidx.compose.ui.semantics.Role
import app.liora.selfhost.network.LoginTarget
import app.liora.selfhost.network.loginMessage
import app.liora.selfhost.data.SavedLogin
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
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
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.imePadding
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.BuildConfig
import app.liora.selfhost.data.TokenStore
import app.liora.selfhost.live.LiveManager
import app.liora.selfhost.network.AiliveApi
import app.liora.selfhost.network.LoginRequest
import app.liora.selfhost.network.ServerProbeTag
import app.liora.selfhost.network.ServerUrls
import app.liora.selfhost.network.toUserMessage
import app.liora.selfhost.ui.theme.LioraType
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

data class LoginUiState(
    val loading: Boolean = true,
    val rememberLogin: Boolean = false,
    val automatic: Boolean = false,
    val error: String? = null,
    val baseUrl: String = "",
    /** 当前已保存并生效的服务器根地址；登录请求实际发往这里。 */
    val savedBaseUrl: String = "",
    val baseUrlError: String? = null,
    val baseUrlSaved: Boolean = false,
    val savingBaseUrl: Boolean = false,
    val feedback: String? = null,
    val feedbackId: Int = 0,
)

@HiltViewModel
class LoginViewModel @Inject constructor(
    private val api: AiliveApi,
    private val store: TokenStore,
    private val live: LiveManager,
) : ViewModel() {
    private val _state = MutableStateFlow(LoginUiState())
    val state: StateFlow<LoginUiState> = _state
    private var inputVersion = 0L

    var phone by mutableStateOf("")
        private set
    var password by mutableStateOf("")
        private set
    private var epoch = -1L

    init {
        viewModelScope.launch {
            val snapshot = store.snapshot()
            epoch = snapshot.identityEpoch
            val result = runCatching { store.remembered(snapshot.root) }
            val saved = result.getOrNull()
            val expired = store.expiredEpoch == epoch
            phone = saved?.phone.orEmpty()
            password = saved?.password.orEmpty()
            _state.value = LoginUiState(
                loading = false, baseUrl = snapshot.root, savedBaseUrl = snapshot.root,
                rememberLogin = saved != null, automatic = saved?.automatic == true,
                error = when {
                    result.isFailure -> "本机保存的登录信息无法解密，请重新输入"
                    expired -> "登录已失效，请重新登录"
                    else -> null
                },
            )
            if (saved?.automatic == true && store.claimAutomaticLogin()) login({}, automaticAttempt = true)
        }
    }

    fun editPhone(value: String) {
        if (phone != value && _state.value.rememberLogin) password = ""
        phone = value
        _state.value = _state.value.copy(error = null)
    }

    fun editPassword(value: String) {
        password = value
        _state.value = _state.value.copy(error = null)
    }

    fun rememberLogin(enabled: Boolean) {
        _state.value = _state.value.copy(rememberLogin = enabled, automatic = enabled && _state.value.automatic)
        if (!enabled) viewModelScope.launch {
            runCatching { store.forgetLogin(epoch) }.onFailure {
                _state.value = _state.value.copy(error = "未能清除已保存的密码，请重试", rememberLogin = true)
            }
        }
    }

    fun automatic(enabled: Boolean) {
        _state.value = _state.value.copy(automatic = enabled, rememberLogin = enabled || _state.value.rememberLogin)
    }

    fun login(onDone: () -> Unit, automaticAttempt: Boolean = false) {
        val current = _state.value
        if (current.loading || current.savingBaseUrl) return
        val root = ServerUrls.rootOrNull(current.baseUrl)
        if (root == null || root != current.savedBaseUrl) {
            _state.value = current.copy(error = "服务器地址已修改，请先保存并检查连接")
            return
        }
        val phoneValue = phone.trim()
        val passwordValue = password
        _state.value = current.copy(loading = true, error = null)
        viewModelScope.launch {
            try {
                val started = store.snapshot()
                check(started.identityEpoch == epoch && started.root == root)
                val result = runCatching {
                    api.login(LoginRequest(phoneValue, passwordValue), LoginTarget(epoch, root))
                }
                val now = store.snapshot()
                check(now.identityEpoch == epoch && now.root == root)
                val response = result.getOrElse {
                    val pause = automaticAttempt && (it as? retrofit2.HttpException)?.code() in listOf(401, 403, 429)
                    if (pause) store.pauseAutomaticLogin(epoch)
                    val prefix = if (automaticAttempt) "自动登录失败，" else ""
                    _state.value = current.copy(loading = false, automatic = current.automatic && !pause, error = prefix + it.loginMessage())
                    return@launch
                }
                val saved = if (current.rememberLogin) SavedLogin(phoneValue, passwordValue, current.automatic) else null
                live.onIdentityChanged(now)
                val identity = store.saveToken(response.access_token, phoneValue, now, saved)
                password = ""
                phone = ""
                if (!automaticAttempt) store.allowAutomaticLogin()
                live.restoreCollectorPendingAfterLogin(identity)
                onDone()
            } catch (e: kotlinx.coroutines.CancellationException) {
                throw e
            } catch (_: Exception) {
                _state.value = current.copy(loading = false, error = "无法保存登录状态，请取消记住密码后重试")
            }
        }
    }

    fun onBaseUrl(value: String) {
        inputVersion += 1
        _state.value = _state.value.copy(baseUrl = value, baseUrlError = null, baseUrlSaved = false, feedback = null)
    }

    /** 保存和连通检查都有即时进度与结果提示，且旧检查结果不得覆盖用户后来输入的新地址。 */
    fun saveBaseUrl() {
        if (_state.value.savingBaseUrl || _state.value.loading) return
        val input = _state.value.baseUrl
        val inputVersionAtStart = inputVersion
        _state.value = _state.value.copy(savingBaseUrl = true, baseUrlError = null, baseUrlSaved = false, feedback = null)
        viewModelScope.launch {
            var persisted = false
            var targetRoot: String? = null
            var stampEpoch = -1L
            runCatching {
                val target = ServerUrls.root(input)
                targetRoot = target
                val before = store.snapshot()
                api.probeClientLatest(ServerProbeTag(target))
                if (inputVersionAtStart != inputVersion) {
                    val now = store.snapshot()
                    _state.value = _state.value.copy(savingBaseUrl = false, savedBaseUrl = now.root)
                    return@launch
                }
                // 按实际生效地址比较：首装默认地址同址只检查连接，不触发身份重置。
                if (target != before.root) live.onIdentityChanged(before)
                if (store.replaceServer(input)) {
                    phone = ""
                    password = ""
                    _state.value = _state.value.copy(rememberLogin = false, automatic = false, error = null)
                }
                persisted = true
                val after = store.snapshot()
                stampEpoch = after.identityEpoch
                if (after.root != target) error("服务器地址变更未生效")
            }.onSuccess {
                val now = store.snapshot()
                if (now.identityEpoch != stampEpoch || now.root != targetRoot) return@onSuccess
                if (inputVersionAtStart != inputVersion) {
                    _state.value = _state.value.copy(savingBaseUrl = false, baseUrlSaved = false, savedBaseUrl = now.root)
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
            }.onFailure { err ->
                if (persisted) {
                    val now = runCatching { store.snapshot() }.getOrNull()
                    if (now == null || now.identityEpoch != stampEpoch || now.root != targetRoot) return@onFailure
                }
                if (inputVersionAtStart != inputVersion) {
                    _state.value = _state.value.copy(
                        savingBaseUrl = false,
                        savedBaseUrl = if (persisted) runCatching { store.snapshot().root }.getOrDefault(_state.value.savedBaseUrl) else _state.value.savedBaseUrl,
                    )
                    return@onFailure
                }
                val resolved = if (persisted) runCatching { store.snapshot().root }.getOrDefault(input) else input
                val message = if (persisted) "地址已保存，但服务器暂时连不上，请检查网络"
                else err.toUserMessage("服务器地址检查失败，请检查地址或网络")
                _state.value = _state.value.copy(
                    baseUrl = resolved,
                    savedBaseUrl = if (persisted) resolved else _state.value.savedBaseUrl,
                    savingBaseUrl = false,
                    baseUrlSaved = persisted,
                    baseUrlError = message,
                    feedback = message,
                    feedbackId = _state.value.feedbackId + 1,
                )
            }
        }
    }
}

@Composable
fun LoginScreen(onLoggedIn: () -> Unit, vm: LoginViewModel = hiltViewModel()) {
    val phone = vm.phone
    val password = vm.password
    var showAddress by remember { mutableStateOf(true) }
    val state by vm.state.collectAsState()
    val inputRoot = runCatching { ServerUrls.root(state.baseUrl) }.getOrNull()
    val baseUrlDirty = state.baseUrl.isNotBlank() && inputRoot != state.savedBaseUrl
    val snackbar = remember { SnackbarHostState() }
    val keyboard = LocalSoftwareKeyboardController.current
    val focus = LocalFocusManager.current
    LaunchedEffect(state.feedbackId) {
        if (state.feedbackId > 0) state.feedback?.let { snackbar.showSnackbar(it) }
    }

    Box(
        Modifier
            .fillMaxSize()
            .background(homeSkyBrush()),
    ) {
        Scaffold(containerColor = Color.Transparent, snackbarHost = { SnackbarHost(snackbar) }) { padding ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .consumeWindowInsets(padding)
                    .imePadding()
                    .padding(horizontal = 24.dp)
                    .padding(top = 28.dp, bottom = 24.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.Center,
            ) {
                BrandWord(markSize = 32.dp)
                LakeMorningArt(Modifier.height(154.dp))
                Text("欢迎回来", style = LioraType.pageTitle)
                Spacer(Modifier.height(6.dp))
                Text("登录后管理任务、弹幕、话术和真播放记录", style = LioraType.body, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Spacer(Modifier.height(30.dp))
                LioraInputField(
                    value = phone,
                    onValueChange = vm::editPhone,
                    enabled = !state.loading && !state.savingBaseUrl,
                    label = "手机号",
                    placeholder = "输入手机号",
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                )
                Spacer(Modifier.height(16.dp))
                LioraInputField(
                    value = password,
                    onValueChange = vm::editPassword,
                    enabled = !state.loading && !state.savingBaseUrl,
                    label = "密码",
                    placeholder = "输入密码",
                    visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    val editable = !state.loading && !state.savingBaseUrl
                    LoginOption(Modifier.weight(1.35f), "记住账号密码", state.rememberLogin, editable, vm::rememberLogin)
                    LoginOption(Modifier.weight(1f), "自动登录", state.automatic, editable, vm::automatic)
                }
                if (state.rememberLogin) {
                    Text("仅在个人设备上使用。密码在本机加密保存，切换服务器后清除。", style = LioraType.caption)
                }
                TextButton(
                    onClick = { showAddress = !showAddress },
                    modifier = Modifier.align(Alignment.End).heightIn(min = 48.dp),
                ) {
                    Text(if (showAddress) "收起服务器地址" else "服务器地址", color = MaterialTheme.colorScheme.primary)
                }
                if (showAddress) {
                    LioraInputField(
                        value = state.baseUrl,
                        onValueChange = vm::onBaseUrl,
                        enabled = !state.loading,
                        label = "服务器根地址",
                        placeholder = BuildConfig.API_BASE_URL,
                    )
                    Spacer(Modifier.height(6.dp))
                    Text(
                        when {
                            state.baseUrlError != null -> state.baseUrlError.orEmpty()
                            baseUrlDirty && state.savedBaseUrl.isNotBlank() -> "尚未保存；当前仍将登录到已保存服务器：${state.savedBaseUrl}"
                            state.baseUrlSaved -> "已保存，服务器连接正常"
                            else -> "支持 http/https；保存后会自动检查连接"
                        },
                        style = LioraType.caption,
                        color = if (state.baseUrlError != null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(10.dp))
                    SoftActionButton(
                        text = when {
                            state.savingBaseUrl -> "正在保存并检查"
                            state.baseUrlSaved && state.baseUrlError == null -> "已保存并连通"
                            else -> "保存并检查连接"
                        },
                        onClick = {
                            keyboard?.hide()
                            focus.clearFocus()
                            vm.saveBaseUrl()
                        },
                        enabled = state.baseUrl.isNotBlank() && !state.savingBaseUrl && !state.loading,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Spacer(Modifier.height(8.dp))
                }
                if (baseUrlDirty) {
                    Text(
                        "服务器地址已修改但尚未保存并连通，请先点击「保存并检查连接」后再登录。",
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    Spacer(Modifier.height(8.dp))
                }
                state.error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium)
                    Spacer(Modifier.height(8.dp))
                }
                Spacer(Modifier.height(14.dp))
                PrimaryGradientButton(
                    text = if (state.loading) "正在登录" else "登录",
                    onClick = { keyboard?.hide(); vm.login(onLoggedIn) },
                    enabled = phone.isNotBlank() && password.isNotBlank() && !state.loading && !state.savingBaseUrl && !baseUrlDirty,
                    loading = state.loading,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

@Composable
private fun LoginOption(modifier: Modifier, label: String, checked: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(
        modifier.heightIn(min = 48.dp).toggleable(checked, enabled, Role.Checkbox, change),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked, onCheckedChange = null, enabled = enabled)
        Spacer(Modifier.width(6.dp))
        Text(label, style = MaterialTheme.typography.bodyMedium)
    }
}
