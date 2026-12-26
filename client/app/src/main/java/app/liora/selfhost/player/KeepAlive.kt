package app.liora.selfhost.player

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings

/**
 * 后台保活的三件事：省电白名单、厂商自启设置入口、当前是否已被系统放行。
 *
 * 单机开播（同一台手机既推流又播报）时，播报服务要在直播 App 的前台长期活着，
 * 光有前台服务不够——厂商省电策略会把「后台 + 长时间占音频」的应用直接杀掉。
 * 这里能做的只是把用户送到正确的设置页，剩下的开关只能由用户自己打开。
 */
object KeepAlive {

    fun isIgnoringBatteryOptimizations(context: Context): Boolean {
        val pm = context.getSystemService(PowerManager::class.java) ?: return false
        return pm.isIgnoringBatteryOptimizations(context.packageName)
    }

    /** 优先弹系统的「允许后台运行」对话框；个别机型不认这个动作，退回到电池优化列表页。 */
    fun requestIgnoreBatteryOptimizations(context: Context) {
        val direct = Intent(
            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
            Uri.parse("package:${context.packageName}"),
        ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        val fallback = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { context.startActivity(direct) }
            .onFailure { runCatching { context.startActivity(fallback) } }
    }

    /** 厂商「后台自启 / 省电策略 / 锁定任务」没有统一入口，只能把用户送到本应用详情页自己开。 */
    fun openAppDetails(context: Context) {
        val intent = Intent(
            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
            Uri.parse("package:${context.packageName}"),
        ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { context.startActivity(intent) }
    }
}
