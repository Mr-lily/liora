from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlmodel import JSON, Column, Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ 枚举

class TaskStatus(str, enum.Enum):
    IDLE = "idle"          # 已创建未启动
    RUNNING = "running"    # 直播中
    PAUSED = "paused"      # 暂停播报
    STOPPED = "stopped"    # 已停止


class Role(str, enum.Enum):
    ANCHOR = "anchor"          # 主播
    ASSISTANT = "assistant"    # 助播


class TriggerType(str, enum.Enum):
    ALWAYS = "always"            # 主循环脚本
    OPENING = "opening"          # 开场白：只在任务「启动」时播一次，不参与轮播与弹幕应答
    KEYWORD = "keyword"          # 弹幕关键词命中
    WELCOME = "welcome"          # 进入直播间
    FOLLOW = "follow"            # 关注主播
    LIKE = "like"                # 点赞
    GIFT = "gift"                # 礼物
    REPORT_TIME = "report_time"  # 报时
    MANUAL = "manual"            # 悬浮窗手动触发
    ORDER = "order"              # 互动口令（弹幕扣 1 / 扣 2 这类对号入座）


class DanmakuType(str, enum.Enum):
    CHAT = "chat"
    MEMBER = "member"
    LIKE = "like"
    GIFT = "gift"
    ROOM_STATS = "room_stats"


# ------------------------------------------------------------------ 表

class User(SQLModel, table=True):
    __tablename__ = "users"
    id: int | None = Field(default=None, primary_key=True)
    phone: str = Field(index=True, unique=True)
    password_salt: str
    password_hash: str
    nickname: str = ""
    is_active: bool = True
    created_at: datetime = Field(default_factory=utcnow)


class Voice(SQLModel, table=True):
    """音色：平台预置或用户克隆。"""

    __tablename__ = "voices"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    name: str
    provider_voice_id: str = ""   # 云 TTS 厂商侧的音色 ID
    category: str = "classic"     # classic | premium
    is_cloned: bool = False
    status: str = "ready"          # pending | ready | failed
    created_at: datetime = Field(default_factory=utcnow)


class LiveRoom(SQLModel, table=True):
    __tablename__ = "live_rooms"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    platform: str = "douyin"
    room_id: str = Field(index=True)
    share_url: str = ""
    title: str = ""
    anchor_name: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class Script(SQLModel, table=True):
    """话术脚本：主循环脚本与插话脚本共用一张表，用 trigger 区分。"""

    __tablename__ = "scripts"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    room_id: int | None = Field(default=None, foreign_key="live_rooms.id")
    role: str = Field(default=Role.ANCHOR.value)       # anchor | assistant
    trigger: str = Field(default=TriggerType.ALWAYS.value)
    keywords: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    text: str
    variables: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    priority: int = 0
    enabled: bool = True
    created_at: datetime = Field(default_factory=utcnow)


class SpokenRevision(SQLModel, table=True):
    """每条话术仅保留最近一次口语化操作。原句只用于本人恢复，不发给模型。"""

    __tablename__ = "spoken_revisions"
    script_id: int = Field(primary_key=True, foreign_key="scripts.id")
    user_id: int = Field(index=True)
    original: str = ""
    applied_version: str = ""
    scene: str
    choice: str
    revised_at: datetime = Field(default_factory=utcnow)


class LiveTask(SQLModel, table=True):
    __tablename__ = "live_tasks"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    room_id: int = Field(foreign_key="live_rooms.id")
    name: str = ""
    status: str = Field(default=TaskStatus.IDLE.value, index=True)
    anchor_voice_id: int | None = Field(default=None, foreign_key="voices.id")
    assistant_voice_id: int | None = Field(default=None, foreign_key="voices.id")
    # 调度参数（JSON，覆盖服务端默认）
    schedule_config: dict = Field(default_factory=dict, sa_column=Column(JSON))
    # 历史兼容字段；公开版固定为 false，不提供该接入方式
    risk_channel_enabled: bool = False
    # 话术行业（决定 AI 生成与降级话术库），默认通用
    industry: str = "通用"
    created_at: datetime = Field(default_factory=utcnow)
    started_at: datetime | None = None
    stopped_at: datetime | None = None


class AudioItem(SQLModel, table=True):
    __tablename__ = "audio_items"
    id: int | None = Field(default=None, primary_key=True)
    script_id: int = Field(foreign_key="scripts.id", index=True)
    voice_id: int = Field(foreign_key="voices.id")
    text: str
    url: str
    duration_ms: int = 0
    sha256: str = ""
    # 生成这份音频的「厂商|模型|音色|格式|采样率」指纹。
    # 换 TTS 或改音色后旧文件必须失效，否则会继续播上一家厂商的音频
    # （edge 是 24kHz/48kbps、百炼是 48kHz/256kbps，听感差异明显），
    # 而且用户会以为「已经换过了」。空串表示改造前的老记录，一律视为过期。
    synth_sig: str = Field(default="", index=True)
    created_at: datetime = Field(default_factory=utcnow)


class DanmakuEvent(SQLModel, table=True):
    """弹幕原始事件（去重后落库，用于上下文窗口与审计）。"""

    __tablename__ = "danmaku_events"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    room_id: int = Field(index=True)
    task_id: int | None = Field(default=None, index=True)
    msg_id: str = Field(index=True)
    msg_type: str = DanmakuType.CHAT.value
    nickname: str = ""
    content: str = ""
    meta: dict = Field(default_factory=dict, sa_column=Column(JSON))
    ts: datetime = Field(default_factory=utcnow)


class BroadcastLog(SQLModel, table=True):
    """播报审计：谁在什么时候触发了哪条脚本。"""

    __tablename__ = "broadcast_logs"
    id: int | None = Field(default=None, primary_key=True)
    task_id: int = Field(index=True)
    script_id: int | None = None
    role: str = Role.ANCHOR.value
    trigger: str = TriggerType.ALWAYS.value
    final_text: str = ""
    audio_url: str = ""
    latency_ms: int = 0
    played: bool = False       # 客户端是否回报已播放
    # 这条播报是回答哪条弹幕的（观众昵称）。空串=主循环/噪声类播报。
    # 有了它，「弹幕到达→被回答」的延迟可以直接按昵称+时间配对统计，
    # 不用再靠「回答文本里是否复述了问题」去猜——LLM 按要求不复述问题后那种猜法就失效了。
    answer_to: str = ""
    played_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


class AppSetting(SQLModel, table=True):
    """运行时可改的全局设置（键值对）。

    为什么要有它：`.env` 里的 `TTS_VOICE` 只能在启动时读，
    换音色得改文件 + 重启服务，而音色是日常最常调的一项。
    这里存覆盖值，`TTSVoice` 优先取它，前端下拉框直接改，立即生效。
    """

    __tablename__ = "app_settings"
    key: str = Field(primary_key=True)
    value: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


class ClientError(SQLModel, table=True):
    """前端异常上报。

    控制台与伴听页的失败（合成 503、播放报错、WS 断开、回报失败）原先只进浏览器
    控制台，服务端一无所知。这里落库，使「为什么没播出来」可以事后查，而不是靠
    现场盯屏幕。客户端侧故障与观众侧故障分开记录：本表只代表客户端自己报的错。
    """

    __tablename__ = "client_errors"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    task_id: int | None = Field(default=None, index=True)
    kind: str = Field(default="", index=True)   # playback / synth / ws / report / other
    message: str = ""
    detail: str = ""                            # 截断后的堆栈或上下文
    source: str = ""                            # console / listen / android
    cmd_id: str = ""
    ua: str = ""
    count: int = 1                              # 相同指纹的次数
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class LiveSession(SQLModel, table=True):
    """一场直播。开播建一条、下播收一条，未答问题挂在它下面。

    为什么单独建表而不用 `live_tasks.started_at/stopped_at`：
    那两个字段只保留「最后一次」起止，第二场开始就把第一场的痕迹覆盖掉。
    要按场次汇总未答问题，就必须每场一个可寻址的 id。
    """

    __tablename__ = "live_sessions"
    id: int | None = Field(default=None, primary_key=True)
    task_id: int = Field(index=True)
    user_id: int = Field(index=True, default=0)
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None
    # stopped（用户点停止） / collector_stopped（下播） / auto_stopped（连续跳过达上限）
    # / interrupted（服务重启后开播时收掉的悬空场次）
    end_reason: str = ""
    report_path: str = ""


class UnansweredQuestion(SQLModel, table=True):
    """一条「没答出来」的弹幕问题。

    每次出现都落一行（append-only），不在写入时合并计数：
    报告要的次数/首现时间/原始问法，聚合时都能算出来；而合并写入会把
    「第几次、什么时候、原文到底怎么问的」丢掉，事后没法复查。
    """

    __tablename__ = "unanswered_questions"
    id: int | None = Field(default=None, primary_key=True)
    session_id: int = Field(index=True)
    task_id: int = Field(index=True)
    user_id: int = Field(index=True, default=0)
    question: str = ""      # 原始问法，报告直接照它补库
    normalized: str = Field(default="", index=True)  # 去标点/称呼后的归并键
    nickname: str = ""
    # property_unknown / no_facts / template / silent / unknown
    mode: str = Field(default="unknown", index=True)
    # 这一条有没有真的占麦播出去。被频控拦下时为 False
    spoke: bool = False
    concept: str = ""       # 落在话术库哪个领域概念上，用于建议关键词
    ts: datetime = Field(default_factory=utcnow, index=True)


# ------------------------------------------------------------------ Word 导入 V2（C4）
# 追加式引入：四张新表靠 create_all 自建，不改既有表结构。
from .word_import import (  # noqa: E402,F401
    ITEM_BLOCKED,
    ITEM_COMMITTABLE,
    ITEM_COMMITTED,
    ITEM_PENDING,
    ORIGIN_MANUAL,
    ORIGIN_WORD,
    FACT_CONFLICT,
    FACT_CONFIRMED,
    FACT_EXTRACTED,
    FACT_REJECTED,
    STAGE_COMMITTABLE,
    STAGE_DRAFTING,
    STAGE_PARSING,
    STAGE_QUEUED,
    STAGE_REVIEW,
    STATUS_ACTIVE,
    STATUS_BUDGET_EXHAUSTED,
    STATUS_CANCELED,
    STATUS_COMMITTED,
    STATUS_EXPIRED,
    STATUS_FAILED,
    WordImportFact,
    WordImportItem,
    WordImportJob,
    WordImportSource,
)
