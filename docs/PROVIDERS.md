# 自己的 API：模型、语音、克隆与检索

**先选你要启用的能力。** 不需要一次配齐所有供应商。填写服务端的私有 `.env`，重启后再测；勿把密钥放入 Git、浏览器代码、App 安装包、聊天室或问题报告。PC 与手机都连你自己的 Liora 后台，不需要分别保存模型密钥。部署方负责外部账户、地域、授权、速率/开支限制和录音/稿件使用权。仓库不提供任何第三方的共享服务或额度。

| 想做什么 | 填哪些字段 | 不填会怎样 |
|---|---|---|
| 管理账号/房间、编辑话术、Word 导入、播控流程 | 不需要模型服务 | 本机仍能运行；模型特有的操作不可用 |
| 听见真正的人声、试听选中的音色 | `TTS_PROVIDER`、`TTS_BASE_URL`、`TTS_API_KEY`、`TTS_MODEL`（如适用）、`TTS_VOICE` | 默认 `mock` 是**静音 WAV 验线**，不是已生成的真人声；真实试听会说明不可用 |
| 语义问答/改写 | `LLM_PROVIDER=openai-compatible`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY` | `mock` 只走本地模板、不访问大模型；不代表理解了问题 |
| 克隆本人或获授权者的声音 | 可用的百炼 TTS，再开通同业务空间的 `voice-enrollment` 权限 | 明确失败，不创建“已克隆”的虚假音色 |
| 搜索补资料 | 选择 `brave` 或 `json-api`，填 `WEBSEARCH_API_URL`、`WEBSEARCH_API_KEY`；给相应任务启用联网检索 | 默认 `none`，不会抓网页或改用其他搜索服务 |
| 收取直播事件 | 你的合法平台接口或已授权事件桥接 | 参阅 [授权事件](EVENTS.md)，不需要提交平台密码给 Liora |

## 配置例：先试文本，再开语音

以下值是占位符，不能直接连通。供应商给的是完整端点时，看清程序会追加哪一段，不要重复填路径。远程传输使用 HTTPS；开发机上的自建兼容模型仅 **localhost / 回环 IP** 可用 HTTP 且无需 Bearer。公网服务缺 key 不会发出请求。key 永远只填到它所属的服务端点；自行配置反向代理时，确保访问与日志权限得到保护。

```dotenv
# 一个 OpenAI 兼容的聊天接口（也可以填自己运行的兼容模型）
LLM_PROVIDER=openai-compatible
LLM_BASE_URL=https://your-model.example.invalid/v1
LLM_MODEL=replace-with-your-authorized-model-id
LLM_API_KEY=
# 程序追加 /chat/completions，读取 choices[0].message.content。

# 一个 OpenAI 兼容的语音服务；与上面的模型服务可以完全独立。
TTS_PROVIDER=openai-compatible
TTS_BASE_URL=https://your-speech.example.invalid/v1
TTS_MODEL=replace-with-enabled-speech-model
TTS_VOICE=replace-with-its-voice-id
TTS_FORMAT=mp3
TTS_API_KEY=
# 程序追加 /audio/speech，要求直接返回音频字节，不是 JSON 包装或下载页面。
```

LLM 语音/模型设置不是一回事：填了 `LLM_API_KEY` 并不会开通 TTS。模型 ID、音色 ID 应取自所选模型和地域的目录，不是界面展示名。调试用短句且先设供应商预算，别拿整场文稿作首次连通测试。模型未返回有效答案，不会把它报告成成功；直播资料不足也不应猜测。

## 可选语音协议（四选一）

* **百炼 `qwen`**：`TTS_BASE_URL` 填自己业务空间的根 URL，不加 `/v1`；POST `/api/v1/services/audio/tts/SpeechSynthesizer`，Bearer 鉴权。请求携带模型、选定音色和文本；取返回的短期音频链接。下载地址若不在同一源，必须在 `TTS_AUDIO_HOSTS` 逐个填写你已核实的音频 CDN **精确主机名**（逗号分隔，不填星号）；下载不携带 API key、不跟随重定向。不同地域/模型可用音色并不相同，目录条目不证明供应商已经给你授权。
* **MiniMax `minimax`**：填该账户的 API 根 URL、模型、音色和密钥，按需另填 `TTS_MINIMAX_GROUP_ID`；POST `/v1/t2a_v2`，期待 `data.audio` 的十六进制音频。不要填上一个厂商的音色名。
* **Azure Speech `azure`**：填自己的语音资源区域端点根，如 `https://{region}.tts.speech.microsoft.com`、资源 key 和该区支持的 Neural 音色 ID；程序调用授权的 [Azure Speech REST API](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-text-to-speech) 的 `/cognitiveservices/v1`。本适配器不冒用浏览器的朗读服务，不需要安装 Edge。方言及风格依符号对应的具体音色能力，Liora 不承诺对所有引擎开放；Azure 这一适配器使用所配置音色/语速。
* **`openai-compatible`**：见上例。可接供应商或本地模型，约定 `{model,voice,input,response_format}`。当前请求不发送其他语音平台专用的情绪/克隆字段。

语音上游出错（无权限、无声数据、模型不匹配等）会返回不可用；不会把静音标成已成功合成、把文本偷偷送去别的云语音，或把一套供应商的 key 转发到另一家。排查顺序：核对供应商/地域 → 账号中的模型权限 → 上游 URL 是否被重复拼接 → 音色 ID → CDN 白名单。试听成功只代表设备能播放此回复，不等于直播间观众已经听见；还要单独确认直播工具的音频输入。

### 音色克隆的数据去向

仅上传有明确使用许可的参考音频。上传不是“只在本地处理”：文件会先由自己的后端接收，再交给选择的百炼业务空间。创建、查询、删除使用同一根 URL 下 `POST /api/v1/services/audio/tts/customization`；模型为 `voice-enrollment`，动作 `create_voice/query_voice/delete_voice`。创建返回 ID 之后仍是待审，供应商确认为可用后才能选用于正式播报。上传上限 8 MiB，推荐 WAV/MP3/M4A。可选 `ffprobe` 在 PATH，或配置 `FFPROBE_PATH` 作本地音频预检；最终录音接受条件由供应商判定。删除/数据保留以该服务的实际回执和条款为准。

## 检索：只对接选中的 API

```dotenv
DANMAKU_WEBSEARCH=true
WEBSEARCH_PROVIDER=json-api
WEBSEARCH_API_URL=https://your-search.example.invalid/api/search
WEBSEARCH_API_KEY=
WEBSEARCH_MAX_RESULTS=3
```

**自建 JSON 契约**：程序向完整 URL 发 POST，`Authorization: Bearer <your-key>`；请求 `{"query":"示例展馆","limit":3}`，返回 `{"results":[{"title":"示例展馆","snippet":"已发布的公开说明","url":"https://source.example.invalid/exhibit"}]}`。服务需自行保证来源合法。候选项要有标题、摘要和 HTTPS 原文地址。返回空、格式错误、超时或不相关时视为没有资料，不转投其他搜索引擎。这个契约可以包装自己的检索服务，不需要改 UI 或调度器。

**Brave Search**：改为 `WEBSEARCH_PROVIDER=brave`，`WEBSEARCH_API_URL=https://api.search.brave.com/res/v1/web/search`，填你自己的 Search 订阅 key。使用 [官方 Web Search 接口](https://api-dashboard.search.brave.com/documentation/services/web-search)，GET `q,count`、`X-Subscription-Token`，取 `web.results`。示例服务条款、数据使用范围和价格由你自行核实。用户提问可能转发给所选服务；不要以身份证号、联系电话或未公开商户资料测试。搜索摘要只是候选材料，不能证明退款、价格、权益等条款；对需要核对原文的路径，还要配置对应资料范围，并通过校验。不要只凭“配置了 key”就认为所有房间已开启联网答题。

## 离线核验及其边界

在 `server/` 的开发环境运行 `python -m pytest -q public_tests/test_providers_public.py`。回归在内存中模拟 HTTP 响应，核对请求路径、鉴权、模型/音色、合成结果、克隆状态、搜索、供应商失败及拒绝外呼；不调用收费服务，也不包含语音样本、真实 key 或供应商账号。你的实际模型授权、线上延迟、人声效果、方言质量，以及克隆审核是否通过，需要由你自己的账号小规模验证。
