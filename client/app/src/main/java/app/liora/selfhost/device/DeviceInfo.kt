package app.liora.selfhost.device

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import java.util.Locale

/** 自检报告只包含机型、系统与开关状态，不读取手机号、账号或设备唯一标识。 */
data class DeviceReport(
    val manufacturer: String,
    val brand: String,
    val model: String,
    val release: String,
    val sdkInt: Int,
    val overlayAllowed: Boolean,
    val notificationsEnabled: Boolean,
    val ignoringBatteryOptimizations: Boolean,
    val backgroundRestricted: Boolean,
    val vendor: String,
) {
    fun vendorGuide(): String = when {
        manufacturer.contains("xiaomi", true) || brand.contains("redmi", true) || brand.contains("xiaomi", true) ->
            "小米 / Redmi：设置 → 应用设置 → 应用管理 → Liora → 自启动、省电策略设为无限制，并在最近任务中锁定"
        manufacturer.contains("huawei", true) || brand.contains("honor", true) ->
            "华为 / 荣耀：设置 → 应用 → 应用启动管理 → Liora 关闭自动管理，允许自启动、关联启动和后台活动"
        manufacturer.contains("oppo", true) || brand.contains("oneplus", true) || brand.contains("realme", true) ->
            "OPPO / 一加 / realme：设置 → 电池 → 应用耗电管理 → Liora 允许后台运行，并关闭智能省电限制"
        manufacturer.contains("vivo", true) || brand.contains("iqoo", true) ->
            "vivo / iQOO：设置 → 电池 → 后台耗电管理 → Liora 允许高耗电，并在 i 管家内允许自启动"
        manufacturer.contains("meizu", true) ->
            "魅族：手机管家 → 权限管理 → 后台管理 → Liora 保持后台运行"
        else -> "其他机型：在系统设置中允许 Liora 自启动、后台运行并关闭电池优化"
    }

    fun format(): String = buildString {
        appendLine("机型：$manufacturer $brand $model")
        appendLine("系统：Android $release（API $sdkInt）")
        appendLine("悬浮窗权限：${yesNo(overlayAllowed)}")
        appendLine("通知权限：${yesNo(notificationsEnabled)}")
        appendLine("已加入省电白名单：${yesNo(ignoringBatteryOptimizations)}")
        appendLine("后台限制：${if (backgroundRestricted) "已限制" else "未限制"}")
        append("建议设置：${vendorGuide()}")
    }

    private fun yesNo(value: Boolean) = if (value) "已开启" else "未开启"
}

object DeviceInfo {
    fun collect(context: Context): DeviceReport {
        val pm = context.getSystemService(PowerManager::class.java)
        val nm = context.getSystemService(android.app.NotificationManager::class.java)
        val notifications = nm?.areNotificationsEnabled() ?: false
        val am = context.getSystemService(ActivityManager::class.java)
        val restricted = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && am?.isBackgroundRestricted == true
        return DeviceReport(
            manufacturer = Build.MANUFACTURER.orEmpty().ifBlank { "未知" }.let(::titleCase),
            brand = Build.BRAND.orEmpty().ifBlank { "未知" }.let(::titleCase),
            model = Build.MODEL.orEmpty().ifBlank { "未知" },
            release = Build.VERSION.RELEASE.orEmpty(),
            sdkInt = Build.VERSION.SDK_INT,
            overlayAllowed = Settings.canDrawOverlays(context),
            notificationsEnabled = notifications,
            ignoringBatteryOptimizations = pm?.isIgnoringBatteryOptimizations(context.packageName) ?: false,
            backgroundRestricted = restricted,
            vendor = "android",
        )
    }

    private fun titleCase(raw: String): String {
        if (raw.isEmpty()) return raw
        return raw.substring(0, 1).uppercase(Locale.US) + raw.substring(1)
    }

    fun overlaySettingsIntent(context: Context): Intent =
        Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:${context.packageName}"))

    fun notificationSettingsIntent(context: Context): Intent =
        Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
}