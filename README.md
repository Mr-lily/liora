# Liora · 自建版

**Liora 是一套直播播报工作台。** 自己部署一个服务端，就能从电脑或 Android 管理直播间、整理话术，让主播按稿播、助播处理提问。这个仓库提供 **0.4.7 稳定功能线的服务端、PC 工作台和 Android 应用源码**，不是只能点页面的演示。没有接入托管服务、共享账号、官方 APK、模型额度或直播平台授权。此处不是 0.5 的验收或发布。

## 开起来：先在电脑上试

需要 Python 3.13（本版测试环境），一个可写的本地目录。SQLite 随 Python 使用，不必先装数据库。以下命令都从本仓库根目录开始。

**Windows PowerShell：**

```powershell
cd server
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe manage.py init
.\.venv\Scripts\python.exe run.py
```

**Linux / macOS：**

```sh
cd server
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
.venv/bin/python manage.py init
.venv/bin/python run.py
```

第一次初始化时，输入**自己选的 11 位数字登录账号**和至少 12 位的独有口令，不要求短信验证。没有内置账号或通用密码；密码不回显、不写日志。已有管理员时不会覆盖。需要普通成员，可在同一服务器运行 `python manage.py add-user`。只开放给可信操作者；初始管理员唯一有权修改实例设置。

打开 **[本机工作台](http://127.0.0.1:8000/api/v1/console)**，登录自己的账号。先“登记直播间”（可填经授权的房间编号）→ 给这个房间添加话术 → 新建任务 → 开始播报。需要评论时再单独开启事件接收。**启动播报既不会替你在直播平台开播，也不会自动获得平台数据。** 默认 mock 是静音样本，界面走通不等于观众听见人声。

## 公开了什么，还要自己准备什么？

| 能力 | 仓库内的实现 | 要启动真实效果 |
|---|---|---|
| 房间、任务、话术库、账号 | SQLite 持久化、账号隔离、播控、按房间编辑及导入 | 无外部 API；仅需要自己的服务器 |
| Word / 表格 | 基础导入、逐条预览和勾选；可选 Word 向导的后台作业、事实核对、出处与房间提交保护 | 规则模式无需模型。向导需管理员明确启用并允许内部账号/房间；FAQ/幕后不冒充循环播稿 |
| PC 与 Android | Web 工作台、手机端任务/话术/音色、悬浮播控、试听、播放回执 | 手机连同一自建服务；设备安装/悬浮系统权限由用户决定。正式手机用自己签名的客户端 |
| 主播 / 助播 | 话术轮播、插话、欢迎、问题处理、去重、来源和播报回执 | 本地规则/话术先行；要语义生成/口语改写给服务端填模型参数；不可把模拟答复当事实。限定资料应答按账号/房间启用 |
| 真实人声、试听、克隆 | 独立 TTS 客户端、音色目录、缓存、带权限的克隆及真实状态 | 填自己的供应商地址、模型、音色和 API Key。克隆仅用本人或已授权录音，需要供应商开通相应能力 |
| 联网补充资料 | 可配 Brave 或自己的 JSON 检索服务；限制资料来源，失败保留“未核实”的状态 | 填自有接口/凭据，并开启检索权限。搜索摘要不是经过核实的事实 |
| 直播评论 | 人工输入，或经过鉴权并限定到任务/房间的正式事件入口；事件可进入原有问题回答及播报调度 | 将**有权获得数据的官方或签约服务**适配到入口。仅填房间链接不能获得弹幕；不含第三方私有抓取、签名或绕行代码 |
| 真实音频送进直播 | 当前端收到音频可在本机播放或伴听；提供音频线路检查 | 直播软件须采集已选浏览器/设备声音，真人话筒独立配置。播放回执不是观众端听见的证明 |

## 外部 API 从哪里填？

编辑**你自己的** `server/.env`，不要把它提交。模型、音色、语音克隆、搜索都在后端调用，手机/网页不需要供应商密钥。一项一项开；例如只想先听到声音，只配 TTS 即可。保存后重启自己的服务。

- [供应商配置与请求示例](docs/PROVIDERS.md)：百炼/Qwen、MiniMax、Azure Speech 和 OpenAI 兼容语音；OpenAI 兼容对话；Brave/自建检索；语音克隆及费用边界。
- [授权弹幕适配指南](docs/EVENTS.md)：开启任务接收、签发限时密钥、适配器上报、去重/撤销及常见错误。支持手动录入，不必把登录凭据交给供应商。
- [PC 工作台](docs/CONSOLE.md) · [自建网络、手机接入和 Word 向导](docs/SELF_HOST.md) · [Android 构建与签名](docs/ANDROID.md)。启动后的交互式 [API 说明](http://127.0.0.1:8000/docs) 显示路由、字段和鉴权要求。

## 目录与验证

`server/app/`：服务端、数据模型、话术/Word、调度与供应商；`server/app/web/`：完整 PC 工作台；`client/`：Android 客户端；`server/public_tests/`：合成数据构建的公开回归；`examples/offline-preview/`：保留的早期离线预演示例，**不是主产品**。

在 `server` 下运行 `python -m pip install -r requirements-test.txt`、`python -m pytest -q`。另见 [验证与明确未验证项](docs/VERIFICATION.md)。公开测试不需要供应商账号、生产数据或 APK。仓库不会声称已替你开通第三方服务、已通过真实直播平台验收，或达到了某个观众响应时延。

**有权授权的原创代码采用 [MITNC 1.1（No Capture）](LICENSE)。** 许可范围与例外见 [LICENSE-SCOPE.md](LICENSE-SCOPE.md)，本许可不授予托管服务、账号或平台授权。 第三方的独立许可不受影响。见 [第三方依赖](THIRD_PARTY.md) 与 [安全部署说明](SECURITY.md)。
