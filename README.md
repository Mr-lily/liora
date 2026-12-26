# Liora · 本地离线预演版

这是从 Liora 中挑出可单独运行的源代码，配上新的本地演练入口，供你在自己的电脑上了解「备播、问答、Word 预审」是怎么工作的。**不是线上正式版的镜像，不带账号、直播接入、商业音色或整套 Android 应用**。不用连接任何直播间，不需要 API Key。

## 三分钟运行（Python 3.11 及以上）

下载本仓库，在包含本 README 的目录打开终端。Windows 可以把下面的 `python` 换成 `py -3`，macOS/Linux 通常是 `python3`。

```console
python -m liora demo
python -m liora serve
```

第二条命令保持运行，用**同一台电脑**的浏览器打开 [本地预演台](http://127.0.0.1:8765/)。若端口占用，可用 `python -m liora serve --port 8766`。按 Ctrl+C 关闭，资料随之清空。基础预演只需 Python 标准库，不用安装依赖。

1. 选「示例房间 A」，写一句话并加入；切到 B 时看不见 A 的话术。勾选「通用资料」才会使用通用库。
2. 在 A 保存一条你已核实的问答，再模拟提问。问答不会进入循环播报。部分常见酒店问题支持受约束的同义问法；未命中或有冲突时会提示未确认。此演示不联网找答案、不调用语义大模型。
3. 「看断句」返回可供朗读的句子，不生成或播放音频。

## 可选：在本机预览 Word

先准备独立 Python 环境并安装从公共软件源取得的可选依赖。下载依赖需要联网，仅安装时需要；预审不把文档上传给第三方。

```console
python -m venv .venv
```

Windows PowerShell 用 `.\.venv\Scripts\python.exe`，macOS/Linux 用 `./.venv/bin/python` 代替下面的 `python`：

```console
python -m pip install -r requirements-word.txt
python -m liora serve
```

在最后一栏选酒店或年卡模板，再选自己有权处理的 **.docx，最大 2 MiB**。也可以用 `python -m liora preview your-document.docx --template annual_card_v1` 在本机输出 JSON。命令行会把原文片段写到你自己的终端；不要把该输出发给不该看到文档的人。

解析保留段落或表格坐标，区分口播、问答、幕后和待核内容；规则只覆盖部分事实类型，**不会把草稿自动放进话术库**。无适配模板、事实遗漏或冲突时，回到原文人工核对，不把「未抽取」当成「已核实」。

## 安卓：可单独构建的离线预演示例

[`android/`](android/README.md) 是**新建的本地示例界面**，能录入话术、切换示例房间、模拟问答，并附带来自 Liora 的播放看门狗、恢复节流、悬浮窗边界三个 Kotlin 模块。它没有网络/录音/悬浮窗权限，不连接 PC 服务，也不可用来开播。没有附带任何签名、APK 或 Gradle 包装器二进制。

## 项目结构与边界

|目录|内容|
|---|---|
|`liora/word_v2/`|源文读取定位、事实抽取、用途规则、两套模板、草稿、硬校验|
|`liora/grounded_claims.py` / `grounded_intent.py`|受限事实和候选意图确认组件；不包含模型提供方。Web 演练接入的是事实校验，不运行意图模型|
|`liora/room_scope.py` / `sentence_split.py`|原项目的本场话术库选取与断句规则|
|`liora/workspace.py`、`server.py`、`web/`|新配的房间隔离、模拟操作、浏览器界面；仅回环地址/进程内数据|
|`android/`|无网络权限的本地 Android 演练和 Kotlin 模块|
|`tests/`|新写的合成回归，无业务文档或历史测试附件|

**不含**真实平台采集、第三方协议/签名、音色克隆、模型或联网检索适配、在线账号系统、后台存储、生产部署工具/配置/更新渠道，以及原应用素材。不能凭本仓库连接商业服务。不是 0.5 产品验收或线上版本声明。

## 验证

```console
python -m unittest discover -s tests -v
```

不装 Word 依赖时，真实格式的 Word 合成回归会明确跳过。装好后应无跳过。安卓离线构建说明见 [Android 说明](android/README.md)。没有真实直播、商用模型费用或真机测试是这些检查的前置条件。

## 权利与依赖

本仓库**公开供查看，未授予额外的复制、修改或再分发许可**。没有项目级开源许可证；公开可见不等于整体采用 MIT、Apache 或其他开源许可。第三方组件仍按各自许可证提供；详见 [第三方说明](THIRD_PARTY.md)。[安全与隐私边界](SECURITY.md) 说明了适用场景与限制。
