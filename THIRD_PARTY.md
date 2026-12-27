# 第三方组件与适配范围

本清单说明**自建版源码如何引用依赖**。项目有权授权的原创代码采用 [MITNC 1.1](LICENSE)，具体范围见 [LICENSE-SCOPE.md](LICENSE-SCOPE.md)；第三方组件、API 服务与语音各自适用其原有条款，本清单不改变它们的许可。仓库不提供第三方应用、SDK 安装档、音色模型、运行数据库或构建缓存。下载依赖与调用在线服务是两回事：前者的许可证不自动授予后者的商用或素材权利。

## 自建服务端

[运行依赖](server/requirements.txt) 和 [测试依赖](server/requirements-test.txt) 固定了已验证的直接依赖版本。下表为本次 Python 环境发行包的版本与许可证标识，不构成完整的跨平台传递依赖锁。实际版本以安装结果与 wheel 中的 `METADATA`、`LICENSE*`、`NOTICE*` 为准。

|用途|直接依赖（测试环境）|上游许可证|
|---|---|---|
|HTTP、WebSocket|FastAPI 0.168.1；Uvicorn 0.57.0；websockets 17.4|MIT；BSD-3-Clause；BSD-3-Clause|
|模型、存储、配置|SQLModel 0.0.50；Pydantic 2.14.4；pydantic-settings 2.16.4|MIT|
|认证、HTTP 客户端|python-jose 3.5.0；HTTPX 0.29.0|MIT；BSD-3-Clause|
|上传/文档|python-multipart 0.0.34；python-docx 1.2.0；openpyxl 3.1.5|Apache-2.0；MIT；MIT|
|测试|pytest 9.2.0；pytest-asyncio 1.5.0|MIT；Apache-2.0|

依赖树还可能包含 Starlette（BSD-3-Clause）、SQLAlchemy（MIT）、pydantic-core（MIT）、cryptography（Apache-2.0 OR BSD-3-Clause）、lxml（BSD-3-Clause；其二进制 wheel 中的 XML 库各有声明）、et_xmlfile（MIT）、typing_extensions（PSF-2.0）等。CPython 标准库适用 PSF 许可及附带声明；SQLite 使用所选 Python 运行时附带的实现。要核对本机安装的精确列表：在独立虚拟环境运行 `python -m pip inspect --local`。不要提交环境转储：它可能包含本地路径或私有索引位置。

## Android

版本与坐标以 [项目插件](client/build.gradle.kts) 和 [应用依赖](client/app/build.gradle.kts) 为准。仓库分发自己的源文件、XML 和构建声明，并不预装 Maven 依赖、Gradle 分发或 Android SDK。以下按用途列出主要直接依赖；重打包 APK 时仍需按解析后的全部依赖保留声明。

|用途|包与版本|上游声明|
|---|---|---|
|Android 构建、Kotlin|Gradle 8.9；Android Gradle Plugin 8.5.2；Kotlin（Android、Compose 编译插件、Serialization）2.0.20；KSP 2.0.20-1.0.25|Gradle/Kotlin/KSP 等开源组件以 Apache-2.0 为主；各分发及其依赖另附声明。Android SDK Platform 35 与 Build Tools 按官方 SDK 条款单独安装|
|界面、状态、导航|AndroidX Compose BOM 2024.09.00（UI、Material3、预览）；Navigation 2.8.0；Lifecycle 2.8.5；Activity 1.9.2；Core 1.13.1；DataStore 1.1.1；Hilt Navigation 1.2.0|AndroidX POM 以 Apache-2.0 为主；保留解析版本中的许可/NOTICE|
|网络、序列化、协程|Retrofit 和 Kotlinx Serialization Converter 2.11.0；OkHttp 4.12.0；kotlinx-serialization-json 1.7.1；kotlinx-coroutines-android 1.8.1|Apache-2.0|
|依赖注入、播放|Dagger/Hilt 2.52（含编译器）；AndroidX Media3 ExoPlayer / Common 1.4.1|Apache-2.0|
|JVM 测试|JUnit 4.13.2；kotlinx-coroutines-test 1.8.1|EPL-1.0；Apache-2.0|

JDK 17、Android SDK 及安装的系统版本由使用者自行取得，许可证依所选厂商及版本而定。可用 `gradle :app:dependencies --configuration releaseRuntimeClasspath` 检查实际发布版的依赖树；开发测试依赖不等于发布运行时依赖。

## 可选工具与在线服务

- 语音适配直接调用用户自行开通的云端接口（如 Microsoft Azure Speech）；不包含该服务的模型或第三方浏览器语音客户端。
- 如果启用本机音频后处理，须自行安装对应工具（如 FFmpeg）。具体二进制的许可取决于发行包的构建选项，本仓库不重分发该工具。浏览器、浏览器驱动及操作系统音频设备亦未附带。
- 语言模型、语音合成、克隆、搜索以及直播平台数据由部署者选用并自备有效授权；密钥和录音必须属于有权使用者。公开通信协议或客户端适配并不授予平台权限、声音权利或内容转授权。不得把第三方应用、未获授权音色、客户文档或真实直播原始记录加入此仓库。
- 本项目源码的公开可见性与第三方依赖的开放许可证是独立的。发布自己构建的容器、移动安装包或再分发依赖之前，请核对实际分发物及附带文件，而不是把本页当作许可证。
