# Android 自建客户端

这是 Liora 0.4.7 产品线的 Android 源码，不是浏览器预演。自行构建的包名为 `app.liora.selfhost`，不会覆盖其他 Liora 应用。没有内嵌账号、线上服务地址、付费 API 密钥、正式签名或预编译安装包。

## 1. 编译

- JDK 17、Gradle **8.9**、Android SDK Platform **35**（及对应 build-tools）。插件/依赖版本已固定在 Gradle 构建文件。首次构建需要访问 Google Maven、Maven Central 和 Gradle Plugin Portal，或使用已填满的本地缓存。
- 用 Android Studio 打开 **client** 目录；Gradle JVM 选 JDK 17，Gradle distribution 选择本机解压的 8.9。命令行也可用，[Gradle 发行包](https://gradle.org/releases/)请比对[官方校验值](https://gradle.org/release-checksums/)再解压。仓库不携带 wrapper JAR 或 SDK。可选：在已安装 Gradle 的本机运行 `gradle wrapper --gradle-version 8.9` 生成自己的 wrapper。
- 配置 `ANDROID_HOME` 和 `JAVA_HOME`（或本机私有的 `client/local.properties` 中写 `sdk.dir`）；从 `client/` 执行：

    gradle testDebugUnitTest assembleDebug assembleRelease
    python check_localization.py

安装调试包前检查 `app/build/outputs/apk/debug/`。默认不提供正式签名；未配置时 `app/build/outputs/apk/release/` 得到 **未签名** 的包，不能直接安装。未使用应用内录音，暂停/开播/实际扬声器路由需在目标机上手工确认。

## 2. 先启动自己的服务，再连接手机

1. 按仓库根 README 启动服务，并用自己的登录标识和强密码建账号。外部语音/语言/搜索供应商密钥只填在**服务端**，不要放入 APK。
2. 在手机登录页「服务器根地址」填自己的地址，点击保存并检查连接。填根地址（或 `/api/v1`），不填用户名、密码、查询参数。手机中的 `localhost` 指手机本身，不是电脑。
3. Debug 模拟器默认 `http://10.0.2.2:8000/`。Debug 真机只在受信任开发局域网使用 HTTP；服务需监听可达接口、防火墙只对该开发网段放行。Release 禁用明文并默认回环 `https://localhost/`，请把地址改成有受信任 TLS 证书的自建域名（反向代理需支持 WebSocket）。**生产不要用 Debug 包或向公网开放明文端口**。
4. 可选：提前在自己机器上的 `client/local.properties` 指定构建默认地址：

    api.debug.base.url=http://10.0.2.2:8000/
    api.release.base.url=https://live.example.invalid/

    `example.invalid` 是无效占位符，请换成**你自己的** HTTPS 地址。更换服务器会清除上一个账号的本地状态，需要重新登入。

## 3. 上手机之后可以做什么

- 在「话术」管理本房间文稿：预览导入、查看来源、编辑草稿、按服务端权限确认。受审核/试点开关限制的草稿不会因安装 Android 客户端而自动进入播报池。
- 创建房间/任务、设置主播及助播音色、进入播报准备状态。允许悬浮窗后，切到直播应用，再在悬浮窗点击「开始播报」。本机语音输出 ≠ 平台直播已采到声音，请用独立观众端监听；App 不申请麦克风权限。
- 「音色管理」可建获授权的克隆音色（需服务端支持和自己的供应商权限），也能明确点选一条「试听这一音色」。试听固定示例句，只送自己的服务端，使用严格所选音色；没有供应商、目录不可用、服务异常或不支持试听时不改播默认音色。购买的服务可能按量计费。试听仅本机，不进直播队列；本机播报中不能试听。
- 弹幕分两种。**人工补录**可以直接用；**授权弹幕推送**由部署者对接自己有权限的数据源。手机的「连接」只开启当前任务的接收，不会自动获取平台数据，也不等于已收到首条授权事件。在该页查看「自建任务编号/房间编号」，二者不是平台外部房号。凭据/接入示例在服务端文档，勿嵌入手机或在日志/截图中展示。
- 「我的」可检查语音模式。模拟模式只用于调通界面和队列，不代表有真人音色；已配置外部服务也不等于已验证凭据。Android 不会把文字自动交给手机的系统/云端朗读引擎。服务不可用时请检查服务端配置。
- 首个安装可人工授予通知、悬浮层；根据设备需要调整省电设置。未授予悬浮权限可在 App 内操作；不需要指定设备型号。

## 4. 自己签名与更新

用 Android Studio 的 Generate Signed Bundle / APK 或自己保管的密钥库签署发布包。可选的 `client/keystore.properties` 仅本机使用：

    storeFile=/path/to/your/private-upload.jks
    storePassword=<your-local-password>
    keyAlias=<your-alias>
    keyPassword=<your-local-password>

不要提交此文件、密钥库、密码或 APK。后续覆盖更新必须包名和签名一致，并提高 `-PappVersionCode=...`；展示版本用 `-PappVersionName=...`。应用内仅检查当前配置服务端的更新清单，默认没有公开更新包；要发布自己的更新，使用自有域、同签名安装包和哈希清单。外域下载、跳转及缺校验信息不作为安装来源。
