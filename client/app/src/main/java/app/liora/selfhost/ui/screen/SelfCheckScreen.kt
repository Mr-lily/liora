package app.liora.selfhost.ui.screen

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.TextButton
import androidx.compose.foundation.lazy.items
import app.liora.selfhost.ui.theme.LioraIcons
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import app.liora.selfhost.device.DeviceInfo
import app.liora.selfhost.player.KeepAlive

private data class DeviceCheck(val title: String, val ok: Boolean, val hint: String, val open: () -> Unit)

@Composable
fun SelfCheckScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val clipboard = LocalClipboardManager.current
    var report by remember { mutableStateOf(DeviceInfo.collect(context)) }
    LifecycleResumeEffect(Unit) {
        report = DeviceInfo.collect(context)
        onPauseOrDispose {}
    }
    val checks = listOf(
        DeviceCheck("悬浮窗", report.overlayAllowed, "允许在直播应用上方显示播报控制球") {
            context.startActivity(DeviceInfo.overlaySettingsIntent(context))
        },
        DeviceCheck("播报通知", report.notificationsEnabled, "开启通知，方便返回正在运行的播报服务") {
            context.startActivity(DeviceInfo.notificationSettingsIntent(context))
        },
        DeviceCheck("省电白名单", report.ignoringBatteryOptimizations, "允许后台运行，降低长时间播报被中断的风险") {
            KeepAlive.requestIgnoreBatteryOptimizations(context)
        },
        DeviceCheck("后台活动", !report.backgroundRestricted, "在应用电池设置中解除后台限制") {
            KeepAlive.openAppDetails(context)
        },
    )
    val (passed, pending) = checks.partition { it.ok }
    Scaffold(topBar = {
        BackHeader("本机自检", onBack = onBack, topInset = true,
            onRefresh = { report = DeviceInfo.collect(context) })
    }) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(start = 20.dp, end = 20.dp, top = 8.dp, bottom = 28.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item {
                LioraCard {
                    Column(Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        Text(if (pending.isEmpty()) "系统检查已通过" else "还有 ${pending.size} 项待处理",
                            style = MaterialTheme.typography.titleLarge)
                        LinearProgressIndicator(progress = { passed.size.toFloat() / checks.size }, modifier = Modifier.fillMaxWidth())
                        Text("权限与后台保活 · 已通过 ${passed.size} / ${checks.size} 项。返回本页自动复查。",
                            style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
            if (pending.isNotEmpty()) {
                item { SectionTitle("建议处理") }
                items(pending, key = { it.title }) { check ->
                    LioraFlatRow(title = check.title, subtitle = check.hint, icon = LioraIcons.Shield, meta = "去设置",
                        onClick = { runCatching { check.open() }.onFailure { KeepAlive.openAppDetails(context) } })
                }
            }
            if (passed.isNotEmpty()) {
                item { SectionTitle("已通过") }
                items(passed, key = { it.title }) { check ->
                    LioraFlatRow(title = check.title, icon = LioraIcons.Check, meta = "正常")
                }
            }
            item { SectionTitle("后台保活 · 手动确认") }
            item {
                LioraCard {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text("自启动与最近任务", style = MaterialTheme.typography.titleMedium)
                        Text("${report.manufacturer} ${report.brand} ${report.model} · 系统 ${report.release}", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Text(report.vendorGuide(), style = MaterialTheme.typography.bodyMedium)
                        Text("厂商自启、后台运行与锁定最近任务没有统一入口，本应用只能帮你打开系统页面，需要你人工确认；改完后请切回本应用复验播报是否持续。", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            item {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    SoftActionButton(
                        text = "应用详情",
                        onClick = { KeepAlive.openAppDetails(context) },
                        modifier = Modifier.weight(1f),
                    )
                    SoftActionButton(
                        text = "复制本机信息",
                        onClick = { clipboard.setText(AnnotatedString(report.format())) },
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }
    }
}
