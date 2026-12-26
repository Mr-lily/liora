package app.liora.selfhost.update

import android.content.Intent
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.liora.selfhost.BuildConfig
import app.liora.selfhost.network.ClientUpdate
import app.liora.selfhost.network.toUserMessage
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import java.io.File
import javax.inject.Inject

data class UpdateUiState(
    val currentVersion: String = "",
    val remoteVersion: String = "",
    val hasUpdate: Boolean = false,
    val notes: String = "",
    val releaseNotes: List<ReleaseNotesEntry> = emptyList(),
    val checking: Boolean = false,
    val checkState: UpdateCheckState = UpdateCheckState.IDLE,
    val downloading: Boolean = false,
    val progress: Int = 0,
    val message: String? = null,
    /** 已经下载并校验过安装包：拿到「安装未知应用」授权后回来点「安装」即可。 */
    val hasDownloaded: Boolean = false,
    /** 需要界面代为启动的 Intent（系统安装器或「安装未知应用」设置页）。 */
    val launchIntent: Intent? = null,
    /** true=系统安装器 Intent；false=权限设置 Intent。直播中只拦截前者。 */
    val launchIsInstall: Boolean = false,
    /** 已下载但直播中暂缓安装，播报结束后可在「我的」再点安装。 */
    val pendingInstall: Boolean = false,
    val batteryOptimized: Boolean = false,
    val canInstall: Boolean = true,
)

/**
 * 应用内更新的界面状态。
 *
 * 自动检查放在 init：用户抱怨的正是「每次都要手动找文件、下载、装」，
 * 那就得打开 App 就告诉他有没有新版本。
 */
@HiltViewModel
class UpdateViewModel @Inject constructor(
    private val updates: UpdateManager,
) : ViewModel() {

    private val _state = MutableStateFlow(
        UpdateUiState(
            currentVersion = BuildConfig.VERSION_NAME,
            batteryOptimized = updates.isIgnoringBatteryOptimizations(),
            canInstall = updates.canInstall(),
        )
    )
    val state: StateFlow<UpdateUiState> = _state

    private var remote: ClientUpdate? = null
    private var downloaded: File? = null

    init {
        check(auto = true)
    }

    /** 检查更新；结果落到 checkState（失败/未发布/有更新/已是最新）并重置已失效的下载缓存。 */
    fun check(auto: Boolean = false) {
        if (_state.value.checking || _state.value.downloading) return
        _state.value = _state.value.copy(checking = true, checkState = UpdateCheckState.CHECKING, message = null)
        viewModelScope.launch {
            val found = updates.check()
            val outcome = UpdatePolicy.evaluate(found, BuildConfig.VERSION_CODE)
            val newer = outcome == UpdateCheckOutcome.UPDATE_AVAILABLE
            val newRemote = if (newer) found else null
            val remoteChanged = !UpdatePolicy.sameRelease(remote, newRemote)
            if (remoteChanged || !newer) {
                downloaded = null
            }
            remote = newRemote
            val keepDownload = newer && !remoteChanged && _state.value.hasDownloaded
            val message = when (outcome) {
                UpdateCheckOutcome.FAILED -> if (auto) null else "检查更新失败，请检查网络后重试"
                UpdateCheckOutcome.NOT_PUBLISHED -> if (auto) null else "服务器尚未发布新版本"
                UpdateCheckOutcome.UPDATE_AVAILABLE -> if (keepDownload) _state.value.message else null
                UpdateCheckOutcome.UP_TO_DATE -> if (auto) null else "已是最新版本"
            }
            _state.value = _state.value.copy(
                checking = false,
                checkState = UpdatePolicy.checkStateOf(outcome),
                hasUpdate = newer,
                remoteVersion = if (newer) found?.version_name.orEmpty() else "",
                notes = if (newer) found?.notes.orEmpty() else "",
                releaseNotes = ReleaseNotes.entries(found, BuildConfig.VERSION_CODE),
                hasDownloaded = keepDownload,
                pendingInstall = if (keepDownload) _state.value.pendingInstall else false,
                launchIntent = if (keepDownload) _state.value.launchIntent else null,
                launchIsInstall = if (keepDownload) _state.value.launchIsInstall else false,
                batteryOptimized = updates.isIgnoringBatteryOptimizations(),
                canInstall = updates.canInstall(),
                message = message,
            )
        }
    }

    fun refreshEnvironment() {
        _state.value = _state.value.copy(
            batteryOptimized = updates.isIgnoringBatteryOptimizations(),
            canInstall = updates.canInstall(),
        )
    }

    /** 下载 → 校验 → 拉起系统安装器；没开「安装未知应用」时先把用户送去设置页。 */
    fun downloadAndInstall() {
        val target = remote ?: run {
            _state.value = _state.value.copy(message = "当前没有可用更新")
            return
        }
        if (_state.value.downloading) return
        _state.value = _state.value.copy(
            downloading = true,
            progress = 0,
            pendingInstall = false,
            message = "正在下载安装包",
        )
        viewModelScope.launch {
            runCatching {
                updates.download(target) { progress ->
                    _state.value = _state.value.copy(progress = progress)
                }
            }.onSuccess { file ->
                downloaded = file
                val canInstall = updates.canInstall()
                val intent = runCatching {
                    if (canInstall) updates.installIntent(file) else updates.installPermissionIntent()
                }
                intent.onSuccess { launch ->
                    _state.value = _state.value.copy(
                        downloading = false,
                        progress = 100,
                        hasDownloaded = true,
                        canInstall = canInstall,
                        message = if (canInstall) {
                            "安装包已就绪，请在系统弹窗里点安装"
                        } else {
                            "请先允许安装未知应用，然后回到本页点安装"
                        },
                        launchIntent = launch,
                        launchIsInstall = canInstall,
                    )
                }.onFailure {
                    _state.value = _state.value.copy(
                        downloading = false,
                        progress = 100,
                        hasDownloaded = true,
                        canInstall = canInstall,
                        message = "安装包已下载，但无法打开安装器，请点「安装新版本」重试",
                        launchIntent = null,
                        launchIsInstall = false,
                    )
                }
            }.onFailure { error ->
                downloaded = null
                _state.value = _state.value.copy(
                    downloading = false,
                    hasDownloaded = false,
                    message = (error as? UpdateFailure)?.reason
                        ?: error.toUserMessage("更新失败，请稍后重试"),
                )
            }
        }
    }

    /** 已经下载过、只是当时没权限或正在直播：拿到授权/结束后回来点这个。 */
    fun installDownloaded() {
        val file = downloaded ?: run {
            _state.value = _state.value.copy(message = "还没有下载安装包，请先点更新")
            return
        }
        val canInstall = updates.canInstall()
        val intent = runCatching {
            if (canInstall) updates.installIntent(file) else updates.installPermissionIntent()
        }
        intent.onSuccess { launch ->
            _state.value = _state.value.copy(
                canInstall = canInstall,
                pendingInstall = false,
                message = if (canInstall) "请在系统弹窗里点安装" else "请先允许安装未知应用",
                launchIntent = launch,
                launchIsInstall = canInstall,
            )
        }.onFailure {
            _state.value = _state.value.copy(
                canInstall = canInstall,
                launchIntent = null,
                launchIsInstall = false,
                message = "无法打开安装器，请点「安装新版本」重试",
            )
        }
    }

    /** 系统安装器/权限设置启动失败时保留已下载状态并给出明确重试提示。 */
    fun reportLaunchFailure(isInstall: Boolean) {
        _state.value = _state.value.copy(
            launchIntent = null,
            launchIsInstall = false,
            message = if (isInstall) "无法打开系统安装器，请点「安装新版本」重试"
            else "无法打开安装权限设置，请到系统设置允许后重试",
        )
    }

    /** 直播中不拉起安装器：保留已下载状态，改为等播报结束后手动安装。 */
    fun deferInstall() {
        _state.value = _state.value.copy(
            launchIntent = null,
            launchIsInstall = false,
            pendingInstall = _state.value.hasDownloaded,
            message = if (_state.value.hasDownloaded) "安装包已就绪，播报结束后再安装" else _state.value.message,
        )
    }

    fun consumeIntent() {
        _state.value = _state.value.copy(launchIntent = null, launchIsInstall = false)
    }
}