# 让自己的直播间接收弹幕

Liora 自建版有两种输入：**手动输入**（`manual`）和**授权数据源推送**（`authorized_push`）。后者把你的数据提供方已有的事件交给 Liora 的同一套问答、调度和播报逻辑。Liora 不内置平台数据权限，也不会因为知道一个房间号就去抓取评论。请先确认平台确实向你的应用、账号和房间开放**普通弹幕**；其他类型的开放事件不代表有这项权限。

## 第一次接入

1. 自建后台并登录，添加自己有权限的直播间，创建该房间的任务。填数据提供方认定的**外部房间标识**（例如 `demo-room`）。它不同于 Liora 数据库自增 ID。
2. 在工作台选中该任务，开启**弹幕接收**。也可以用登录令牌调用 `POST /api/v1/live/tasks/{tid}/collector/start`。这一步不替你在平台开播，也不会启动播报。
3. 生成该任务的接入密钥，把返回的**端点、外部房间标识和接入密钥**交给你自己的可信适配程序。只在自己的服务器保存密钥，不放浏览器代码、URL、仓库、截图或日志。无需将账号密码或个人登录令牌交给数据方。
4. 让适配程序从平台正式授权的 API 或签约服务接收事件，按下文格式转发。平台回调格式通常不同；只有供应方原生支持下述格式和请求头时才可直接填写 URL。需要在适配程序内核实上游签名/授权和房间，然后发送；此仓库不包含特定平台的非公开协议或签名算法。
5. 验证有一条真实授权事件出现在对应任务的「现场动态」并标记**授权推送**，再开始播报。开启收件、已签发密钥、已收到事件、已经正常答出或观众听到，是不同状态。无数据源时，手动演练不算实弹验证。

## 接口

下列 `{tid}` 均是 **Liora 内部任务 ID**；所有接口同一自建服务、相同 API 前缀。公网必须使用 HTTPS。

| 操作 | 方法与相对路径 | 认证 | 说明 |
|---|---|---|---|
| 开启接收 | `POST /api/v1/live/tasks/{tid}/collector/start` | 账号 Bearer | 本账号所属任务。重复开启不换绑、不签发密钥 |
| 签发或轮换 | `POST /api/v1/live/tasks/{tid}/events/key` | 同一账号 Bearer | JSON `{"ttl_seconds":3600}`；60～86400 秒，旧密钥立即失效 |
| 投递事件 | `POST /api/v1/live/tasks/{tid}/events` | `X-Liora-Event-Token` | 见下例。端点不接受账号 Bearer 替代 |
| 查询状态 | `GET /api/v1/live/tasks/{tid}/stats` | 同一账号 Bearer | 见 `danmaku_source` 中的接收、最近时间、累计接受/重复数 |
| 撤销密钥 | `DELETE /api/v1/live/tasks/{tid}/events/key` | 同一账号 Bearer | 204。接收器仍在，可新签发 |
| 关闭接收 | `POST /api/v1/live/tasks/{tid}/collector/stop` | 同一账号 Bearer | 同时撤销当前接入密钥 |

签发结果：`{"endpoint":"/api/v1/live/tasks/31/events","room_id":"demo-room","token":"<本次只显示一次>","expires_at":<Unix秒>}`。密钥只对该账号、该房间、该任务、本次接收有效，不能登录、读取历史或控制任务。换房、禁用账号、停止接收、停播或重启，不能沿用原密钥。控制台普通演练仍走本人认证的 `/api/v1/live/tasks/{tid}/messages`，不会冒充已从平台采集。

**适配程序发送一条评论**（复制前把变量换成自己的值；示例不访问平台）：

```python
import os
import httpx

base = os.environ["LIORA_BASE_URL"].rstrip("/")
task_id = int(os.environ["LIORA_TASK_ID"])
# 来源侧必须已获授权且已验证这条事件，request_id 应当稳定，不要每次重试生成新 ID。
payload = {"room_id": "demo-room", "items": [
    {"event_id": "provider-001", "msg_type": "chat", "content": "周末能用吗？", "nickname": "示例观众"}
]}
r = httpx.post(f"{base}/api/v1/live/tasks/{task_id}/events",
    headers={"X-Liora-Event-Token": os.environ["LIORA_EVENT_TOKEN"]}, json=payload, timeout=5)
r.raise_for_status()
print(r.json())  # 首发 {"accepted":1,"duplicated":0}；相同事件重发 {"accepted":0,"duplicated":1}
```

每批 1～20 条，最大 32 KiB。`event_id` 为提供方稳定事件 ID（1～96 位，ASCII 字母、数字、点、短横线、下划线或冒号；多来源应有不同前缀）。`msg_type` 可选 `chat/member/like/gift/room_stats`，默认为 chat。评论正文非空，最多 1000 字符；昵称可留空，最多 80 字符。可选 `ts` 是最近 15 分钟内的 Unix 秒（容许 30 秒时钟偏差）；未提供以服务端接收时间为准。禁止传用户令牌、原始事件包、来源自声明等额外字段。

**结果与重试：**202 说明事件已受理并去重，不是回复成功。去重范围为同一账号、房间、任务和 event_id；已保存的事件可跨密钥轮换和重启识别重复。该任务未开播时事件仍会记录、展示，但不会在下次开播补播过时的提问。401 检查密钥、有效期和接收状态；403 核对账号、任务和房间，不要盲重试；409 等房间切换结束；413 拆包；415 或 422 修正格式；429 按 `Retry-After` 退避；网络或临时服务故障用**原 event_id**有限次数重试。每任务限流稳态 20 条/秒、突发 120 条。接收端不主动外联。用户对上游提供方的调用时延、权限、费用和数据保留策略自行负责。

独立回归（自建服务目录，已装开发依赖）：`python -m pytest -q public_tests/test_authorized_events.py`。测试只用合成事件、真实本地 JWT 与隔离 SQLite，不产生平台费用。真实平台是否授权、观众侧首声/准确率需使用者在自家环境验收。
