from __future__ import annotations

import logging
import os
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent

_LOG = logging.getLogger("ailive.config")

# 默认弱口令/弱密钥清单：命中即视为未配置，必须自动替换或强制改掉
_WEAK_JWT_SECRETS = {"", "change-me-in-production", "change-me", "test", "secret"}
_WEAK_ADMIN_PASSWORDS = {"", "admin123456", "123456", "password"}


class Settings(BaseSettings):
    """运行配置，全部来自环境变量 / .env，密钥不进代码库。"""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Liora"
    version: str = "0.4.7"
    debug: bool = False

    # ---- 服务监听 ----
    host: str = "127.0.0.1"
    port: int = 8000
    public_base_url: str = "http://127.0.0.1:8000"
    # 受信反向代理的实际连接 IP，逗号分隔；空表示完全忽略 X-Forwarded-For
    trusted_proxies: str = ""

    # ---- 数据库：此版本以 SQLite 为受测数据库；单进程多账户 ----
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'ailive.db'}"
    db_echo: bool = False

    # ---- Redis（可选；未配置时退化为进程内有界队列与内存限流） ----
    redis_url: str | None = None

    # ---- 鉴权 ----
    # 留空时会生成一次性随机密钥并写入 data/.jwt_secret，避免使用已知默认密钥
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 24 * 7
    # 允许跨域访问控制台的来源，逗号分隔；空表示只允许同源
    cors_allow_origins: str = ""

    # Input is manual unless an operator connects an authorized event adapter.
    danmaku_source: str = "manual"
    local_place_names: str = ""
    word_import_v2_allowed_user_ids: str = ""
    word_import_v2_test_room_ids: str = ""

    # ---- 大模型网关（OpenAI 兼容协议） ----
    llm_provider: str = "mock"  # mock | openai-compatible
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 8.0
    llm_max_tokens: int = 512

    # Speech and language clients are offline unless an operator opts in.
    platform_provider: str = "local"
    tts_provider: str = "mock"
    tts_fallback_provider: str = "none"
    tts_audio_hosts: str = ""
    tts_base_url: str = ""
    tts_api_key: str = ""
    tts_model: str = "qwen-audio-3.1-tts-plus"
    tts_voice: str = "longanqian_v3.1"
    tts_format: str = "mp3"
    tts_timeout_seconds: float = 20.0

    # ---- 云端 TTS 参数（qwen / minimax 共用，各家按自己的语义解释） ----
    tts_minimax_group_id: str = ""  # MiniMax 专用；可选，部分账号需要 GroupId 查询参数
    tts_speed: float = 1.0  # 语速倍数
    tts_volume: float = 1.0  # 音量倍数；百炼会映射成 0-100 的整数
    tts_pitch: float = 1.0  # 音调；百炼是 0.5-2.0 的倍数，1.0 为原调
    tts_emotion: str = ""  # MiniMax 专用；如 happy / sad
    tts_instruction: str = ""  # 百炼专用；自然语言指令控制情绪/语气/角色
    # 齿音抑制：Qwen 合成产物在 8-11.5kHz 有窄带嘶声（实测峰值 9820Hz、
    # -6dB 带宽 8460-11240Hz），手机物理回采并经直播端高增益放大后听成"滋滋"。
    # 中心频率取 9000Hz：早先按"6-10kHz 气声"取的 6500Hz 中心只压到 8-11.5k 的
    # 2.2dB（实测），对真正的噪声带基本无效。
    # 用 ffmpeg 后处理压这一段，0.1 秒/句，可关（设为 false 完全不做后处理）。
    tts_deess: bool = True
    tts_deess_freq: int = 9000      # 中心频率 Hz；实测噪声带 8-11.5k
    tts_deess_gain_db: float = -9.0  # 该频段衰减量；实测噪声降 8.4dB、0-3k 只动 0.1-0.5dB
    tts_deess_q: float = 1.4         # 带宽（越小越宽）；1.4 覆盖 8-11.5k 而不伤 1-3k
    tts_highpass_hz: int = 70        # 去次声与直流
    # 开头气声前导裁切：Qwen 在说话前先"吸/哈"一口气（6-10kHz 窄带气声，
    # 实测 24/24 条合成文件都有），单独听不明显，手机物理回采后观众听到
    # 的第一声就是它——听感上就是"播报一开始就有滋"。这是文件本身带的，
    # 不是采集链路混进的系统音，只能从合成产物上裁掉。
    tts_lead_trim: bool = True
    tts_lead_trim_db: float = -32.0  # silenceremove 起点阈值；气声约 -52dB、语音约 -20dB，-32 居中
    tts_sample_rate: int = 48000  # 高采样率给客户端重采样留余量，降低播放端失真
    tts_bitrate: int = 128000  # 仅用于估算时长；百炼实际输出约 160kbps
    tts_audio_format: str = "mp3"

    # ---- edge-tts 韵律参数（带货场景默认：语速偏快、音调略高、音量略响） ----
    tts_edge_rate: str = "+25%"
    tts_edge_pitch: str = "+0Hz"
    tts_edge_volume: str = "+0%"
    audio_public_base_url: str = ""

    # ---- 播报调度默认参数（可被任务级配置覆盖） ----
    default_assistant_switch_probability: float = 0.10
    default_min_same_text_interval_seconds: int = 30
    default_danmaku_batch_window_ms: int = 800   # 空闲时主循环的最大等待（有弹幕会立刻唤醒）
    # 弹幕先查话术库的分数门槛（0~1）：越高越保守，宁可交给实时合成也不答偏
    # Ship dark: no room opts in just because an instance-level switch is enabled.
    danmaku_grounded_rollout: str = "[]"  # operator-owned paired room grants, not a public API
    danmaku_grounded_answers: bool = False
    danmaku_grounded_public: bool = False
    # Extra capped model call only for a wholly witnessed but nonliteral local question.
    danmaku_grounded_intent: bool = False
    danmaku_library_min_score: float = 0.45
    # 下发前是否后台预热实时合成：让服务端合成与 WS 下发/客户端请求并行，而不是串行
    danmaku_warm_synthesize: bool = True
    # 弹幕并行准备超时（秒）：超限不无限阻塞主循环，降级或让路
    danmaku_prepare_timeout_seconds: float = 4.0
    # FAQ 音频预热（仅对已审核稳定的非变量关键词 FAQ 生效，限并发与预算）
    danmaku_faq_prewarm_enabled: bool = False  # 批量预合成可能产生费用，只在显式开启后运行
    danmaku_faq_prewarm_concurrency: int = 2
    danmaku_faq_prewarm_limit: int = 30
    # 相同文本成功回答后的最大去重窗口上限（秒）：90 秒后重问必须可正常进入
    danmaku_reask_allow_seconds: float = 90.0
    danmaku_semantic_merge: bool = True  # 仅已配置的真实问答模型，失败保留原问题
    # 话术库检索空手而归时，是否当场联网查一下事实再交给大模型。
    # 入库的话术只覆盖「价格/库存/发货」这类带货概念，观众问「酒店离湖边多远」
    # 这种场地事实时检索必然失配，没有它就只能拿模板句糊过去。
    danmaku_websearch: bool = False
    # 检索提供方：ddg（DuckDuckGo，无需 key）| none（关闭）
    websearch_provider: str = "none"
    websearch_api_url: str = ""
    websearch_api_key: str = ""
    # 每次检索取几条事实喂给大模型；多了 token 贵且噪声大
    websearch_max_results: int = 3

    # ---- 限流 ----
    # 每分钟每「客户端 IP + 读/写分组」的请求上限；<=0 关闭限流
    # 控制台自己每 5 秒轮询 stats + playback/summary（2 个读），日志页每 10 秒 2 个读；
    # 开两三个标签页再叠上人工操作，120/分会被自己打满并开始回 429 —— 那不是防刷，
    # 是把正常操作挡在外面。默认放到 600，真实刷接口的脚本照样会被挡。
    rate_limit_per_minute: int = 600
    # 写请求默认吃 2 个配额（一次写往往引发多次读），单独可调
    rate_limit_write_cost: int = 2

    # ---- 登录失败节流：窗口内失败达到阈值后锁定，防内部弱口令被爆破 ----
    login_max_failures: int = 5
    login_lockout_seconds: int = 300

    # ---- 播报健康告警阈值（只做判定，不做外部通知） ----
    # 本地播放完成率低于此值且下发数 >= 10 时告警
    alert_completion_rate_min: float = 0.8
    # 超过 N 条下发在 45 秒后仍无回报时告警
    alert_stale_pending_max: int = 5
    # 窗口内客户端异常累计达到此值告警
    alert_client_error_max: int = 5
    # 预合成覆盖率低于此值（且话术 >= 5 条）时告警
    alert_prefetch_rate_min: float = 0.8
    # 数据目录所在磁盘剩余空间低于此值（GB）时告警
    alert_disk_free_gb_min: float = 2.0
    # 弹幕采集「连上了却一帧都收不到」连续多少个会话就告警。
    # 单次首帧超时可能只是网络抖动，连续 3 次基本就是平台侧改了接入方式/加了风控。
    alert_danmaku_starved_max: int = 3
    # 连接建立后多久还没收到第一帧就算这次会话失败（秒）
    danmaku_first_frame_timeout: float = 45.0

    # ---- 管理员初始账号（首次启动写入；只在空库启用；绝不打印口令） ----
    bootstrap_admin_phone: str = ""
    bootstrap_admin_password: str = ""

    # ---- 数据目录：默认 <源码根>/data；部署时可指向挂载卷以持久化音频与 SQLite ----
    # 显式设了 DATA_ROOT 却忘了改 DATABASE_URL 时，数据库仍写在源码树里的旧库，
    # 表现为「换了数据目录，任务和话术全不见了」。这两项要么一起改，要么都别改。
    data_root: str = ""

    # ---- Word 话术导入 V2（一期默认全关；环境变量同名大写） ----
    # 新向导总开关：关闭时 POST /jobs 直接 403，已存在任务的 commit / regenerate /
    # facts PATCH 也一律 403（不能只藏客户端入口）；已入库条目不自动删。
    word_import_v2_enabled: bool = False
    # 可选离线抽取/起草（付费）：本轮不实现任何真实模型调用，只做预算记账与可注入
    # 假调用方；关闭时调用次数必须为 0、费用 ￥0.00。
    word_import_v2_paid_enabled: bool = False
    # FAQ 导出：一期只出审核稿，不导出、不入库。
    word_import_v2_faq_export_enabled: bool = False

    @model_validator(mode="after")
    def normalize_self_hosted(self):
        if self.data_root.strip() and "database_url" not in self.model_fields_set:
            self.database_url = "sqlite:///" + (Path(self.data_root).resolve() / "ailive.db").as_posix()
        if self.danmaku_source not in ("manual", "authorized_push"):
            raise ValueError("DANMAKU_SOURCE must be manual or authorized_push")
        return self

    def database_url_hint(self) -> str:
        """DATA_ROOT 与 DATABASE_URL 不一致时给出的可操作提示；一致返回空串。"""
        if not self.data_root.strip():
            return ""
        if not self.database_url.startswith("sqlite"):
            return ""
        # sqlite:///<绝对路径> 取最后一段做比对，避免 Windows 盘符冒号干扰
        db_path = self.database_url.split("sqlite:///", 1)[-1].replace("\\", "/").rstrip("/")
        expected = (self.data_dir / "ailive.db").as_posix()
        if db_path.endswith(expected) or expected.endswith(db_path):
            return ""
        return (
            f"DATA_ROOT={self.data_dir.as_posix()} 但 DATABASE_URL 仍指向 {db_path}；"
            f"建议同时设置 DATABASE_URL=sqlite:///{expected}，否则数据库不在数据目录里，备份与迁移会漏掉它。"
        )

    @property
    def data_dir(self) -> Path:
        p = Path(self.data_root) if self.data_root else (BASE_DIR / "data")
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def audio_dir(self) -> Path:
        p = self.data_dir / "audio"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def client_dir(self) -> Path:
        """手机端安装包与更新清单目录（`data/client`）。

        APK 走 `/static/client/<文件名>` 静态挂载，清单是同目录下的 `update.json`。
        放在数据目录里而不是源码里：出包是运维动作，不该进 git。
        """
        p = self.data_dir / "client"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _secret_file(self) -> Path:
        return self.data_dir / ".jwt_secret"

    def resolved_jwt_secret(self) -> str:
        """取可用的 JWT 密钥：显式配置优先；否则读/生成持久随机密钥，杜绝默认弱密钥。"""
        raw = (self.jwt_secret or "").strip()
        if raw and raw not in _WEAK_JWT_SECRETS and len(raw) >= 32:
            return raw
        path = self._secret_file()
        if path.exists():
            stored = path.read_text(encoding="utf-8").strip()
            if len(stored) >= 32:
                return stored
        generated = secrets.token_urlsafe(48)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                out.write(generated)
        except FileExistsError:
            stored = path.read_text(encoding="utf-8").strip()
            if len(stored) < 32:
                raise RuntimeError("JWT key file is incomplete; stop the service and restore it")
            return stored
        except OSError as exc:
            raise RuntimeError("Cannot persist JWT secret in DATA_ROOT") from exc
        _LOG.info("已生成随机 JWT 密钥并写入 %s", path)
        return generated

    def validated_admin_password(self) -> str:
        raw = self.bootstrap_admin_password or ""
        if raw in _WEAK_ADMIN_PASSWORDS or not 12 <= len(raw) <= 128:
            raise RuntimeError("首次启动需要自设至少 12 位口令；在 server 目录运行 python manage.py init")
        return raw

    def cors_origins(self) -> list[str]:
        return [o.strip() for o in (self.cors_allow_origins or "").split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def jwt_signing_secret() -> str:
    """进程内稳定的签名密钥（读盘一次后缓存）。"""
    return get_settings().resolved_jwt_secret()
