# Android 本地预演

这是专供本仓库构建的演练应用，不是原生产客户端或兼容安装包。无网络、录音、存储或覆盖其他应用的权限，无账号、上报和更新检查。用两个虚拟房间录入并模拟话术/问答。数据只在当前 Activity 内存中，退出或系统销毁后丢弃。不会发声。

**准备：** JDK 17、Android SDK Platform 35 / Build Tools、Gradle 8.9、Android Gradle Plugin 8.5.2、Kotlin Android 2.0.20。将本机 SDK 设置到 `ANDROID_HOME`。仓库不分发 SDK、Gradle 安装包或 wrapper JAR。

进入 `android/` 执行：

```console
gradle :app:testDebugUnitTest :app:assembleDebug
```

已有依赖缓存时可加 `--offline`。也可用 `gradle :app:assembleRelease` 得到**未签名** release 产物；项目不含签名配置。由 Android Studio 打开此目录时选 JDK 17 与兼容 Gradle。使用 SDK、构建工具和运行环境时遵守提供方条款。

可复用模块：`PlaybackWatchdog.kt`（按字数计算超时、停滞检测）、`PlayerRecovery.kt`（重建节流）、`OverlayGeometry.kt`（拖动边界）。这些模块不等于授权使用系统悬浮窗、平台数据或外部语音服务。示例界面只演示文字，不实施原产品的真实音频流。
