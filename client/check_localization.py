"""客户端中文文案静态检查；不替代 Android 构建。"""
from pathlib import Path
import re
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
MAIN = ROOT / "app/src/main"
JAVA = MAIN / "java/app/liora/selfhost"


class LocalizationChecks(unittest.TestCase):
    def test_brand_paths_match(self):
        design = ROOT / "design"
        mark = [n.attrib["d"] for n in ET.parse(design / "Liora-mark.svg").getroot()]
        self.assertEqual(4, len(mark))
        for name in ("ic_liora_mark", "ic_launcher_foreground", "ic_stat_voice"):
            xml = ET.parse(MAIN / f"res/drawable/{name}.xml")
            self.assertEqual(mark, [n.attrib["{http://schemas.android.com/apk/res/android}pathData"]
                                    for n in xml.iter("path")])
        adaptive = ET.parse(MAIN / "res/mipmap-anydpi-v33/ic_launcher.xml")
        self.assertIsNotNone(adaptive.find("monochrome"))

    def test_all_xml_is_well_formed(self):
        for path in MAIN.rglob("*.xml"):
            with self.subTest(path=path):
                ET.parse(path)

    def test_string_resources_and_placeholders(self):
        strings = ET.parse(MAIN / "res/values/strings.xml").getroot()
        names = [node.attrib["name"] for node in strings]
        self.assertEqual(len(names), len(set(names)))
        values = {node.attrib["name"]: "".join(node.itertext()) for node in strings}
        expected = {
            "task_details": ["%1$s", "%2$s"],
            "playback_review_times": ["%1$s"],
            "danmaku_batch_window": ["%1$d"],
            "floating_status_with_role": ["%1$s", "%2$s"],
        }
        for key, value in values.items():
            if value != "Liora":  # 品牌名保持原文，其余固定资源必须有中文。
                self.assertRegex(value, r"[\u4e00-\u9fff]|^%1\$s · %2\$s$")
            self.assertEqual(re.findall(r"%\d+\$[sd]", value), expected.get(key, []))
        for path in MAIN.rglob("*"):
            if path.suffix not in {".kt", ".xml"}:
                continue
            text = path.read_text(encoding="utf-8")
            for name in re.findall(r"(?:R\.string\.|@string/)(\w+)", text):
                with self.subTest(path=path, resource=name):
                    self.assertIn(name, values)

    def test_no_raw_exception_or_status_display(self):
        for path in (JAVA / "ui").rglob("*.kt"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("it.message", text)
            self.assertNotIn("${t.status}", text)
        live = (JAVA / "live/LiveManager.kt").read_text(encoding="utf-8")
        self.assertNotIn("${t.message}", live)

    def test_status_mapping_keeps_protocol_values(self):
        task = (JAVA / "ui/screen/TaskScreen.kt").read_text(encoding="utf-8")
        for code in ["idle", "running", "paused", "stopped"]:
            self.assertRegex(task, rf'"{code}"[^\n]*-> R\.string\.task_status_')
        self.assertIn('task.status == "running"', task)
        floating = (JAVA / "floating/FloatingWindowService.kt").read_text(encoding="utf-8")
        for code in ["idle", "connecting", "live", "paused", "stopped"]:
            self.assertRegex(floating, rf'"{code}" -> R\.string\.floating_status_')
        self.assertIn("R.string.floating_status_unknown", floating)

    def test_error_messages_are_chinese(self):
        text = (JAVA / "network/UserFacingError.kt").read_text(encoding="utf-8")
        # 固定中文兜底常量逐条登记，任何新增显示文案都必须含中文且不含拉丁字母
        for key in [
            "HTTP_FALLBACK_400_422", "HTTP_FALLBACK_401", "HTTP_FALLBACK_403",
            "HTTP_FALLBACK_404", "HTTP_FALLBACK_409", "HTTP_FALLBACK_429",
            "HTTP_FALLBACK_5XX", "HTTP_FALLBACK_TIMEOUT", "HTTP_FALLBACK_IO",
        ]:
            with self.subTest(key=key):
                self.assertRegex(text, rf'{key} = "[^"\n]+"')
        for message in re.findall(r'"([^"\n]*[\u4e00-\u9fff][^"\n]*)"', text):
            with self.subTest(message=message):
                self.assertNotRegex(message, r"[A-Za-z]")
        # 400 走安全中文明文清洗（不禁 `<`），422 按字段名映射中文，不直接展示英文 msg
        self.assertIn("400 -> sanitizeServerDetail(errorBody)", text)
        self.assertIn("422 -> mapValidationError(errorBody)", text)
        self.assertNotIn(".message", text)
        self.assertLess(text.index("is SocketTimeoutException"), text.index("is IOException"))
        for field in ["share_url", "room_id", "title", "anchor_name"]:
            self.assertIn(f'"{field}" to ', text)
        for file in [
            "LoginScreen.kt", "TaskViewModel.kt", "VoiceViewModel.kt", "SettingsScreen.kt",
            "DanmakuViewModel.kt", "ScriptViewModel.kt", "RecordsViewModel.kt",
        ]:
            screen = (JAVA / "ui/screen" / file).read_text(encoding="utf-8")
            self.assertIn("toUserMessage(", screen)

    def test_room_link_form_entry_present(self):
        task = (JAVA / "ui/screen/TaskEditorScreen.kt").read_text(encoding="utf-8")
        self.assertIn("直播间链接或编号（必填）", task)
        self.assertIn("粘贴", task)
        self.assertIn("vm.onRoomInputChange", task)
        self.assertIn("draft.canSaveRoom", task)
        self.assertIn("draft.canCreate", task)
        api = (JAVA / "network/AiliveApi.kt").read_text(encoding="utf-8")
        self.assertIn('@POST("/api/v1/live/rooms/manual")', api)
        self.assertIn("suspend fun createRoomManual(", api)
        policy = (JAVA / "ui/screen/RoomFormPolicy.kt").read_text(encoding="utf-8")
        self.assertIn("enum class RoomMode", policy)
        self.assertIn("selectedRoomId: Int? = null", policy)

    def test_v21_pages_and_navigation(self):
        main = (JAVA / "ui/MainActivity.kt").read_text(encoding="utf-8")
        for route in ['"tasks"', '"scripts"', '"records"', '"settings"', '"manage"', '"editor', '"danmaku', '"self-check"']:
            self.assertIn(route, main)
        for label in ["首页", "话术", "记录", "我的"]:
            self.assertIn(f'"{label}"', main)
        for name in [
            "TaskManageScreen.kt", "TaskEditorScreen.kt", "SelfCheckScreen.kt",
            "HomePolicy.kt",
        ]:
            self.assertTrue((JAVA / "ui/screen" / name).exists(), name)
        for name in ["TaskManageScreen.kt", "TaskEditorScreen.kt", "SelfCheckScreen.kt", "DanmakuScreen.kt", "VoiceScreen.kt"]:
            text = (JAVA / "ui/screen" / name).read_text(encoding="utf-8")
            self.assertIn("BackHeader(", text)
        self.assertNotIn('composable("keep-alive")', main)
        checks = (JAVA / "ui/screen/SelfCheckScreen.kt").read_text(encoding="utf-8")
        for action in ("overlaySettingsIntent", "notificationSettingsIntent", "requestIgnoreBatteryOptimizations", "vendorGuide", "LifecycleResumeEffect"):
            self.assertIn(action, checks)
        task_manage = (JAVA / "ui/screen/TaskManageScreen.kt").read_text(encoding="utf-8")
        self.assertIn("HomePolicy.canDeleteTask", task_manage)
        editor = (JAVA / "ui/screen/TaskEditorScreen.kt").read_text(encoding="utf-8")
        self.assertIn("draft.stage == SubmitStage.Saving || draft.stage == SubmitStage.Creating", editor)

    def test_no_english_fixed_ui_labels(self):
        for path in (JAVA / "ui").rglob("*.kt"):
            text = path.read_text(encoding="utf-8")
            for label in re.findall(r'Text\("([^"\n]*)"', text):
                # Remove both ${expression} and $identifier interpolation.
                visible = re.sub(r"\$\{[^}]*\}|\$[A-Za-z_]\w*", "", label)
                # A nested Kotlin string ends this lexical match inside interpolation.
                visible = visible.split("${", 1)[0]
                with self.subTest(path=path, label=label):
                    if visible != "Liora":
                        self.assertNotRegex(visible, r"[A-Za-z]")
        settings = (JAVA / "ui/screen/SettingsScreen.kt").read_text(encoding="utf-8")
        self.assertNotIn(" ms\"", settings)

    def test_formatted_resource_arguments_match_models(self):
        models = (JAVA / "network/Models.kt").read_text(encoding="utf-8")
        task = (JAVA / "ui/screen/TaskScreen.kt").read_text(encoding="utf-8")
        settings = (JAVA / "ui/screen/SettingsScreen.kt").read_text(encoding="utf-8")
        floating = (JAVA / "floating/FloatingWindowService.kt").read_text(encoding="utf-8")
        self.assertRegex(models, r"data class LiveTaskOut\([\s\S]*?val room_id: Int")
        self.assertRegex(models, r"val danmaku_batch_window_ms: Int")
        self.assertIn("stringResource(R.string.task_details, statusLabel, HomePolicy.platformRoomNumber(task, state.rooms))", task)
        self.assertIn("stringResource(R.string.danmaku_batch_window, config.danmaku_batch_window_ms)", settings)
        self.assertIn("getString(R.string.floating_status_with_role, label, role)", floating)
        self.assertIn("val label = getString(", floating)
        self.assertIn("val role = getString(", floating)

    def test_notifications_use_chinese_resources(self):
        text = (JAVA / "player/AudioPlayerService.kt").read_text(encoding="utf-8")
        for name in ["app_name", "playback_channel_name", "playback_ready"]:
            self.assertIn(f"getString(R.string.{name})", text)
        self.assertIn('CHANNEL_ID = "ailive_playback"', text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
