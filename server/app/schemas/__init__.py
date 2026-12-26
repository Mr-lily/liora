from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------- 鉴权

class LoginRequest(BaseModel):
    phone: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    nickname: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(min_length=12, max_length=128)


# ---------------------------------------------------------------- 音色

class VoiceOut(BaseModel):
    id: int
    name: str
    provider_voice_id: str
    category: str
    is_cloned: bool
    status: str
    group: str = ""
    model: str = ""


class VoiceCloneRequest(BaseModel):
    name: str
    audio_url: str = Field(description="参考音频的公开 URL（5–60 秒清晰人声）")
    provider: str = "volc"


# ---------------------------------------------------------------- 直播间

RemarkText = Annotated[str, Field(max_length=32, pattern=r"^[^\x00-\x1f\x7f]*$")]


class RoomRemark(BaseModel):
    remark: RemarkText


class LiveRoomCreate(BaseModel):
    share_url: str
    remark: RemarkText = ""
    title: str = Field(default="", max_length=64)
    anchor_name: str = Field(default="", max_length=64)


class RoomPreviewIn(BaseModel):
    input: str = Field(min_length=1, max_length=4096)


class RoomPreviewOut(BaseModel):
    room_id: str
    title: str = ""
    anchor_name: str = ""


class LiveRoomOut(BaseModel):
    id: int
    remark: str = ""
    platform: str
    room_id: str
    title: str
    anchor_name: str
    share_url: str = ""


# ---------------------------------------------------------------- 脚本

class ScriptCreate(BaseModel):
    room_id: int | None = None
    role: str = "anchor"
    trigger: str = "always"
    keywords: list[str] = Field(default_factory=list)
    text: str = Field(min_length=1, max_length=300)
    variables: list[str] = Field(default_factory=list)
    priority: int = 0
    enabled: bool = True


class ScriptUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=300)
    keywords: list[str] | None = None
    priority: int | None = None
    enabled: bool | None = None
    role: str | None = None
    trigger: str | None = None


class ScriptOut(ScriptCreate):
    id: int
    created_at: datetime

    model_config = {"from_attributes": True}


class ScriptLocation(BaseModel):
    id: int = Field(gt=0, strict=True)
    room_id: int | None = Field(gt=0, strict=True)


class ScriptMove(BaseModel):
    items: list[ScriptLocation] = Field(min_length=1, max_length=500)
    # 缺字段不能默认为通用。只有显式 null 才能扩大到所有直播间。
    room_id: int | None = Field(gt=0, strict=True)


class ScriptBulkIn(BaseModel):
    """批量操作话术。

    `ids` 是前端当前选中集：只处理这些 id，服务端不按筛选条件重算——
    否则「先筛选再点删除」会变成删掉全部匹配项，用户以为只删了勾选的几条。
    `action` 逐个处理，单条失败不影响其余，结果里逐条回报。
    """

    ids: list[int] = Field(min_length=1, max_length=500)
    action: str = Field(description="enable / disable / delete / trigger / priority / role")
    trigger: str | None = None
    priority: int | None = None
    role: str | None = None


class BulkFailure(BaseModel):
    id: int
    reason: str


class ScriptBulkOut(BaseModel):
    """批量结果：成功数、失败明细、被跳过的 id（不属于当前用户或已不存在）。"""

    ok: int
    action: str
    failed: list[BulkFailure] = Field(default_factory=list)
    missing: list[int] = Field(default_factory=list)


# ---------------------------------------------------------------- 任务

class ScheduleConfig(BaseModel):
    """播报调度参数，服务端下发，客户端执行。"""

    assistant_switch_probability: float = 0.10
    min_same_text_interval_seconds: int = 30
    report_time_interval_seconds: int = 300
    welcome_cooldown_seconds: int = 20
    welcome_min_interval_seconds: float = Field(
        default=8.0,
        ge=0.0,
        le=600.0,
        description=(
            "两段欢迎语之间的最小间隔（全局，不区分昵称）；0 = 关闭。"
            "welcome_cooldown_seconds 是按昵称去重的，直播间人多时每个新观众都能各占一次麦，"
            "实测 40 分钟里欢迎语播了 44 条、占掉 7.8 分钟播报窗口，把答弹幕挤到后面。"
            "这一条管的是「不管谁进来，欢迎语本身别刷得太勤」"
        ),
    )
    like_min_interval_seconds: float = Field(
        default=20.0,
        ge=0.0,
        le=600.0,
        description=(
            "两段点赞话术之间的最小间隔；0 = 关闭。"
            "点赞在真实直播间是持续不断的背景噪声（实测 4 分钟 6 条、40 分钟 2 条但进场更多），"
            "而点赞话术本身没有回答价值，每条占十几秒麦只会把提问往后推"
        ),
    )
    chat_repeat_window_seconds: float = Field(
        default=120.0,
        ge=0.0,
        le=3600.0,
        description=(
            "同一句弹幕在这段时间内重复出现时只答一次；0 = 不去重。"
            "实测真实直播间 25 条 chat 里 19 条是一字不差的商品文案复读，"
            "逐条回答等于把播报窗口全花在念同一句话上"
        ),
    )
    max_queue_size: int = 50
    order_min_interval_seconds: float = Field(
        default=30.0,
        ge=0.0,
        le=3600.0,
        description=(
            "同一个互动口令（扣1 / 扣2）在这段时间内只回应一次；0 = 不节流。"
            "口令是观众按主播的话排队，一次进十几个扣 1 是常态："
            "每条都念一遍等于把同一句话复读十几遍，后面的内容和提问全被挤掉"
        ),
    )
    audio_prefetch_count: int = 3
    main_loop_interval_seconds: float = Field(
        default=1.2,
        ge=0.0,
        le=120.0,
        description=(
            "主循环两条话术之间的静默间隔（从上一句播完开始算）。"
            "原来是 8 秒，本意是「别一口气念不停」，但真人主播讲完一句到起下一句只有 0.5~1.5 秒，"
            "8 秒的停顿听起来像每句之间都断线了一次。"
            "这个间隔现在只作用于整段播报之间；段内是逐句下发、句间走 sentence_gap，不受它影响"
        ),
    )
    sentence_gap_seconds: float = Field(
        default=0.18,
        ge=0.0,
        le=5.0,
        description=(
            "同一段话里，逐句下发时两句之间的换气间隔。"
            "0.18 秒接近真人一句话说完换气的停顿；原来的做法是整段合成，"
            "句与句之间只有 TTS 自己带的静音，且整段念完之前无法插话"
        ),
    )
    segment_join_max_chars: int = Field(
        default=200,
        ge=0,
        le=300,
        description=(
            "主循环把相邻话术拼成一段的目标字数上限；0 = 关闭拼接，回到一句一停。"
            "上限卡 300 是因为客户端实时合成接口 /audio/synthesize 的 text 参数就是 max_length=300，"
            "拼超了会 422，整段播不出来"
        ),
    )
    segment_join_max_scripts: int = Field(
        default=4,
        ge=1,
        le=10,
        description="一段最多拼几条话术；库里主话术平均 23 字，4 条约 90 字，接近一段真人介绍的节奏",
    )
    max_consecutive_skips: int = Field(
        default=100,
        ge=0,
        le=10000,
        description="连续跳过阈值，0 表示不限",
    )
    danmaku_source: Literal["", "manual", "android_manual", "authorized_push"] = Field(
        default="", description="空：继承实例；manual：手动输入；authorized_push：经授权的外部事件",
    )
    danmaku_off_library_seconds: float = Field(
        default=0.0,
        ge=0.0,
        le=600.0,
        description=(
            "问到话术库以外的问题时，多久之内不再用模板句占麦；0 = 关闭（默认）。"
            "默认关闭是为了守住「每条弹幕都要有回应」这条既有契约。"
            "但真实直播间噪声大时值得打开：没接真实大模型时库外问题只会得到"
            "「点个关注，等下细讲」这类模板句，实测 40 分钟播了 75 条、占掉 13.7 分钟播报窗口，"
            "比它回答的信息量贵得多。关掉这段时间内的模板句，弹幕照样落库留痕，"
            "播报窗口让给主循环和真正答得上的问题"
        ),
    )
    danmaku_websearch: bool = Field(
        default=False,
        description=(
            "问到话术库以外的问题时，先当场联网查一次再回答。"
            "原来这类问题直接交给大模型「现编」，碰到「酒店离湖边多远」这种可查的事实，"
            "编出来的就是「观景点视野开阔」式的答非所问。"
            "检索超时/失败一律返回空，不影响播报；关掉即回到纯模型作答。"
        ),
    )


class LiveTaskCreate(BaseModel):
    room_id: int
    name: str = ""
    anchor_voice_id: int | None = None
    assistant_voice_id: int | None = None
    schedule_config: ScheduleConfig = Field(default_factory=ScheduleConfig)
    risk_channel_enabled: bool = False
    industry: str = "通用"


class LiveTaskUpdate(BaseModel):
    name: str | None = None
    anchor_voice_id: int | None = None
    assistant_voice_id: int | None = None
    schedule_config: ScheduleConfig | None = None
    industry: str | None = None


class PlaybackLibrary(BaseModel):
    """room_id 显式为 null 表示只播通用。只在开始时接受选库。"""
    model_config = {"extra": "forbid"}
    room_id: Annotated[int, Field(strict=True, gt=0)] | None
    include_shared: bool = Field(default=False, strict=True)


class LiveTaskOut(BaseModel):
    playback_library: PlaybackLibrary | None = None
    id: int
    room_id: int
    name: str
    status: str
    anchor_voice_id: int | None
    assistant_voice_id: int | None
    schedule_config: ScheduleConfig
    risk_channel_enabled: bool
    industry: str
    created_at: datetime
    started_at: datetime | None
    # PATCH /live/tasks/{id} 的显式回执：生效来源与本次服务端兜底停止的采集代次（未确认/旧服务端为 null）。
    effective_danmaku_source: str | None = None
    collector_stopped_generation: int | None = None

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------- 弹幕

class DanmakuIn(BaseModel):
    msg_id: str = Field(default_factory=lambda: f"local-{uuid.uuid4().hex[:12]}")
    msg_type: str = "chat"
    nickname: str = ""
    content: str = ""
    ts: float = Field(default_factory=time.time, description="Unix 秒")
    meta: dict = Field(default_factory=dict)


class DanmakuBatch(BaseModel):
    items: list[DanmakuIn]


# ---------------------------------------------------------------- AI 话术

class GenerateRequest(BaseModel):
    task_id: int | None = None
    room_id: int | None = None
    industry: str = "通用"
    role: str = "anchor"
    trigger: str = "always"
    context: list[str] = Field(default_factory=list, description="最近 N 条弹幕")
    variables: dict[str, str] = Field(default_factory=dict)
    max_candidates: int = 3


class GenerateResponse(BaseModel):
    candidates: list[str]
    provider: str
    cached: bool = False
    degraded: bool = False


class RewriteRequest(BaseModel):
    template: str
    variables: dict[str, str] = Field(default_factory=dict)


class RewriteResponse(BaseModel):
    text: str
    missing: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- 播报指令

class ServerCommand(BaseModel):
    cmd_id: str
    task_id: int
    type: str  # SPEAK | SKIP | SWITCH_VOICE | REPORT | PAUSE | RESUME | DANMAKU
    payload: dict = Field(default_factory=dict)
    ts: float


class ManualSpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=300)
    role: str = "anchor"


# ---------------------------------------------------------------- 配置

class ClientConfig(BaseModel):
    risk_signature_channel_enabled: bool = False  # compatibility: unsupported in the public distribution
    audio_mode: Literal["mock", "configured"] = "mock"
    ws_heartbeat_seconds: int = 30
    danmaku_batch_window_ms: int
    version: str


class ClientReleaseNote(BaseModel):
    version_code: int
    version_name: str
    published_on: str = ""
    notes: str = ""


class ClientUpdate(BaseModel):
    """手机端「检查更新」的应答。

    清单文件（`data/client/update.json`）缺失、坏掉、或指向的安装包不存在时，
    一律返回 `available=False`——查不到更新绝不能让手机报错卡死。
    """

    available: bool = False
    version_code: int = 0
    version_name: str = ""
    download_url: str = ""
    sha256: str = ""
    size_bytes: int = 0
    notes: str = ""
    force: bool = False
    # Read-only release information. APK availability, integrity and installation stay separate.
    published_on: str = ""
    history: list[ClientReleaseNote] = Field(default_factory=list)


# ---------------------------------------------------------------- 话术导入

class ImportItemPreview(BaseModel):
    text: str
    role: str = "anchor"
    trigger: str = "always"
    keywords: list[str] = Field(default_factory=list)
    priority: int = 0


class ExcludedLine(BaseModel):
    """被判定为非话术的一行：给用户看「为什么没进来」，而不是只给一个数字。"""

    text: str
    reason: str = ""
    verdict: str = ""


class ImportPreviewOut(BaseModel):
    ai_status: str = "rules"
    existing_indices: list[int] = Field(default_factory=list)
    filename: str
    fmt: str
    total_lines: int
    parsed: int
    duplicates_in_file: int
    already_exists: int
    items: list[ImportItemPreview] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # 行级语义过滤的可见结果
    excluded: list[ExcludedLine] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)
    # 版式判定：这份文档被当成什么类型、每个区段切出多少块。
    # 用户在勾选前就能看出「识别对不对」，而不用翻几百行排除原因去猜。
    layout: dict = Field(default_factory=dict)


class ImportCommitRequest(BaseModel):
    items: list[ImportItemPreview] = Field(min_length=1)
    room_id: int | None = None
    default_role: str = "anchor"
    default_trigger: str = "always"


class PruneItem(BaseModel):
    """一条将被清理的旧条目：让用户看清要删什么，而不是只给一个数字。"""

    id: int
    text: str
    reason: str = ""


class PruneOut(BaseModel):
    """重跑导入的结果。dry_run 时只回清单，不删也不建。"""

    dry_run: bool
    total: int
    deleted: int = 0
    created: int = 0
    will_create: int = 0
    items: list[PruneItem] = Field(default_factory=list)


class ImportCommitOut(BaseModel):
    created: int
    skipped_existing: int
    skipped_invalid: int
    created_ids: list[int] = Field(default_factory=list)


# ---------------------------------------------------------------- 客户端异常上报

class ClientErrorIn(BaseModel):
    """前端异常上报。字段全部有默认值：前端出错时不该因为参数不全再抛一次。"""

    kind: str = Field(default="other", max_length=32, description="playback / synth / ws / report / other")
    message: str = Field(default="", max_length=500)
    detail: str = Field(default="", max_length=2000)
    source: str = Field(default="console", max_length=32, description="console / listen / android")
    cmd_id: str = Field(default="", max_length=64)
    terminal_playback_failure: bool = False
    task_id: int | None = None


class ClientErrorOut(BaseModel):
    id: int
    kind: str
    message: str
    source: str
    count: int
    updated_at: str


# ---------------------------------------------------------------- 场次与未答问题

class LiveSessionOut(BaseModel):
    """一场直播的边界与未答问题计数。"""

    id: int
    task_id: int
    started_at: str = ""
    started_at_human: str = ""
    ended_at_human: str = ""
    open: bool = True
    end_reason: str = ""
    unanswered_occurrences: int = 0
    report_path: str = ""


class UnansweredItemOut(BaseModel):
    """一种「没答出来」的问题：出现的次数、首现时间、原始问法都在这里，可直接照它补库。"""

    question: str
    count: int
    first_at: str = ""
    first_at_human: str = ""
    last_at_human: str = ""
    variants: list[str] = Field(default_factory=list)
    nicknames: list[str] = Field(default_factory=list)
    mode: str = "unknown"
    mode_label: str = ""
    concept: str = ""
    spoke: int = 0


class UnansweredReportOut(BaseModel):
    """一场直播的未答问题报告。"""

    session: dict = Field(default_factory=dict)
    totals: dict = Field(default_factory=dict)
    by_mode: list[dict] = Field(default_factory=list)
    items: list[UnansweredItemOut] = Field(default_factory=list)
    markdown: str = ""
