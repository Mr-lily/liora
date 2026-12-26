# 自建部署：局域网、HTTPS、后台任务

## 本机 / Docker

默认只监听 `127.0.0.1:8000`。SQLite、音频缓存、上传中间态和 JWT 签发密钥由**你**的实例生成，根目录是 `server/data/`；生产请用专门的数据目录或持久化卷，不要放静态 Web 根目录或 Git。不要运行多个 Uvicorn workers：播报、事件接收与后台作业共享单一调度进程。附带的容器方案与本机 Python 部署等价，不安装直播平台、官方凭据或 FFmpeg；FFmpeg 的可选音频处理由部署者另外安装。

有 Docker Compose 的系统，从仓库根目录：
```sh
cp server/.env.example server/.env
docker compose build
docker compose run --rm liora python manage.py init
docker compose up -d
```
PowerShell 可用 `Copy-Item server/.env.example server/.env`。容器内监听所有接口，宿主映射仅回环；独立 Docker 命名卷保存状态。部署脚本默认不会创建云主机、域名或公网映射。

## 手机与另一台电脑

`127.0.0.1` 永远是正在使用的**这台设备**，手机输入它不能访问你的电脑。Android 模拟器的调试入口和真机 HTTPS 约束见 [Android 文档](ANDROID.md)。

1. 正式使用：给**自己的域名**配置 DNS/证书，反向代理到 `127.0.0.1:8000`，允许 WebSocket Upgrade、为持续连接设置合适的空闲超时。后端仍只监听回环。在 `.env` 填 `PUBLIC_BASE_URL=https://你实际控制的域名` 后重启；手机从同一地址登录自己的账号。不要把密码/API key 拼进 URL。
2. 反向代理只信任其**直接相邻的那个 IP**。例如代理与后端同机且走 IPv4 回环时可设置 `TRUSTED_PROXIES=127.0.0.1`；不要给全网段或 `*`。用防火墙限制后端，不要公开调试、管理工具或数据库。建议放在 VPN/内网，HTTPS 为账户和事件凭据必需。
3. 受控局域网开发：只在可信网络把 `HOST` 改为电脑的局域网地址；把 `PUBLIC_BASE_URL` 设为本机可达的地址并显式放行端口。需要本地 HTTPS 时使用设备信任的证书。生产 Android 不接受明文；不要为了图方便在正式包放开明文或跳过证书校验。相同 Wi‑Fi 并不保证放行：还要确认访客网络隔离和防火墙规则。
4. 不会自动替直播伴侣选择声音设备。先确认电脑/手机本机有声，再看直播软件采集电平，最后用**另一设备**听观众首声。不要把直播伴侣在采集的显示器/声卡和观众外放互相回采。

Caddy 反向代理示意（替换为你自己的真实域名；无此域名不会生效）：
```caddyfile
liora.example.invalid {
    reverse_proxy 127.0.0.1:8000
}
```

## 导入和助播

基础文档导入直接在 PC/手机话术页使用，预览确认后才写入。高级 Word 向导用合成稿先试，准备步骤：

1. 建房后记下 `GET /api/v1/auth/me` 返回的 **id** 和 `GET /api/v1/live/rooms` 返回的房间 **id**。这不是登录手机号，也不是平台的 `room_id`。
2. 在服务端配置 `WORD_IMPORT_V2_ENABLED=true`、`WORD_IMPORT_V2_ALLOWED_USER_IDS=你的内部账号ID`、`WORD_IMPORT_V2_TEST_ROOM_IDS=你的内部房间ID`，重启；多个值使用英文逗号。两份名单缺一即拒绝。不要对公网赋予通配权限。
3. 上传自有 DOCX，后台解析。用 `/api/v1/scripts/import/word/jobs` 建单（文件、内部房间 ID、模板 ID、幂等键），浏览器或手机按任务 ID 获取结果。只有可提交话术且房间未播时才准写入。模板 ID 为 `hotel_v1` 或 `annual_card_v1`。幕后/未核内容不得播，FAQ 默认是审核稿，不把审核动作当自动问答放行。
4. 结构化助播资料的实验路径有意保留按**内部账号＋内部房间＋期限**的许可。开启 `DANMAKU_GROUNDED_ANSWERS=true` 且设置 `DANMAKU_GROUNDED_ROLLOUT` 为 JSON 数组。结构例：`[{"user_id":1,"room_id":1,"mode":"offline","until":"2030-01-01"}]`；请替换成**实际授权房间和结束日期**。模式 offline/docs/web 必须与所选模型、可信来源及授权配套。未授权不扩范围，不承诺能回答所有长尾问题。
5. 供应商计费由部署者负责。问答默认先用本地资料；外部模型、检索、语音是独立配置。未填/未获授权的能力不应被标作真实可用。不为了提高回答率而把未核实的价格、权益或限制写进话术。

## 运维

以普通 OS 账号和独立防火墙规则运行，数据目录仅该账号可读写。代理日志不得记录请求正文、密码、Authorization、事件密钥、签名播放路径或 WebSocket 查询令牌。备份或迁移需先停止写入，整体保留 SQLite、音频缓存和实例私钥；在隔离环境恢复验证后再切换。仓库不提供任何官方客户端签名、厂商账号、证书或原始素材。更换密钥需要重新登录、清理并重新预合成缓存。不要混用其他实例的账号、旧数据库、缓存或 Android 签名。
