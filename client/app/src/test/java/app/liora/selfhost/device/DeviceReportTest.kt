package app.liora.selfhost.device

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class DeviceReportTest {
    private fun report(manufacturer: String = "OnePlus", brand: String = "OnePlus") = DeviceReport(
        manufacturer = manufacturer,
        brand = brand,
        model = "Ace 2",
        release = "17",
        sdkInt = 37,
        overlayAllowed = true,
        notificationsEnabled = false,
        ignoringBatteryOptimizations = true,
        backgroundRestricted = false,
        vendor = "android",
    )

    @Test
    fun `report answers model os and permission questions without user input`() {
        val text = report().format()
        assertTrue(text.contains("机型：OnePlus OnePlus Ace 2"))
        assertTrue(text.contains("系统：Android 17（API 37）"))
        assertTrue(text.contains("悬浮窗权限：已开启"))
        assertTrue(text.contains("通知权限：未开启"))
        assertTrue(text.contains("已加入省电白名单：已开启"))
        assertTrue(text.contains("后台限制：未限制"))
    }

    @Test
    fun `vendor guide covers common domestic roms and a neutral fallback`() {
        assertTrue(report("Xiaomi", "Redmi").vendorGuide().contains("小米 / Redmi"))
        assertTrue(report("HUAWEI", "HONOR").vendorGuide().contains("华为 / 荣耀"))
        assertTrue(report("OPPO", "realme").vendorGuide().contains("OPPO / 一加 / realme"))
        assertTrue(report("vivo", "iQOO").vendorGuide().contains("vivo / iQOO"))
        assertTrue(report("Meizu", "Meizu").vendorGuide().contains("魅族"))
        assertTrue(report("Google", "google").vendorGuide().contains("其他机型"))
    }

    @Test
    fun `report format does not include account or device identifiers`() {
        val text = report().format()
        assertFalse(text.contains("IMEI", ignoreCase = true))
        assertFalse(text.contains("00000001000"))
    }
}