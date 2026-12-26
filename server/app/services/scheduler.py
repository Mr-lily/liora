"""任务调度引擎：主循环脚本 + 插话脚本 + 助播切换 + 报时 + 频控，决策结果通过 CommandHub 下发。"""

from __future__ import annotations

from .media_url import media_url

import asyncio
import hashlib
import logging
import random
import re
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlmodel import Session, select

from ..core.config import Settings
from ..db.session import engine
from ..models import BroadcastLog, DanmakuEvent, LiveRoom, LiveTask, Role, Script, TriggerType, Voice
from ..schemas import ScheduleConfig
from .room_boundary import script_rooms
from . import compound_qa, library, live_qa
from .cohost_lane import CohostLane, Turn
from .grounded_answer import GroundedAnswers
from . import unanswered
from .tts import audio_revision, audio_stamp
from .voice_catalog import instance_default
from .commands import CommandHub, DanmakuBuffer
from .danmaku_trace import DanmakuTracer, make_trace_id
from .douyin_collector import AuthorizedEventReceiver
from .llm import LLMGateway, filter_banned
from .platform_capabilities import LocalPlatformCapabilities, PlatformCapabilities
from .sentence_split import split_sentences
from .websearch import clear_answer, format_facts, is_property_question

log = logging.getLogger("ailive.scheduler")


_PENDING_REPLY_LIMIT = 32
_PENDING_REPLY_TTL_SECONDS = 30.0
_WELCOME_MAX_AGE_SECONDS = 12.0


class _SpeechDeferred(Exception):
    """进发送锁前直播状态已改变，保留待答而不是抢麦。"""


@dataclass(frozen=True)
class _PendingDanmakuReply:
    nickname: str
    text: str
    session_id: int
    deadline: float
    uid: str = ""
    trace_id: str = ""
    msg_id: str = ""
    capture_scope: tuple | None = None


@dataclass
class _PreparedReply:
    trace_id: str
    nickname: str
    question: str
    session_id: int
    prep_generation: int
    reply: str
    script_id: int | None = None
    role: str = ""
    audio_url: str | None = None
    source: str = ""
    kind: str = ""
    mode: str = ""
    ready_at: float = 0.0
    timed_out: bool = False
    dedup_key: str = ""
    audio_revision: str = ""

    def current_audio(self) -> str | None:
        if not self.audio_url or not self.audio_revision:
            return None
        from .deps import get_tts
        return self.audio_url if self.audio_revision == audio_revision(get_tts()) else None


@dataclass
class TaskRuntime:
    task_id: int
    cfg: ScheduleConfig
    industry: str = "通用"
    anchor_scripts: list[Script] = field(default_factory=list)
    assistant_scripts: list[Script] = field(default_factory=list)
    opening_scripts: list[Script] = field(default_factory=list)   # 开场白：启动后第一条，播完不再播
    interrupt_scripts: dict[str, list[Script]] = field(default_factory=dict)   # trigger -> scripts
    # 开场白进度：pending=True 表示「启动后还没播完开场白」，主循环里它优先于弹幕与主脚本。
    # start() 走 _build_runtime 重建 runtime 时自然回到 True（=停止后再启动重播）；
    # pause/resume 与 reload 都必须把它原样带过去，否则会出现「暂停恢复又播一遍开场白」。
    waiting_for_live: bool = False
    waiting_live_room: str = ""
    opening_pending: bool = True
    opening_cursor: int = 0
    cursor_anchor: int = 0
    cursor_assistant: int = 0
    current_role: str = Role.ANCHOR.value
    last_report_time: float = 0.0
    last_welcome: dict[str, float] = field(default_factory=dict)  # nickname -> ts
    expired_welcomes: int = 0
    coalesced_welcomes: int = 0
    last_noise: dict[str, float] = field(default_factory=dict)    # trigger -> 上次播这类噪声的时刻
    recent_chat: dict[str, float] = field(default_factory=dict)   # 文本前40字 -> 上次成功处理时刻
    recent_chat_outcome: dict[str, str] = field(default_factory=dict)  # key -> answered|fallback
    cmd_dedup_key: dict[str, tuple[str, float]] = field(default_factory=dict)  # cmd_id -> (key, ts)
    cmd_text_reservations: dict[str, tuple[str, tuple[float, float | None]]] = field(default_factory=dict)
    cmd_trace_id: dict[str, str] = field(default_factory=dict)    # cmd_id -> 匿名 trace_id
    # 口令值 -> 上次回应该口令的时刻。主播喊一句「扣 1」，一次进十几个「1」是常态，
    # 靠 recent_chat 拦不住（键是文本本身，每个人打的一模一样，但它拦的是「同一句」），
    # 且口令本就不走提问那条路，需要自己的节流表。
    last_order: dict[str, float] = field(default_factory=dict)
    pending_replies: deque[_PendingDanmakuReply] = field(default_factory=deque)
    conversation: live_qa.Conversation = field(default_factory=live_qa.Conversation)
    semantic_due: bool = False
    resume_piece: bool = False
    reply_queue_drops: dict[str, int] = field(default_factory=dict)
    grounded_fallbacks: dict[tuple[int,str],float] = field(default_factory=dict)
    pending_knowledge: int = 0
    prep_generation: int = 0
    cohost: CohostLane = field(default_factory=CohostLane, repr=False)
    prep_tasks: dict[str, asyncio.Task] = field(default_factory=dict, repr=False)
    prepared_replies: dict[str, _PreparedReply] = field(default_factory=dict, repr=False)
    prep_timeout_drops: int = 0
    faq_audio_cache: dict[str, str] = field(default_factory=dict, repr=False)
    faq_prewarm_stats: dict[str, int] = field(default_factory=lambda: {"queued": 0, "hit": 0, "synthesized": 0, "failed": 0, "skipped": 0})
    faq_prewarm_task: asyncio.Task | None = field(default=None, repr=False)
    faq_prewarm_attempts: set[str] = field(default_factory=set, repr=False)
    room_id: int | None = None
    last_fallback_cmd_id: str = ""
    last_off_library_at: float = 0.0  # 上一次为「库外问题」播模板句的时刻
    last_speak_time: float = 0.0
    busy_until: float = 0.0      # 预计播完的时刻；这之前不下发新的一句，避免互相打断
    current_cmd_id: str | None = None  # 只有此指令的首次完成回报可以收掉占麦
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    paused: bool = False
    anchor_voice_id: int = 0
    assistant_voice_id: int = 0
    audio_items: dict[tuple[int, int], object] = field(default_factory=dict)  # (script_id, voice_id) -> AudioItem
    audio_dir: object = None       # 预合成音频目录，用于校验文件是否还在
    loop_task: asyncio.Task | None = None
    report_task: asyncio.Task | None = None
    consecutive_skips: int = 0   # 连续被跳过的次数；播完一条即清零
    auto_stopped_reason: str = ""  # 因连续跳过达上限而自动停止时的原因，供 /stats 与日志展示
    woke_by_danmaku: bool = False   # 本轮是否由弹幕唤醒（用于主脚本让位）
    answered_from_library: int = 0  # 命中话术库直接播的次数
    answered_realtime: int = 0      # 真模型回复成功下发的次数
    answered_partial: int = 0  # A grounded part plus an explicit unknown, not a complete answer.
    spoken_fallback: int = 0        # 诚实兜底成功下发（不等于答出事实）
    answered_from_web: int = 0      # 库外问题里联网查到事实的次数
    segment_scripts: list[Script] = field(default_factory=list)  # 当前段已拼入的话术，供日志/占麦追溯
    segment_text: str = ""                                        # 当前段拼好的文本（未渲染变量前）
    speak_sentences: list[str] = field(default_factory=list)  # 本段待播的句子队列
    speak_offset: int = 0                                     # 已发出到第几句
    speak_role: str = ""                                      # 本段角色（逐句共用）
    next_piece_warm: asyncio.Task | None = field(default=None, repr=False)
    last_main_deadline_attempted: float = 0.0
    # 逐句下发的句间停顿：真人换气约 0.15~0.35 秒，超过 0.8 秒就听得出「一段一段分开念」。
    sentence_gap: float = 0.0
    # 当前所在场次（live_sessions.id）。未答问题记在它下面，下播时按它出报告。
    # 0 表示这场还没建场次（只点了「启动」播话术、没点「开播」连直播间）。
    session_id: int = 0
    unanswerable: int = 0   # 本场「没答出来」的累计条数，看板上显示
    user_id: int = 0        # 任务归属；未答问题落库时带上，归属校验才成立


class _SegmentScript:
    """一段拼好的播报文本，长得像 Script 但没有对应库记录。

    为什么要它：`_speak_script` 只用到 `id / role / trigger / text` 四个字段，
    而拼出来的段落库里没有记录，`script_id` 必须为 None —— 否则下游会拿首条的 id
    去 `_prefetched_url_for` 查预合成音频，`item.text != text` 恒不成立，
    查出来的永远是 None。置空后语义是明确的「这一段没有预合成」，走实时合成。

    不用 dataclass：Script 是 SQLModel，测试里到处用 `type("S", (), {...})()`
    造假对象，这里保持同样的鸭子类型，避免为了一个只读视图引入新依赖。
    """

    __slots__ = ("id", "role", "trigger", "text", "keywords", "priority", "variables")

    def __init__(self, base, text: str):
        self.id = None                      # 无库记录，禁止用于查预合成音频
        self.role = getattr(base, "role", Role.ANCHOR.value)
        self.trigger = getattr(base, "trigger", TriggerType.ALWAYS.value)
        self.text = text
        self.keywords = []
        self.priority = getattr(base, "priority", 0)
        self.variables = {}


def estimate_speak_seconds(text: str, network_allowance: float = 2.5) -> float:
    """估一句话的播报时长，用于「说完再说下一句」的占麦判断。

    系数不是拟合出来的原始值，是拟合值往上抬了一档（见下方注释）；
    早期用「字数 / 5.4 + 1.5」，对 200 字以上的长话术估短近一半，
    服务端提前下发就把客户端队列撑爆（超过 20s 的项被当陈旧项丢弃、不回报）。

    network_allowance 是「联网合成 + 网络往返」的余量：预合成没命中的话术要实时
    合成，只算播放时长会让服务端以为已经播完。默认 2.5 秒（1.0 起播 + 1.5 合成）；
    逐句下发时每一句都是现成音频或已预热，这个余量按句累加就变成了句与句之间的
    空等，所以那条路径传 0。
    """
    if not text:
        return 0.0
    chars = len(re.sub(r"\s+", "", text))
    return 0.19 * chars + 0.6 + network_allowance


# 弹幕「谁值得占麦」的权重，数字小的先处理。
# 观众提问必须最先回答，其次是关注/礼物（有互动意愿），进场欢迎次之，
# 点赞是最廉价的噪声——真实直播间里点赞和进场会刷到几百条，
# 让它们排在提问前面，提问就永远等不到播报窗口。
_DANMAKU_WEIGHT = {
    "chat": 0,
    "follow": 1,
    "gift": 1,
    "member": 2,
    "like": 3,
}


def _danmaku_weight(item: dict) -> int:
    """给一条弹幕排优先级；未知类型排在点赞之前，避免新类型被无限饿死。"""
    return _DANMAKU_WEIGHT.get(str(item.get("msg_type") or ""), 2)


def _welcome_received_at(item: dict, now: float) -> float | None:
    ts = item.get("ts")
    if item.get("msg_type") == "member" and type(ts) in (float, int) and 0 < ts <= now + 1.0:
        return float(ts)
    return None


def _short_welcome(nickname: str) -> str:
    clean = " ".join("".join(c for c in str(nickname or "") if c.isprintable()).split())[:16]
    return f"欢迎{clean}来到直播间。" if clean and filter_banned([clean]) else "欢迎来到直播间。"


_OPERATOR_NICK_HINTS = ("客服", "助理", "官方", "店长", "小助手")
_HOST_MENTION_PREFIXES = ("@主播", "@客服", "@店长", "@助播", "@直播间", "@小助手")
_SHORT_INQUIRY_RE = re.compile(
    r"(?:停车|车位|补差|加价|链接|小黄车|开业|开张|装修|翻新|地址|位置|交通|"
    r"早餐|早饭|退房|入住|押金|发票|宠物|加床|退款|退改|改期|预约|核销|"
    r"发货|包邮|运费|库存|有货|尺码|价格|价钱|门票|儿童|小孩|老人|周末|节假日|周中|工作日)"
)
_AT_PREFIX_RE = re.compile(r"^@\S+\s*")
# 强疑问词：出现即视为在问事，优先级高于寒暄判断。
# 「早餐送葱油饼吗」靠「吗」、「有没有保水剂」靠「有没有」命中，
# 而「太优惠了」这种夸一句的虽然含「优惠」，但不含强疑问词，会被后面的寒暄判断拦下。
_STRONG_QUESTION_HINTS = (
    "吗", "呢", "么", "怎么", "怎样", "多少", "几", "哪", "什么", "啥", "谁", "为什么",
    "能不能", "可不可以", "有没有", "是不是", "会不会", "要不要", "行不行", "好不好",
    "请问", "问下", "想问", "求助", "求推荐",
    "多远", "多长", "多久", "多大", "多高", "多宽", "多深", "多重", "多贵", "多快",
    "多长时间", "几点", "几天", "几个", "几号",
    # 问位置的固定说法（直播间里高频：停车场在哪、洗手间在哪儿）
    "在哪", "在哪儿", "在哪里", "哪里有", "什么地方", "怎么走", "怎么去", "怎么坐车",
)
_WEAK_QUESTION_HINTS = (
    "可以", "想要", "要买", "怎么买", "怎么下", "多少钱", "价格", "优惠",
    "包邮", "发货", "订",
)
# 完成态：观众在说自己已经买/拍了，不是在问事。
_COMPLETION_HINTS = (
    "买了", "买上了", "买好啦", "拍上了", "拍好啦", "拍了", "下单了", "付了",
    "抢到了", "收到了", "已买", "已拍", "已经买", "已经拍",
)
_EMOJI_TAG = re.compile(r"\[[^\]]{1,8}\]")


def _is_operator_chat(nick: str, text: str) -> bool:
    """对方直播间自己的客服在回别人，不是给我们的提问。

    注意：普通观众以 `@主播 停车免费` 这类形式提问时不得误过滤。
    只有昵称本身带运营标识，或 `@其他观众` 且内容不是提问时才判定为客服回复。
    """
    if any(h in (nick or "") for h in _OPERATOR_NICK_HINTS):
        return True
    stripped = (text or "").lstrip()
    if stripped.startswith("@"):
        if any(stripped.startswith(prefix) for prefix in _HOST_MENTION_PREFIXES):
            return False
        body = _AT_PREFIX_RE.sub("", stripped).strip()
        if body and _looks_like_question(body):
            return False
        return True
    return False


_SMALL_TALK_HINTS = (
    "棒", "赞", "好评", "不错", "好美味", "美味", "好吃", "喜欢", "漂亮", "划算", "实惠",
    "优惠", "便宜", "谢谢", "感谢", "好的", "好滴", "收到", "明白", "了解", "哈哈", "666",
    "支持", "加油", "厉害", "真好", "可以啊", "行吧", "嗯嗯", "对呀", "是的",
)


def _strip_emoji_tags(text: str) -> str:
    """去掉「[赞]」「[比心][比心]」这类直播间表情标签，只留文字。"""
    return _EMOJI_TAG.sub("", text or "").strip()


def _is_small_talk(text: str) -> bool:
    """夸一句/附和/道谢/纯表情——不是问事，不该占播报窗口。"""
    t = _strip_emoji_tags(text)
    if not t:
        return True
    return any(h in t for h in _SMALL_TALK_HINTS)


# 只认整句。商品、日期、地区、数量和追问都可能改变答案，不能按关键词合并。
_COMMON_QUESTION = re.compile(
    r"(?:请问|问下|想问一下)?[，, ]*(?:这个)?"
    r"(?:(?P<price>多少钱|什么价格|怎么卖|价格多少)"
    r"|(?P<postage>包邮吗|包不包邮|是否包邮)"
    r"|(?P<dispatch>多久发货|什么时候发货|几天发货))"
    r"[啊呀呢]?[?？!！。]*"
)


def _group_common_questions(items: list[dict], scripts: list[Script],
                            protected: set[str] | None = None) -> list[dict]:
    """仅压缩待播快照，保留首个位置，优先采用有现成话术的观众原句。"""
    result = []
    positions = {}
    matched = set()
    for event in items:
        text = (event.get("content") or "").strip()
        match = _COMMON_QUESTION.fullmatch(text) if event.get("msg_type") == "chat" else None
        if not match or _is_operator_chat(event.get("nickname", ""), text) or (protected and live_qa.viewer(event) in protected):
            result.append(event)
            continue
        topic = match.lastgroup
        if topic in matched:
            continue
        has_script = any(k and k in text for sc in scripts for k in (sc.keywords or []))
        if topic not in positions:
            positions[topic] = len(result)
            result.append(event)
        elif has_script:
            result[positions[topic]] = event
        if has_script:
            matched.add(topic)
    return result


def _looks_like_question(text: str) -> bool:
    """粗判一句话是不是真在问事。

    先看疑问信号（问号、疑问词、需求动词），命中就是提问；
    再看是不是纯情绪/寒暄；最后按长度兜底。
    判断刻意偏宽松：宁可多答一句，也不能把「我想订元旦那两天」这种陈述式需求
    当成噪声吞掉——真实观众很少规规矩矩打问号。
    商品文案复读不靠这里拦，靠调用方的批内计数。
    """
    t = (text or "").strip()
    if not t:
        return False
    if "?" in t or "？" in t:
        return True
    # 强疑问词先判：「早餐送葱油饼吗」不该因为含「吗」以外的寒暄词被误杀
    if any(h in t for h in _STRONG_QUESTION_HINTS):
        return True
    # 再去掉表情标签判断寒暄：「太优惠了」「[比心][比心][比心]」到这里就被拦下
    plain = _strip_emoji_tags(t)
    if not plain:
        return False
    if _is_small_talk(plain):
        return False
    if any(h in plain for h in _COMPLETION_HINTS):
        return False
    if any(h in plain for h in _WEAK_QUESTION_HINTS):
        return True
    # 短咨询词（如「停车免费」「周末补差」「三号链接」「开业时间」）：没有问号也保留。
    if len(plain) <= 20 and _SHORT_INQUIRY_RE.search(plain):
        return True
    return False


def _compose_from_facts(question: str, hits: list) -> str:
    """没接大模型时，用检索到的那一句事实直接作答。"""
    fact = clear_answer(question, hits)
    if not fact:
        return ""
    fact = fact.rstrip("。；;，, ")
    if not fact:
        return ""
    return f"{fact}。这个我念的是网上公开的信息，具体到店再跟前台确认一下更准。"


# 本店参数类问题的兜底说法。明确告知“这个信息暂时没有核实”，不编造、不拿无关介绍充数。
_PROPERTY_UNKNOWN = (
    "这个信息暂时没有核实，我先记下来帮你问清楚。",
    "这个信息暂时没有核实，具体以酒店页面或前台为准。",
    "这个信息暂时没有核实，先不给你乱答，稍后核实回复你。",
)


def _compose_property_unknown(question: str) -> str:
    """本店参数（开业时间、离多远、几点、多少钱、有没有）查不到时如实告知。"""
    t = (question or "").strip()
    if not t:
        return ""
    return _PROPERTY_UNKNOWN[sum(ord(c) for c in t) % len(_PROPERTY_UNKNOWN)]


def _compose_unknown(question: str) -> str:
    """检索过、但没有经核实答案时，明确告知“这个信息暂时没有核实”。"""
    if not (question or "").strip():
        return ""
    return "这个信息暂时没有核实，暂时没查到，先记下来帮你确认。"


# ------------------------------------------------------------------ 互动口令
# 主播喊「扣 1」把观众对号入座，观众打回来的往往就是一两个字符（「1」「扣1」「扣个1」）。
# 这类弹幕不含任何疑问词，在 _looks_like_question 里一律返回 False，
# 于是根本走不到关键词匹配那一步——这是口令一直不生效的直接原因。
# 识别必须精确：关键词匹配是纯子串包含，`11`/`111`/`1晚`/`178` 都会命中「1」，
# 等于把住宿天数、价格当成口令播出去。这里改成整句归一化后全量匹配。
_ORDER_PUNCT = re.compile(r"[\s。，、！？.,!?~～…：:;；'\"“”‘’()（）\[\]【】]")
_FW_DIGITS = str.maketrans("０１２３４５６７８９＋", "0123456789+")
# 一个字的纯数字/中文数字：「1」「2」「十」「两」
_ORDER_BARE = re.compile(r"^(?P<val>\+?[0-9]|[一二三四五六七八九十两])$")
# 带前缀的口语写法：「扣1」「扣个1」「扣一个2」「公屏打3」「扣+1」
_ORDER_WITH_LEAD = re.compile(
    r"^(?:公屏|弹幕|评论区|给我|帮我|一起)?(?:扣|打)(?:个|一个|一下|上|下)?"
    r"(?P<val>[0-9]{1,2}|[一二三四五六七八九十]|\+[0-9]{1,2})$"
)
_CN_NUM = {
    "一": "1", "二": "2", "两": "2", "三": "3", "四": "4", "五": "5",
    "六": "6", "七": "7", "八": "8", "九": "9", "十": "10",
}


def _parse_order_command(text: str) -> str | None:
    """从一条弹幕里认出口令值（「1」「2」…），认不出返回 None。

    必须整句匹配而不是子串包含：「1晚」「178」「11」都不该被当成口令。
    带前缀的写法允许到两位数（「扣10」），具体认不认还要看话术库配了哪些值。
    """
    t = _strip_emoji_tags(text or "").translate(_FW_DIGITS)
    t = _ORDER_PUNCT.sub("", t)
    if not t:
        return None
    m = _ORDER_WITH_LEAD.match(t) or _ORDER_BARE.match(t)
    if not m:
        return None
    val = m.group("val").lstrip("+")
    return _CN_NUM.get(val, val)


class SchedulerEngine:
    def __init__(
        self,
        settings: Settings,
        llm: LLMGateway,
        hub: CommandHub,
        buffer: DanmakuBuffer,
        platform: PlatformCapabilities | None = None,
    ):
        self.settings = settings
        self.llm = llm
        # 外部平台能力层：默认实现委托 self.llm，现有行为不变。
        # 显式传入后，库外问答走 platform.answer_question，twork 替换实现无需改调度逻辑。
        self.platform: PlatformCapabilities = platform or LocalPlatformCapabilities(settings, llm)
        self.hub = hub
        self.buffer = buffer
        # 库外问题的联网兜底：查不到/超时/没开都返回空，绝不阻断播报。
        from .websearch import WebSearchClient

        self.search = WebSearchClient(settings)
        self.grounded = GroundedAnswers(settings, self.llm, self.search)
        self.runtimes: dict[int, TaskRuntime] = {}
        self._bg: set[asyncio.Task] = set()
        self._auto_stop_reasons: dict[int, str] = {}   # 任务被自动停止的原因，供 /stats 展示
        # 真实弹幕采集器：按任务 id 挂载，任务停止时一并关掉浏览器
        self._collectors: dict[int, AuthorizedEventReceiver] = {}
        # 采集启动代次：停止/下播会递增，启动中的旧采集器完成后不得登记或继续处理弹幕
        self._collector_generations: dict[int, int] = {}
        self._collector_active_generation: dict[int, int] = {}
        # 正在停播中的任务计数：停播会关闭浏览器并收场，期间拒绝另一端挂新的采集器
        self._collector_stopping: dict[int, int] = {}
        # 客户端启动令牌 -> 采集器绑定：延迟/重试的补偿停止只能停原启动的那一代，不能误停后来重开的采集
        self._collector_tokens: dict[int, str] = {}
        self._collector_pending_tokens: dict[int, str] = {}
        self._cancelled_collector_tokens: dict[str, float] = {}
        # 任务 -> 当前场次 id。采集器存活期间才持有，下播即收尾出报告。
        self._sessions: dict[int, int] = {}
        # 匿名全链路追踪器：不存昵称与原文，区分已下发/首帧/播完。
        self.tracer = DanmakuTracer()

    def _invalidate_collector_generation(self, task_id: int) -> None:
        self._collector_generations[task_id] = self._collector_generations.get(task_id, 0) + 1
        self._collector_active_generation.pop(task_id, None)

    def _begin_collector_stop(self, task_id: int) -> None:
        self._collector_stopping[task_id] = self._collector_stopping.get(task_id, 0) + 1

    def _end_collector_stop(self, task_id: int) -> None:
        count = self._collector_stopping.get(task_id, 0) - 1
        if count > 0:
            self._collector_stopping[task_id] = count
        else:
            self._collector_stopping.pop(task_id, None)

    def _mark_collector_token_cancelled(self, token: str) -> None:
        self._cancelled_collector_tokens[token] = time.time()
        # 令牌只需覆盖在途启动窗口，限制内存占用
        while len(self._cancelled_collector_tokens) > 512:
            self._cancelled_collector_tokens.pop(next(iter(self._cancelled_collector_tokens)))

    def _is_collector_token_cancelled(self, token: str) -> bool:
        return token in self._cancelled_collector_tokens

    # ------------------------------------------------------------ 生命周期

    async def start(self, task: LiveTask, collect: bool = False, *, wait_for_live: bool = False) -> None:
        """启动播报调度。

        `collect=False` 时**不自动挂真实弹幕采集**：控制台上要显式点「开播」才连
        直播间（见 `start_collector`）。用户要的是「我点开播了才去采集」——否则
        不会自动开启外部事件接收。服务重启后的自动
        恢复同样走 collect=False，避免绕过用户的显式开播动作。
        """
        rt = self._build_runtime(task)
        rt.waiting_for_live = False  # Only the user starts speech in the self-hosted app.
        self.runtimes[task.id] = rt
        self._auto_stop_reasons.pop(task.id, None)   # 重新启动，清掉上次的自动停止原因
        self.hub.set_paused(task.id, False)
        rt.paused = False
        rt.loop_task = asyncio.create_task(self._main_loop(task.id))
        rt.report_task = asyncio.create_task(self._report_loop(task.id))
        self._start_faq_prewarm(rt)
        if collect:
            await self._start_collector(task)
        log.info("任务 %s 启动: 主播脚本=%d 助播=%d 插话类型=%d", task.id, len(rt.anchor_scripts), len(rt.assistant_scripts), len(rt.interrupt_scripts))

    async def start_collector(self, task: LiveTask, client_token: str | None = None) -> tuple[bool, str]:
        """显式开播：给任务挂上真实弹幕采集器。返回 (是否成功, 说明)。

        已经在采集时返回 True：重复点开播是用户会做的事，界面不该因此弹失败提示。
        `client_token` 绑定本次启动，迟到的补偿停止只作用于这一代采集器，不会误停后来重开的采集。
        """
        if self._collector_stopping.get(task.id, 0) > 0:
            return False, "正在下播，请稍候再开播"
        if client_token and self._is_collector_token_cancelled(client_token):
            return False, "任务已停止，已取消采集"
        if task.id in self._collectors:
            # 已经在采集的重复启动不改绑当前令牌：只有真正创建采集的请求才拥有定向取消能力，避免迟到的重复启动抢走令牌。
            return True, "本任务的接收已开启"
        generation_before = self._collector_generations.get(task.id, 0)
        if client_token is None:
            # 兼容既有 monkeypatch 测试的旧签名
            ok, reason = await self._start_collector(task)
        else:
            ok, reason = await self._start_collector(task, client_token=client_token)
        if ok:
            generation_after = self._collector_generations.get(task.id, 0)
            active_generation = self._collector_active_generation.get(task.id)
            # 真实启动会推进代次并登记活动代次；若期间被 stop/stop_collector 作废则不再开场次。
            if generation_after != generation_before and active_generation != generation_after:
                return False, "开播失败：任务已停止，已取消采集"
            await self._open_session(task, active_generation)
            if active_generation is not None and self._collector_generations.get(task.id) != active_generation:
                return False, "开播失败：任务已停止，已取消采集"
            return True, "接收已开启；请为已获授权的数据源配置接入密钥"
        return False, f"开播失败：{reason}"

    async def _open_session(self, task: LiveTask, expected_generation: int | None = None) -> None:
        """开播即开一场：记下始止边界，之后每一条没答出来的问题都挂在这场下面。

        为什么挂在「开播」而不是「启动」：正好回答用户问的起止界定——一场直播是
        「连上直播间开始收弹幕」到「下播/停播」，主循环播话术本身不算一场。
        """
        try:
            sid = await asyncio.to_thread(unanswered.start_session, task.id, task.user_id)
        except Exception:  # noqa: BLE001
            log.warning("建场次失败 task=%s", task.id, exc_info=True)
            return
        if expected_generation is not None and self._collector_generations.get(task.id) != expected_generation:
            # 建场期间任务已停止/下播：不再登记新场次，直接收尾这个刚建的场次。
            try:
                await asyncio.to_thread(unanswered.end_session, sid, "stopped")
            except Exception:  # noqa: BLE001
                log.warning("取消场次失败 task=%s session=%s", task.id, sid, exc_info=True)
            return
        self._sessions[task.id] = sid
        rt = self.runtimes.get(task.id)
        if rt is not None:
            rt.session_id = sid
        log.info("任务 %s 开播，场次 %s 开始", task.id, sid)

    async def _close_session(self, task_id: int, reason: str) -> None:
        """收场：标结束时间 + 立即落一份报告。失败只记日志，不影响下播。"""
        sid = self._sessions.pop(task_id, None)
        if not sid:
            return
        try:
            await asyncio.to_thread(unanswered.end_session, sid, reason)
            report = await asyncio.to_thread(unanswered.collect, sid)
            path = await asyncio.to_thread(unanswered.save_report, report, sid)
            log.info("任务 %s 场次 %s 结束（%s），未答问题 %d 条，报告 %s",
                     task_id, sid, reason, report.get("totals", {}).get("occurrences", 0), path)
        except Exception:  # noqa: BLE001
            log.warning("场次收尾失败 task=%s session=%s", task_id, sid, exc_info=True)

    async def stop_collector(self, task_id: int, expected_token: str | None = None) -> bool:
        """显式下播：关闭本任务的接收端并撤销其接入密钥，播报调度不受影响。

        `expected_token` 来自旧启动回包的补偿停止：只取消/停止绑定了该令牌的采集器或待启动请求，
        若任务已被另一端重新启动为其他令牌则不做任何事，避免旧回包误关新采集。
        """
        if expected_token:
            self._mark_collector_token_cancelled(expected_token)
            active_token = self._collector_tokens.get(task_id)
            if active_token is not None and active_token != expected_token:
                return False
            if active_token is None:
                if task_id in self._collectors:
                    # 当前采集器由不带令牌的旧客户端启动：旧令牌补偿不得误停它。
                    return False
                pending_token = self._collector_pending_tokens.get(task_id)
                if pending_token is None or pending_token != expected_token:
                    return False
                # 匹配正在启动的旧令牌：作废其代次，启动完成后的收尾不会错误恢复旧接入。
                self._invalidate_collector_generation(task_id)
                return True
        self._begin_collector_stop(task_id)
        try:
            self._invalidate_collector_generation(task_id)
            collector = self._collectors.pop(task_id, None)
            self._collector_tokens.pop(task_id, None)
            self._collector_pending_tokens.pop(task_id, None)
            if collector is None:
                return False
            try:
                await collector.stop()
            except Exception:  # noqa: BLE001
                log.exception("关闭弹幕采集失败 task=%s", task_id)
            await self._close_session(task_id, "collector_stopped")
            return True
        finally:
            self._end_collector_stop(task_id)

    def is_collecting(self, task_id: int) -> bool:
        return task_id in self._collectors

    def collector_generation(self, task_id: int) -> int:
        """当前采集代次：启动/停止/下播每次推进；供接口向客户端返回可核对的代次回执。"""
        return int(self._collector_generations.get(task_id, 0))

    def current_session(self, task_id: int) -> int:
        """这个任务当前场次 id（没开播时为 0）。控制台开播后用它在报告页定位。"""
        return int(self._sessions.get(task_id, 0))

    async def _start_collector(self, task: LiveTask, client_token: str | None = None) -> tuple[bool, str]:
        """Open a receiver; no external provider is contacted or assumed connected."""
        if self._collector_stopping.get(task.id, 0) > 0 or (client_token and self._is_collector_token_cancelled(client_token)):
            return False, "任务已停止或正在停止"
        with Session(engine) as session:
            room = session.get(LiveRoom, task.room_id) if task.room_id else None
            if room is None or room.user_id != task.user_id or not (room.room_id or "").strip():
                return False, "请先选择本账号的直播间"
            receiver = AuthorizedEventReceiver(user_id=task.user_id, room_pk=room.id,
                                               task_id=task.id, room_id=room.room_id)
        generation = self._collector_generations.get(task.id, 0) + 1
        self._collector_generations[task.id] = generation
        self._collector_active_generation[task.id] = generation
        self._collector_pending_tokens.pop(task.id, None)
        self._collectors[task.id] = receiver
        if client_token:
            self._collector_tokens[task.id] = client_token
        return True, ""

    def event_receiver(self, task_id: int) -> AuthorizedEventReceiver | None:
        return self._collectors.get(task_id)

    async def _on_collector_event(self, task_id: int, generation: int, ev: dict) -> None:
        """只处理当前代次采集器的事件，停止/下播后迟到的帧一律丢弃。"""
        if self._collector_active_generation.get(task_id) != generation:
            return
        await self._ingest_collected(task_id, ev)

    def buffer_event(self, rt, ev):
        """Admission identity stays in memory; do not include these fields in the DB, WS or model request."""
        if rt is None or ev.get("msg_type", "chat") != "chat":
            return ev
        return {**ev, "_capture_scope": self._capture_scope(rt)}

    def _capture_scope(self, rt):
        return rt.user_id, rt.room_id, rt.session_id, self.grounded.access(rt)

    @staticmethod
    def _invalid_scope(original, current):
        return bool(original and (original[:3] != current[:3] or
                   (original[3].active and original[3] != current[3])))

    async def _ingest_collected(self, task_id: int, ev: dict) -> None:
        """采集到的真实弹幕走与 HTTP 上报完全相同的入口，保证去重与唤醒行为一致。"""
        rt = self.runtimes.get(task_id)
        msg_id = str(ev.get("msg_id") or "")
        msg_type = str(ev.get("msg_type") or "chat")
        content = str(ev.get("content") or "")
        trace_id = ""
        if msg_id:
            trace_id = self.tracer.capture(
                task_id, msg_id,
                msg_type=msg_type,
                content_len=len(content),
                captured_at=ev.get("ts") if isinstance(ev.get("ts"), (int, float)) else None,
                parsed_at=ev.get("parsed_at") if isinstance(ev.get("parsed_at"), (int, float)) else None,
            )
            ev = {**ev, "trace_id": trace_id}
        if rt is None:
            log.debug("任务 %s 未启动播报，弹幕仅展示与落库 msg_id=%s", task_id, msg_id)
        elif not self.buffer.push(task_id, msg_id, self.buffer_event(rt,ev)):
            if trace_id:
                self.tracer.filtered(task_id, trace_id, "duplicate_event_id")
            return
        else:
            if trace_id:
                self.tracer.enqueued(task_id, trace_id, "chat" if msg_type == "chat" else "noise")
            if msg_type == "chat":
                self._advance_cohost(rt)
                self._schedule_background_prep(rt)
        try:
            await self.hub.emit(task_id, "DANMAKU", {
                "msg_type": msg_type,
                "nickname": ev.get("nickname", ""),
                "content": content,
                "source": (ev.get("meta") or {}).get("source", "authorized_push"),
                "trace_id": trace_id,
            })
        except Exception:  # noqa: BLE001
            log.warning("弹幕展示下发失败 task=%s msg_id=%s", task_id, msg_id, exc_info=True)
        try:
            await asyncio.to_thread(self._persist_danmaku, task_id, ev)
        except Exception:  # noqa: BLE001
            log.warning("采集弹幕落库失败 task=%s msg_id=%s", task_id, msg_id, exc_info=True)

    @staticmethod
    def _persist_danmaku(task_id: int, ev: dict) -> None:
        with Session(engine) as s:
            task = s.get(LiveTask, task_id)
            if task is None:
                return
            s.add(DanmakuEvent(
                user_id=task.user_id, room_id=task.room_id, task_id=task_id,
                msg_id=str(ev.get("msg_id") or ""), msg_type=str(ev.get("msg_type") or "chat"),
                nickname=str(ev.get("nickname") or ""), content=str(ev.get("content") or ""),
                meta=ev.get("meta") or {},
            ))
            s.commit()

    async def stop(self, task_id: int) -> None:
        if rt := self.runtimes.get(task_id):
            for turn in list(rt.cohost.turns.values()):
                self._cohost_drop(rt, turn, "cohost_stopped")
            rt.paused = True
            self.hub.set_paused(task_id, True)
            self._cancel_piece_warm(rt)
            self._cancel_prep_tasks(rt)
            self._cancel_faq_prewarm(rt)
        self._begin_collector_stop(task_id)
        try:
            self._invalidate_collector_generation(task_id)
            collector = self._collectors.pop(task_id, None)
            self._collector_tokens.pop(task_id, None)
            self._collector_pending_tokens.pop(task_id, None)
            if collector is not None:
                try:
                    await collector.stop()
                except Exception:  # noqa: BLE001
                    log.exception("关闭弹幕采集失败 task=%s", task_id)
            # 停播等价于收场：这场直播到此为止，未答问题的报告在这一刻落盘。
            # 连续跳过达上限的自动停止也算停播，报告里要区分得出来，所以看引擎里的原因表。
            await self._close_session(
                task_id, "auto_stopped" if task_id in self._auto_stop_reasons else "stopped"
            )
            rt = self.runtimes.pop(task_id, None)
            if not rt:
                return
            for t in (rt.loop_task, rt.report_task):
                if t:
                    t.cancel()
            self.hub.set_paused(task_id, False)
            self.buffer.discard(task_id)   # 唤醒器跟着任务一起清，别留着等下次 start 复用旧 Event
            await self.hub.emit(task_id, "REPORT", {"event": "stopped"})
            log.info("任务 %s 已停止", task_id)
        finally:
            self._end_collector_stop(task_id)

    def pause(self, task_id: int) -> None:
        self.hub.set_paused(task_id, True)
        rt = self.runtimes.get(task_id)
        if rt:
            rt.paused = True
            rt.cohost.invalidate_preparation()
            self._cancel_piece_warm(rt)
            self._cancel_prep_tasks(rt)
            self._cancel_faq_prewarm(rt)

    def resume(self, task_id: int) -> None:
        self.hub.set_paused(task_id, False)
        rt = self.runtimes.get(task_id)
        if rt:
            rt.paused = False
            rt.last_speak_time = 0.0  # 恢复后立即可以播
        self.buffer.wake(task_id)     # 别让「恢复」等满一个等待周期才真正动起来

    def is_running(self, task_id: int) -> bool:
        return task_id in self.runtimes

    def current_role(self, task_id: int) -> str | None:
        rt = self.runtimes.get(task_id)
        return rt.current_role if rt else None

    def stats(self, task_id: int) -> dict:
        rt = self.runtimes.get(task_id)
        if not rt:
            # 自动停止后 runtime 已被摘掉，原因留在引擎层，方便前端说明「为什么停了」
            reason = self._auto_stop_reasons.get(task_id, "")
            if reason:
                return {"running": False, "auto_stopped_reason": reason, "danmaku_source": self.collector_source(task_id)}
            return {"running": False, "danmaku_source": self.collector_source(task_id)}
        return {
            "running": True,
            "paused": self.hub.is_paused(task_id),
            "waiting_for_live": rt.waiting_for_live,
            "role": rt.current_role,
            "anchor_scripts": len(rt.anchor_scripts),
            "assistant_scripts": len(rt.assistant_scripts),
            "interrupt_kinds": sorted(rt.interrupt_scripts.keys()),
            "consecutive_skips": rt.consecutive_skips,
            "max_consecutive_skips": rt.cfg.max_consecutive_skips,
            "auto_stopped_reason": rt.auto_stopped_reason,
            "subscribers": self.hub.subscriber_count(task_id),
            "last_speak_age_s": round(time.time() - rt.last_speak_time, 1) if rt.last_speak_time else None,
            # 弹幕回复的两条路各走了多少次：命中话术库=零合成等待，走实时合成=有一次联网延迟
            "answered_from_library": rt.answered_from_library,
            "answered_realtime": rt.answered_realtime,
            "spoken_fallback": rt.spoken_fallback,
            "answered_partial": rt.answered_partial,
            "answered_from_web": rt.answered_from_web,
            "pending_danmaku_replies": len(rt.pending_replies) + len(rt.cohost.turns),
            "cohost": {"pending": len(rt.cohost.turns),
                       "preparing": sum(t.result is None and t.worker is not None and not t.worker.done()
                                        for t in rt.cohost.turns.values()),
                       "ready": sum(t.result is not None for t in rt.cohost.turns.values())},
            "semantic_merged": rt.conversation.merged,
            "product_answers": rt.conversation.product_hits,
            "expired_welcomes": rt.expired_welcomes,
            "coalesced_welcomes": rt.coalesced_welcomes,
            "danmaku_reply_queue_drops": dict(rt.reply_queue_drops),
            "pending_knowledge": rt.pending_knowledge,
            "prep_timeout_drops": rt.prep_timeout_drops,
            "buffer_stats": self.buffer.stats(task_id),
            "faq_prewarm": dict(rt.faq_prewarm_stats),
            "trace_summary": self.tracer.summary(task_id),
            "unanswerable": rt.unanswerable,
            "session_id": rt.session_id,
            "danmaku_source": self.collector_source(task_id),
            # 现在是谁在出声：手机伴听页连上后，服务端只把 SPEAK 发给它，
            # 控制台不再有声，前端要能一眼看出这件事（否则会以为 PC 不播了）。
            "speaker": self.hub.speech_role(task_id),
            # 同一角色连了几路。emit 只投一路，但多开伴听页/刷新残留会让这个数 >1，
            # 现场排查「有回声」时先看它，能立刻区分「我们双播」和「环境回采」。
            "speaker_count": self.hub.speaker_count(task_id),
        }

    def collector_source(self, task_id: int) -> dict:
        receiver = self.event_receiver(task_id)
        if receiver is not None:
            return receiver.snapshot()
        rt = self.runtimes.get(task_id)
        selected = (rt.cfg.danmaku_source if rt else "") or self.settings.danmaku_source or "manual"
        return {"kind": "authorized_push" if selected == "authorized_push" else "manual", "running": False}

    # ------------------------------------------------------------ 构建

    async def reload(self, task: LiveTask) -> None:
        """任务运行中脚本/配置被修改后热重载，不中断播报。"""
        old = self.runtimes.get(task.id)
        if not old:
            return
        rt = self._build_runtime(task)
        rt.current_role = old.current_role
        rt.cursor_anchor, rt.cursor_assistant = old.cursor_anchor, old.cursor_assistant
        # 开场白进度必须跟着旧 runtime 走：热重载（改话术/改配置）不该让开场白重播，
        # 也不能因为重建而丢进度——那样「暂停恢复」和「改配置」都会重复念一遍开场白。
        rt.opening_pending, rt.opening_cursor = old.opening_pending, old.opening_cursor
        rt.last_speak_time = old.last_speak_time
        rt.busy_until = old.busy_until
        rt.current_cmd_id = old.current_cmd_id
        rt.send_lock = old.send_lock
        rt.loop_task, rt.report_task = old.loop_task, old.report_task
        rt.paused = old.paused
        # Editing a source while armed is not an explicit instruction to begin speaking.
        rt.waiting_for_live = old.waiting_for_live
        rt.waiting_live_room = old.waiting_live_room
        rt.last_main_deadline_attempted = old.last_main_deadline_attempted
        self._cancel_piece_warm(old)
        # 热重载不能丢正在播的段落进度、已答/连跳计数与场次统计，否则暂停中改来源或恢复播报会漏句/重置计数。
        rt.segment_scripts = list(old.segment_scripts)
        rt.segment_text = old.segment_text
        rt.speak_sentences = list(old.speak_sentences)
        rt.speak_offset = old.speak_offset
        rt.speak_role = old.speak_role
        rt.sentence_gap = old.sentence_gap
        rt.resume_piece = old.resume_piece
        rt.conversation = old.conversation
        rt.semantic_due = old.semantic_due
        rt.consecutive_skips = old.consecutive_skips
        rt.auto_stopped_reason = old.auto_stopped_reason
        rt.woke_by_danmaku = old.woke_by_danmaku
        rt.answered_from_library = old.answered_from_library
        rt.answered_realtime = old.answered_realtime
        rt.spoken_fallback = old.spoken_fallback
        rt.answered_partial = old.answered_partial
        rt.answered_from_web = old.answered_from_web
        rt.session_id = old.session_id
        rt.unanswerable = old.unanswerable
        rt.user_id = old.user_id
        rt.last_report_time = old.last_report_time
        rt.last_welcome = old.last_welcome
        rt.expired_welcomes = old.expired_welcomes
        rt.coalesced_welcomes = old.coalesced_welcomes
        rt.last_noise = old.last_noise
        rt.recent_chat = old.recent_chat
        rt.recent_chat_outcome = old.recent_chat_outcome
        rt.cmd_dedup_key = old.cmd_dedup_key
        rt.cmd_trace_id = old.cmd_trace_id
        rt.cmd_text_reservations = old.cmd_text_reservations
        rt.pending_knowledge = old.pending_knowledge
        rt.prep_timeout_drops = old.prep_timeout_drops
        # 热重载后话术/答案版本可能变化：取消旧准备任务，FAQ 音频缓存按键自然失效（不复用旧版键）。
        old.cohost.invalidate_preparation()
        rt.cohost = old.cohost  # grants, room and session are checked again before any work
        self._cancel_prep_tasks(old)
        self._cancel_faq_prewarm(old)
        rt.faq_audio_cache = {}
        rt.faq_prewarm_attempts = old.faq_prewarm_attempts
        rt.faq_prewarm_stats = {"queued": 0, "hit": 0, "synthesized": 0, "failed": 0, "skipped": 0}
        # 同一场次热重载共享待答队列；重新开播的 runtime 不继承。
        rt.pending_replies = old.pending_replies
        rt.reply_queue_drops = old.reply_queue_drops
        rt.last_fallback_cmd_id = old.last_fallback_cmd_id
        rt.last_off_library_at = old.last_off_library_at
        rt.grounded_fallbacks = old.grounded_fallbacks
        # 口令节流表跟着旧 runtime 走：改话术/改配置触发热重载时，
        # 不能因为重建就忘了「刚刚才回应过扣 1」，否则一次热重载就会把刚拦下的重复口令放出来。
        rt.last_order = old.last_order
        self.runtimes[task.id] = rt
        self._start_faq_prewarm(rt)
        log.info("任务 %s 热重载: 主播脚本=%d 助播=%d", task.id, len(rt.anchor_scripts), len(rt.assistant_scripts))

    def _voice_ids_for(self, task: LiveTask) -> tuple[int, int]:
        """解析任务实际会用的主播/助播音色 id，与预合成写入的键保持一致。

        取值顺序与 routes._task_voices() 完全一致：任务显式配置 → 预置音色的第 1、2 个。
        两处必须同步，否则预合成的音频查不到（键里的 voice_id 不同）。
        """
        with Session(engine) as s:
            def selected(vid):
                row = s.get(Voice, vid) if vid else None
                return vid if row and row.user_id in (0, task.user_id) and row.status == "ready" else None

            anchor = selected(task.anchor_voice_id)
            assistant = selected(task.assistant_voice_id)
            if anchor and assistant:
                return anchor, assistant
            rows = s.exec(select(Voice).where(Voice.user_id == 0).order_by(Voice.id)).all()
        anchor = anchor or (rows[0].id if rows else 0)
        assistant = assistant or (rows[1].id if len(rows) > 1 else anchor)
        return anchor or 0, assistant or 0

    def _build_runtime(self, task: LiveTask) -> TaskRuntime:
        # 存进库里的 schedule_config 是「建任务那一刻」的快照。默认值后来变过两次
        # （main_loop_interval 8.0→1.2、新增 sentence_gap_seconds），旧任务里仍写着
        # main_loop_interval_seconds=8.0 和 sentence_gap_seconds=None。
        # 直接合并会让所有存量任务继续按老节奏跑——用户升级后听到的还是一个
        # 「播完停八秒」，等于这次改动没生效。这里对没被显式调过的值取新默认：
        # main_loop_interval_seconds 只认小于旧默认 8.0 的写法（说明是自己调过的）。
        raw = dict(task.schedule_config or {})
        if float(raw.get("main_loop_interval_seconds") or 8.0) >= 8.0:
            raw.pop("main_loop_interval_seconds", None)
        for key, value in list(raw.items()):
            if value is None:
                raw.pop(key)
        cfg = ScheduleConfig(**{**ScheduleConfig().model_dump(), **raw})
        with Session(engine) as s:
            scripts = s.exec(select(Script).where(Script.user_id == task.user_id, Script.enabled == True)).all()  # noqa: E712
            allowed = script_rooms(task)
            room_scripts = [x for x in scripts if x.room_id in allowed]
        anchor = [x for x in room_scripts if x.role == Role.ANCHOR.value and x.trigger == TriggerType.ALWAYS.value]
        assistant = [x for x in room_scripts if x.role == Role.ASSISTANT.value and x.trigger == TriggerType.ALWAYS.value]
        # 开场白单独成池：trigger=opening 的话术不进 anchor/assistant，也不进 interrupts，
        # 所以它既不会被轮播抽到，也不会被弹幕检索当成答案——只在启动后由 _tick_opening 播一次。
        opening = [x for x in room_scripts if x.trigger == TriggerType.OPENING.value]
        interrupts: dict[str, list[Script]] = {}
        for x in room_scripts:
            if x.trigger not in (TriggerType.ALWAYS.value, TriggerType.OPENING.value):
                interrupts.setdefault(x.trigger, []).append(x)
        anchor.sort(key=lambda x: -x.priority)
        assistant.sort(key=lambda x: -x.priority)
        opening.sort(key=lambda x: -x.priority)
        for lst in interrupts.values():
            lst.sort(key=lambda x: -x.priority)
        # 任务没显式配音色时，运行时必须落到「预合成时用的那个音色 id」。
        # 预合成走 _task_voices()：没配就取预置音色的第一个（voice_id=1）。
        # 这里若图省事写 0，键永远对不上（(script_id, 0) vs (script_id, 1)），
        # 表现是预合成明明 100% 就绪、播报却每条都回落实时合成，白等一两秒。
        anchor_id, assistant_id = self._voice_ids_for(task)
        rt = TaskRuntime(
            task_id=task.id, cfg=cfg, industry=task.industry or "通用",
            anchor_scripts=anchor, assistant_scripts=assistant, opening_scripts=opening,
            interrupt_scripts=interrupts,
            anchor_voice_id=anchor_id, assistant_voice_id=assistant_id,
            user_id=task.user_id, room_id=task.room_id,
        )
        rt.audio_items = self._load_audio_index(task, room_scripts)
        rt.audio_dir = self.settings.audio_dir
        # 服务重启后「显示直播中」的恢复路径：把还在开着的那一场接上，
        # 否则重启之后的问题会记不到原来的场次里，报告缺一段。
        try:
            sid = unanswered.open_session(task.id)
        except Exception:  # noqa: BLE001
            sid = None
        if sid:
            rt.session_id = sid
            self._sessions[task.id] = sid
        return rt

    def _load_audio_index(self, task: LiveTask, scripts: list[Script]) -> dict:
        """把已预合成好的音频装进内存，播报时直接下发 URL，省掉实时合成的一秒多延迟。"""
        from .prefetch import is_usable, load_existing

        ids = [x.id for x in scripts if x.id]
        with Session(engine) as s:
            rows = load_existing(s, ids)
        out_dir = self.settings.audio_dir
        return {k: v for k, v in rows.items() if is_usable(out_dir, v)}

    def _prefetched_url_for(self, task_id: int, script_id: int | None, role: str, text: str) -> str | None:
        """只有渲染后的文本与预合成文本完全一致时才用缓存音频。

        话术里带 {nickname} 这类变量时渲染结果每条都不同，缓存对不上，自然回落实时合成。
        """
        rt = self.runtimes.get(task_id)
        if not rt:
            return None
        url = self._prefetched_url(rt, script_id, role)
        if not url:
            return None
        voice_id = rt.assistant_voice_id if role == Role.ASSISTANT.value else rt.anchor_voice_id
        item = rt.audio_items.get((script_id, voice_id or 0))
        return url if item is not None and item.text == text else None

    def _prefetched_url(self, rt: TaskRuntime, script_id: int | None, role: str) -> str | None:
        """找到这句已预合成的音频 URL；没有则返回 None，交给客户端实时合成。"""
        if not script_id or not rt.audio_items:
            return None
        voice_id = rt.assistant_voice_id if role == Role.ASSISTANT.value else rt.anchor_voice_id
        from .prefetch import is_usable

        item = rt.audio_items.get((script_id, voice_id or 0))
        if not item or not item.synth_sig or not is_usable(rt.audio_dir, item):
            return None
        from .deps import get_tts
        return item.url if item.synth_sig == get_tts().synth_signature() else None

    # ------------------------------------------------------------ 主循环

    def _ready_to_speak(self, rt: TaskRuntime) -> bool:
        # Explicit playback control only; an inbound event is not proof of live status.
        return not rt.waiting_for_live

    def _idle_wait_seconds(self, rt: TaskRuntime) -> float:
        """主循环这一轮最多等多久。

        占麦期间按剩余时长等（播完立刻继续，不必空跑满一秒）；
        空闲时等一个 tick，保证主脚本与报时的节奏不变。
        """
        tick = max(0.05, float(self.settings.default_danmaku_batch_window_ms or 800) / 1000.0)
        if rt.paused or rt.waiting_for_live:
            return tick
        now = time.time()
        if now < rt.busy_until:
            # 逐句下发时，句间只该等一下上一句的播放余量；
            # 最多 1 秒的分辨率会把 0.3 秒的换气拖成 1 秒，所以这里用更细的粒度。
            span = rt.busy_until - now
            if rt.speak_sentences:
                return max(0.02, min(span, 0.5))
            return max(0.02, min(span, 1.0))
        if rt.speak_sentences:
            # 本段还有句子没发出去（上一句刚好播完）：别等满一个 tick，
            # 观众听到的就是「句子之间停一下」。
            return 0.02
        deadline = rt.busy_until + rt.cfg.main_loop_interval_seconds
        if (rt.busy_until and deadline != rt.last_main_deadline_attempted
                and (rt.anchor_scripts or rt.assistant_scripts)):
            # 到点/刚越过边界都应快速尝试一次；主脚本让给弹幕后回到正常 tick，
            # 不在过期的时间戳上无限空转。
            return min(tick, max(0.02, deadline - now))
        return tick

    def _cohost_drop(self, rt: TaskRuntime, turn: Turn, reason: str) -> None:
        if rt.cohost.turns.get(turn.trace) is turn:
            rt.cohost.remove(turn.trace)
        rt.reply_queue_drops[reason] = rt.reply_queue_drops.get(reason, 0) + 1
        self.tracer.filtered(rt.task_id, turn.trace, reason)

    def _advance_cohost(self, rt: TaskRuntime) -> None:
        """Admit without taking the microphone. Only authorized room evidence may be prepared."""
        scope = self._capture_scope(rt)
        grant = scope[3]
        now = time.monotonic()
        lane = rt.cohost
        # Never feed a chat captured under revoked room permissions to legacy lookup.
        stale = self.buffer.take_chat_where(rt.task_id, lambda e: self._invalid_scope(e.get("_capture_scope"),scope))
        for ev in stale:
            self.tracer.filtered(rt.task_id, ev.get("trace_id", ""), "cohost_scope_changed")
        if grant.active and lane.previous_grant != grant:
            self._cancel_prep_tasks(rt)
            self._cancel_faq_prewarm(rt)
        lane.previous_grant = grant
        self._expire_pending_replies(rt)
        for turn in list(lane.turns.values()):
            reason = ("cohost_session_changed" if turn.session != rt.session_id else
                      "cohost_scope_changed" if turn.grant != grant else
                      "cohost_expired" if now >= turn.deadline else "")
            if reason:
                self._cohost_drop(rt, turn, reason)
        if not grant.active:
            return
        def eligible(ev):
            return (not (ev.get("meta") or {}).get("action") == "follow"
                    and not _parse_order_command(ev.get("content", "")))
        # Promote only the question, never a prepared legacy reply/URL; keep its original TTL.
        events = [dict(content=q.text,nickname=q.nickname,trace_id=q.trace_id,msg_id=q.msg_id,
                       _received_mono=q.deadline-_PENDING_REPLY_TTL_SECONDS)
                  for q in rt.pending_replies]
        rt.pending_replies.clear()
        events.extend(self.buffer.take_chat_where(rt.task_id, eligible))
        for ev in events:
            text, nick = str(ev.get("content") or ""), str(ev.get("nickname") or "")
            trace = ev.get("trace_id") or self.tracer.capture(
                rt.task_id, str(ev.get("msg_id") or uuid.uuid4().hex),
                msg_type="chat", content_len=len(text))
            key = self._question_key(text)
            received = ev.get("_received_mono", now)
            turn = Turn(trace, nick, text, received + _PENDING_REPLY_TTL_SECONDS,
                        rt.session_id, grant)
            if trace in lane.turns:
                continue
            if _is_operator_chat(nick, text):
                self.tracer.filtered(rt.task_id, trace, "operator_reply")
            elif not _looks_like_question(text):
                self.tracer.filtered(rt.task_id, trace, "not_question")
            elif now >= turn.deadline:
                self._cohost_drop(rt, turn, "cohost_expired")
            elif time.time() - rt.recent_chat.get(key, 0) < self._effective_repeat_window(rt, key):
                self.tracer.filtered(rt.task_id, trace, "repeat_window")
            elif rt.cfg.chat_repeat_window_seconds and any(t.text == text for t in lane.turns.values()):
                self.tracer.filtered(rt.task_id, trace, "merged_batch_question")
            elif len(lane.turns) >= lane.CAPACITY:
                self._cohost_drop(rt, turn, "cohost_overflow")
            else:
                lane.turns[trace] = turn
        if rt.paused or rt.waiting_for_live or self.hub.is_paused(rt.task_id) or not self.hub.speaker_count(rt.task_id):
            return
        workers = sum(bool(t.worker and not t.worker.done()) for t in lane.turns.values())
        for turn in list(lane.turns.values()):
            if workers >= lane.WORKERS:
                break
            if turn.result is None and (turn.worker is None or turn.worker.done()):
                # A constantly edited document must not run unbounded retries for one chat.
                if turn.attempts >= 3:
                    self._cohost_drop(rt, turn, "cohost_evidence_churn")
                    continue
                workers += 1
                turn.attempts += 1
                self.tracer.prepare_started(rt.task_id, turn.trace)
                turn.worker = self._spawn(self._prepare_cohost(rt, turn))

    async def _prepare_cohost(self, rt: TaskRuntime, turn: Turn) -> None:
        gen = rt.prep_generation
        def current():
            return (self.runtimes.get(rt.task_id) is rt and rt.cohost.turns.get(turn.trace) is turn
                    and not rt.paused and not self.hub.is_paused(rt.task_id) and rt.prep_generation == gen
                    and not rt.waiting_for_live and rt.session_id == turn.session
                    and time.monotonic() < turn.deadline and self.grounded.access(rt) == turn.grant)
        try:
            if not current():
                return
            result = await self.grounded.answer(rt, turn.text, deadline=turn.deadline)
            if not current():
                return
            # Store validated text first; a sentence boundary never waits for speculative audio.
            if "evidence_updated_retry" in result.reasons or "rollout_changed" in result.reasons:
                return
            # A read before preparation alone would accept a B answer after A→B→A.
            proof = result.approval
            if proof is None:
                if result.evidence:  # never substitute a later snapshot for factual provenance
                    self._cohost_drop(rt, turn, "cohost_missing_evidence_stamp")
                    return
                proof = await asyncio.to_thread(self.grounded.approval_stamp, rt)
                if proof is None or not current():
                    return
            turn.approval, turn.result = proof, result
            self._trace_grounded_ready(rt.task_id, turn.trace, result)
            self.buffer.wake(rt.task_id)
            if (result.evidence and turn.grant.model and self.settings.danmaku_warm_synthesize
                    and rt.audio_dir and await asyncio.to_thread(self.grounded.approval_stamp, rt) == turn.approval
                    and current()):
                from .deps import get_tts
                revision = audio_revision(get_tts())
                voice = rt.assistant_voice_id
                url = await self._warm_synthesize(rt.task_id, {"text":result.text, "voice_id":voice},
                                                  expected_runtime=rt)
                if current() and revision == audio_revision(get_tts()) and voice == rt.assistant_voice_id:
                    turn.audio_revision, turn.audio_url, turn.voice = revision, url, voice
        except asyncio.CancelledError:
            raise
        except Exception:
            # A failure to refresh the approval state must not fall into the legacy raw-LLM route.
            if current() and turn.result is None:
                self._cohost_drop(rt, turn, "cohost_preparation_failed")
        finally:
            if current():
                self.buffer.wake(rt.task_id)

    def _trace_grounded_ready(self, task_id, trace_id, result):
        source = ("grounded_unknown" if not result.evidence else
                  "grounded_web" if any(e.source == "web" for e in result.evidence) else "grounded_local")
        self.tracer.prepare_done(task_id, trace_id, source=source, kind={
            "unknown":"fallback","partial":"partial","complete":"complex"}[result.status])
        rec = self.tracer.get(task_id, trace_id)
        if rec:
            rec.grounded = {"status":result.status, "reasons":list(result.reasons),
                            "cache_hits":result.cached, "evidence":[e.fingerprint() for e in result.evidence]}

    async def _play_cohost(self, rt: TaskRuntime, turn: Turn) -> bool:
        try:
            consumed = await self._maybe_llm_reply(rt.task_id, turn.nick, turn.text,
                                                    deadline=turn.deadline, trace_id=turn.trace, cohost=turn)
        except _SpeechDeferred:
            return False
        if consumed:
            rt.cohost.remove(turn.trace)
        return consumed

    async def _main_loop(self, task_id: int) -> None:
        rt = self.runtimes[task_id]
        while task_id in self.runtimes:
            try:
                rt = self.runtimes.get(task_id)
                if rt is None:
                    return
                # 原来是 `await asyncio.sleep(1.0)` 固定轮询：一条弹幕进来平均多等 500ms、
                # 最坏 1000ms 才开始处理，这是「弹幕响应慢」最主要的固定成本。
                # 改成等 buffer 的 Event：push 时立刻醒，超时才按 _idle_wait_seconds 走。
                woke = await self.buffer.wait(task_id, self._idle_wait_seconds(rt))
                rt = self.runtimes.get(task_id)
                if rt is None:
                    return
                rt.woke_by_danmaku = woke
                if self.hub.is_paused(task_id):
                    continue
                self.hub.prune(task_id)
                if self.hub.speaker_count(task_id) == 0:
                    if not rt.speak_sentences and time.time() >= rt.busy_until + rt.cfg.main_loop_interval_seconds:
                        rt.last_main_deadline_attempted = rt.busy_until + rt.cfg.main_loop_interval_seconds
                    continue  # 没有出声端时不消费当前的开播凭证。
                if not self._ready_to_speak(rt):
                    continue
                # 弹幕到达后立即在后台检索、校验、准备音频，不等当前主稿播完才开始处理。
                self._advance_cohost(rt)
                self._schedule_background_prep(rt)
                # 0. 开场白：任务「启动」后的第一条，播完才进入常规调度。
                # 放在占麦判断之前，因为启动那一刻 busy_until 必然为 0（还没有任何一句在播），
                # 而它必须抢在弹幕与主循环话术之前——否则「启动」后观众先听到的是
                # 一句欢迎语或某条主话术，开场白被挤到后面，顺序就错了。
                if rt.opening_pending and time.time() >= rt.busy_until:
                    if await self._tick_opening(task_id):
                        continue
                if time.time() < rt.busy_until:
                    # 上一句还在播：弹幕留在缓冲里等这句说完再处理，否则插话会把主循环话术掐断。
                    # 但唤醒信号已经被 wait() 消费掉了，若缓冲里还压着弹幕，必须用短等
                    # 而不是等满 _idle_wait_seconds（占麦时最多 1 秒），否则每句播完都要
                    # 再空等一轮才看到排队中的弹幕，用户感知就是「播完半天才回」。
                    if self.buffer.pending(task_id):
                        await asyncio.sleep(0.02)
                    continue

                # 0.5 一段话还没念完（逐句下发）：先把下一句接上。
                # 这就是「念长文案时有人提问，不必等整段念完」的落点——句子之间是
                # 唯一的插入点，而它每隔一两秒就出现一次。排队的提问会在这里
                # 先被回答，答完再从下一句继续，段不丢失。
                #
                # 这里必须先放行弹幕再续播，而且要有自限：提问如果检索不到、还要联网查，
                # 最快也要一两秒；这段时间里 busy_until 一直在过去，如果这句提问没被
                # 成功下发（比如被同文案频控拦掉），`pending_chat` 仍然为真，
                # 下一轮就会原地打转、段永远停在两句之间。所以要么真的发出去，
                # 要么本轮把续播放行，不许两者都不做。
                ready_turn = rt.cohost.ready()
                if (ready_turn and rt.cohost.reply_streak >= 2
                        and self.buffer.has_priority_control(task_id, _parse_order_command)):
                    await self._drain_danmaku(task_id)
                    if self.runtimes.get(task_id) is not rt or rt.paused or time.time() < rt.busy_until:
                        continue
                if (ready_turn is not None and not rt.speak_sentences and (rt.anchor_scripts or rt.assistant_scripts)
                        and rt.cohost.sales_due(time.monotonic(), rt.cfg.main_loop_interval_seconds)):
                    # Unrelated questions must not postpone the next single-line sales script forever.
                    await self._tick_main_script(task_id, cohost_sales_turn=True)
                    if time.time() < rt.busy_until:
                        continue
                if ready_turn is not None and not (rt.resume_piece and rt.speak_offset < len(rt.speak_sentences)):
                    if await self._play_cohost(rt, ready_turn):
                        continue
                pending_chat = self._pending_chat_count(rt)
                if rt.speak_sentences and pending_chat and not rt.resume_piece:
                    log.info("句间插话：还有 %d 条提问，段内暂停续播 task=%s",
                             pending_chat, task_id)
                else:
                    await self._continue_sentence(task_id)
                    # 只要抢到了订阅者、队列里还有句子，这一轮就到此为止；
                    # 没抢到（返回 False 或队列已空）就继续往下走，别原地空转。
                if time.time() < rt.busy_until:
                    continue

                # 1. 弹幕关键词触发优先
                self._advance_cohost(rt)  # a chat may have arrived during a boundary check
                await self._drain_danmaku(task_id)

                # 无效弹幕或频控未实际出声时，仍保留原段落，不让新主脚本覆盖未播句。
                if rt.speak_sentences and time.time() >= rt.busy_until:
                    if self.runtimes.get(task_id) is rt and not self.hub.is_paused(task_id):
                        await self._continue_sentence(task_id)
                    continue

                # 2. 报时
                if time.time() < rt.busy_until:
                    continue
                await self._maybe_report_time(task_id)

                # 3. 主循环脚本（按间隔）
                if time.time() < rt.busy_until:
                    continue
                await self._tick_main_script(task_id, yield_to_danmaku=(rt.woke_by_danmaku and not rt.cohost.turns))
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                log.exception("主循环异常 task=%s", task_id)
                await asyncio.sleep(2)

    def _expire_pending_replies(self, rt: TaskRuntime) -> None:
        now = time.monotonic()
        if not rt.pending_replies:
            return
        scope = self._capture_scope(rt)
        for _ in range(len(rt.pending_replies)):
            q = rt.pending_replies.popleft()
            reason = ("session_changed" if q.session_id != rt.session_id else
                      "cohost_scope_changed" if self._invalid_scope(q.capture_scope,scope) else
                      "expired" if q.deadline <= now else "")
            if reason:
                rt.reply_queue_drops[reason] = rt.reply_queue_drops.get(reason, 0) + 1
                if q.trace_id:
                    self.tracer.filtered(rt.task_id, q.trace_id, reason)
            else:
                rt.pending_replies.append(q)

    def _pending_chat_count(self, rt: TaskRuntime) -> int:
        self._expire_pending_replies(rt)
        return len(rt.pending_replies) + self.buffer.pending_chat(rt.task_id)

    def _hold_danmaku_reply(
        self, rt: TaskRuntime, nick: str, text: str, uid: str = "", *, trace_id: str = "", msg_id: str = ""
    ) -> None:
        self._expire_pending_replies(rt)
        if len(rt.pending_replies) >= _PENDING_REPLY_LIMIT:
            rt.reply_queue_drops["overflow"] = rt.reply_queue_drops.get("overflow", 0) + 1
            if trace_id:
                self.tracer.filtered(rt.task_id, trace_id, "pending_overflow")
            log.warning("待答队列已满，丢弃新提问 task=%s limit=%d", rt.task_id, _PENDING_REPLY_LIMIT)
            return
        rt.pending_replies.append(_PendingDanmakuReply(
            nick, text, rt.session_id, time.monotonic() + _PENDING_REPLY_TTL_SECONDS, uid,
            trace_id=trace_id, msg_id=msg_id, capture_scope=self._capture_scope(rt),
        ))
        rt.semantic_due = True

    @staticmethod
    def _question_key(text: str, product: str = "") -> str:
        # Not the first 40 characters: two long asks may differ only in their date or room type.
        return hashlib.sha256(f"{product}|{text.strip()}".encode()).hexdigest()

    def _effective_repeat_window(self, rt: TaskRuntime, key: str) -> float:
        window = float(rt.cfg.chat_repeat_window_seconds or 0.0)
        if window <= 0:
            return 0.0
        reask_cap = float(getattr(self.settings, "danmaku_reask_allow_seconds", 90.0) or 90.0)
        # 未得到已核实答案（fallback）不占用 120s 去重窗口，短防抖后即可重问；
        # 已成功回答的问题也保证 90s 后重问可正常进入。
        if rt.recent_chat_outcome.get(key) in {"fallback", "partial"}:
            return min(window, 30.0)
        return min(window, max(0.0, reask_cap - 0.001))

    def _record_chat_outcome(self, rt: TaskRuntime, key: str, cmd_id: str, outcome: str) -> None:
        if not key or outcome == "failed":
            return
        now_ts = time.time()
        if len(rt.recent_chat) > 200:
            rt.recent_chat.clear()
            rt.recent_chat_outcome.clear()
        rt.recent_chat[key] = now_ts
        rt.recent_chat_outcome[key] = outcome
        if outcome == "fallback" and cmd_id:
            rt.last_fallback_cmd_id = cmd_id
            rt.last_off_library_at = now_ts
        if cmd_id:
            rt.cmd_dedup_key[cmd_id] = (key, now_ts)
            if len(rt.cmd_dedup_key) > 512:
                rt.cmd_dedup_key.pop(next(iter(rt.cmd_dedup_key)))

    def _rollback_chat_cooldown(self, rt: TaskRuntime, cmd_id: str) -> None:
        reserved = rt.cmd_text_reservations.pop(cmd_id, None)
        if reserved:
            self.hub.release_unsent_speak(rt.task_id, *reserved)
        entry = rt.cmd_dedup_key.pop(cmd_id, None)
        if not entry:
            return
        key, ts = entry
        if rt.recent_chat.get(key) == ts:
            rt.recent_chat.pop(key, None)
            rt.recent_chat_outcome.pop(key, None)

    @staticmethod
    def _keep_prepared(rt: TaskRuntime, result: _PreparedReply) -> None:
        # Filtered/coalesced events may never be drained; do not retain their text indefinitely.
        if result.trace_id not in rt.prepared_replies and len(rt.prepared_replies) >= _PENDING_REPLY_LIMIT:
            rt.prepared_replies.pop(next(iter(rt.prepared_replies)))
        rt.prepared_replies[result.trace_id] = result

    def _cancel_prep_tasks(self, rt: TaskRuntime) -> None:
        rt.prep_generation += 1
        for tid, task in list(rt.prep_tasks.items()):
            if not task.done():
                task.cancel()
            if tid:
                self.tracer.prepare_done(rt.task_id, tid, source="cancelled", kind="fallback")
        rt.prep_tasks.clear()
        rt.prepared_replies.clear()

    def _cancel_faq_prewarm(self, rt: TaskRuntime) -> None:
        task = rt.faq_prewarm_task
        rt.faq_prewarm_task = None
        if task and not task.done():
            task.cancel()

    def _voice_pid_for(self, rt: TaskRuntime, role: str) -> str:
        vid = rt.assistant_voice_id if role == Role.ASSISTANT.value else rt.anchor_voice_id
        if vid:
            try:
                with Session(engine) as s:
                    v = s.get(Voice, int(vid))
                if v and v.user_id in (0, rt.user_id) and v.status == "ready" and v.provider_voice_id:
                    return v.provider_voice_id
            except Exception:  # noqa: BLE001
                pass
        return instance_default(self.settings)

    def _faq_cache_key(self, rt: TaskRuntime, sc: Script, text: str, voice_pid: str) -> str:
        from .deps import get_tts

        tts = get_tts()
        scope = f"{self.settings.public_base_url}|u{rt.user_id}"
        version = f"s{sc.id}|v{hashlib.sha1(text.encode('utf-8')).hexdigest()[:10]}"
        return tts.cache_key(text, voice_pid, scope=scope, answer_version=version)

    def _lookup_faq_audio_url(self, rt: TaskRuntime, sc: Script | None, role: str, text: str) -> str | None:
        if sc is None:
            return None
        if getattr(sc, "trigger", "") == TriggerType.KEYWORD.value and rt.faq_audio_cache:
            try:
                pid = self._voice_pid_for(rt, role)
                key = self._faq_cache_key(rt, sc, text, pid)
                cached_url = rt.faq_audio_cache.get(key)
                if cached_url:
                    fname = cached_url.rsplit("/", 1)[-1]
                    if rt.audio_dir and (rt.audio_dir / fname).is_file() and (rt.audio_dir / fname).stat().st_size > 0:
                        return cached_url
                    rt.faq_audio_cache.pop(key, None)
            except Exception:  # noqa: BLE001
                pass
        return self._prefetched_url_for(rt.task_id, sc.id, role, text)

    def _start_faq_prewarm(self, rt: TaskRuntime) -> None:
        if self.grounded.access(rt).active:
            return
        if not getattr(self.settings, "danmaku_faq_prewarm_enabled", False):
            return
        if not rt.audio_dir or rt.paused or rt.waiting_for_live:
            return
        faqs = [
            sc for sc in rt.interrupt_scripts.get(TriggerType.KEYWORD.value, [])
            if getattr(sc, "id", None) and getattr(sc, "text", "")
            and not re.search(r"\{\w+\}", sc.text)
            and len(sc.text) <= 300
        ]
        if not faqs:
            return
        self._cancel_faq_prewarm(rt)
        rt.faq_prewarm_task = self._spawn(self._prewarm_faq_audio(rt, faqs))

    async def _prewarm_faq_audio(self, rt: TaskRuntime, faqs: list[Script]) -> None:
        from .deps import get_tts
        from .tts import write_cached_audio

        limit = max(0, int(getattr(self.settings, "danmaku_faq_prewarm_limit", 30) or 0))
        concurrency = max(1, int(getattr(self.settings, "danmaku_faq_prewarm_concurrency", 2) or 1))
        if limit <= 0 or self.grounded.access(rt).active:
            return
        selected = faqs[:limit]
        skipped_budget = max(0, len(faqs) - len(selected))
        rt.faq_prewarm_stats["queued"] = len(selected)
        rt.faq_prewarm_stats["skipped"] = skipped_budget
        tts = get_tts()
        sem = asyncio.Semaphore(concurrency)

        async def _warm_one(sc: Script) -> None:
            async with sem:
                if self.runtimes.get(rt.task_id) is not rt or rt.paused or self.grounded.access(rt).active:
                    rt.faq_prewarm_stats["skipped"] += 1
                    return
                role = sc.role or Role.ANCHOR.value
                text = library.select_short_answer(sc.text, target_max=60)
                pid = self._voice_pid_for(rt, role)
                stamp = audio_stamp(tts)
                key = self._faq_cache_key(rt, sc, text, pid)
                existing = next((p for p in rt.audio_dir.glob(f"{key}.*") if p.is_file() and p.stat().st_size > 0), None)
                if existing is not None:
                    url = media_url(self.settings.public_base_url, existing.name)
                    rt.faq_audio_cache[key] = url
                    rt.faq_prewarm_stats["hit"] += 1
                    return
                # Count a bounded attempt once, including vendor failures/cancels.
                # Hot reload and pause/resume must not reset the paid-call allowance.
                if key in rt.faq_prewarm_attempts or len(rt.faq_prewarm_attempts) >= limit:
                    rt.faq_prewarm_stats["skipped"] += 1
                    return
                rt.faq_prewarm_attempts.add(key)
                try:
                    audio, ext, _dur = await tts.synthesize_cached(text, pid)
                    if not audio or (hasattr(tts, "actual_signature") and tts.actual_signature().startswith("degraded:")):
                        rt.faq_prewarm_stats["failed"] += 1
                        return
                    if self.runtimes.get(rt.task_id) is not rt or rt.paused or audio_stamp(tts) != stamp:
                        rt.faq_prewarm_stats["skipped"] += 1
                        return
                    target = rt.audio_dir / f"{key}.{ext}"
                    write_cached_audio(target, audio)
                    url = media_url(self.settings.public_base_url, target.name)
                    rt.faq_audio_cache[key] = url
                    rt.faq_prewarm_stats["synthesized"] += 1
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    rt.faq_prewarm_stats["failed"] += 1
                    log.warning("FAQ 预热失败 task=%s script=%s err=%s", rt.task_id, sc.id, type(exc).__name__)

        await asyncio.gather(*(_warm_one(sc) for sc in selected))

    @staticmethod
    def _applicable(rt: TaskRuntime, text: str, sc: Script, **flags) -> tuple[bool, str]:
        # A globally shared script may belong to a different property. It is not
        # a verified local opening/renovation date of this room.
        if (rt.room_id is not None and sc.room_id != rt.room_id
                and library.facets(text) & {"opening_date", "renovation_date"}):
            return False, "room_fact_unverified"
        return library.is_answer_applicable(text, sc.text, keywords=sc.keywords, **flags)

    def _find_verified_answer(
        self, rt: TaskRuntime, text: str, nick: str, *, card: Script | None = None, card_name: str = "",
    ) -> tuple[Script | None, str, str, str]:
        """统一准确度与短答案入口：
        1. 商品卡 exact lookup -> 仍经适用性检查
        2. 已审核 FAQ 关键词命中 -> 经适用性检查
        3. 已审核 FAQ 相似召回 -> 经适用性检查
        4. 主循环短稿（<=60字、<=2句且无严格事实冲突）-> 不得播整段长营销稿
        返回 (script, reply_text, source, reject_reason)。
        """
        def _render(sc: Script) -> str:
            raw = library.select_short_answer(sc.text, target_max=60)
            reply, missing = self.llm.rewrite_variables(raw, {"nickname": nick, "danmaku": text})
            if missing:
                reply = re.sub(r"\s*\{\w+\}", "", reply).strip()
            return reply

        reject_reason = ""
        if card is not None:
            ok, reason = self._applicable(rt, text, card, is_faq=True, is_product_card=True,
            )
            if ok:
                reply = _render(card)
                if reply:
                    return card, reply, "product_card", ""
            else:
                reject_reason = reason

        scripts = rt.interrupt_scripts.get(TriggerType.KEYWORD.value, [])
        faq_pool = [sc for sc in scripts if not live_qa.product(sc)]
        for sc in faq_pool:
            if any(k and k in text for k in (sc.keywords or [])):
                ok, reason = self._applicable(rt, text, sc, is_faq=True,
                )
                if ok:
                    reply = _render(sc)
                    if reply:
                        return sc, reply, "faq", ""
                else:
                    reject_reason = reason

        min_score = float(self.settings.danmaku_library_min_score or 0.45)
        if faq_pool:
            for sc, _score, _kws in library.search(text, faq_pool, min_score=min_score, limit=5):
                ok, reason = self._applicable(rt, text, sc, is_faq=True,
                )
                if ok:
                    reply = _render(sc)
                    if reply:
                        return sc, reply, "faq", ""
                else:
                    reject_reason = reason

        main_pool: list[Script] = []
        main_pool.extend(rt.anchor_scripts)
        main_pool.extend(rt.assistant_scripts)
        for trig, lst in rt.interrupt_scripts.items():
            if trig in (TriggerType.KEYWORD.value, TriggerType.ORDER.value):
                continue
            main_pool.extend(lst)
        if main_pool:
            for sc, _score, _kws in library.search(text, main_pool, min_score=min_score, limit=5):
                ok, reason = self._applicable(rt, text, sc, is_faq=False,
                )
                if ok:
                    reply = _render(sc)
                    if reply:
                        return sc, reply, "main_short", ""
                else:
                    reject_reason = reason
        return None, "", "", reject_reason

    def _schedule_background_prep(self, rt: TaskRuntime) -> None:
        """在当前句子播放期间并行准备待答咨询（检索、校验、合成音频）。"""
        if self.grounded.access(rt).active:
            return
        if rt.paused or self.hub.is_paused(rt.task_id) or rt.waiting_for_live:
            return
        if not self.settings.danmaku_warm_synthesize and not rt.interrupt_scripts.get(TriggerType.KEYWORD.value):
            return
        gen = rt.prep_generation
        session_id = rt.session_id
        # 优先准备已入 pending_replies 的，其次 peek buffer.chat 队头
        candidates: list[tuple[str, str, str, str]] = []
        for q in list(rt.pending_replies)[:4]:
            if q.trace_id:
                candidates.append((q.trace_id, q.nickname, q.text, q.uid))
        for ev in self.buffer.peek_chat(rt.task_id, limit=4):
            tid = str(ev.get("trace_id") or "")
            if not tid:
                mid = str(ev.get("msg_id") or "")
                if mid:
                    tid = make_trace_id(rt.task_id, mid)
            text = str(ev.get("content") or "")
            nick = str(ev.get("nickname") or "")
            if not tid or _is_operator_chat(nick, text) or not _looks_like_question(text):
                continue
            candidates.append((tid, nick, text, live_qa.viewer(ev)))

        for tid, nick, text, uid in candidates:
            if compound_qa.request(text):
                # Never warm an ordinary, single-topic answer for this message.
                continue
            if tid in rt.prepared_replies or tid in rt.prep_tasks:
                continue
            if len(rt.prep_tasks) >= 4:
                break
            self.tracer.prepare_started(rt.task_id, tid)
            t = self._spawn(self._prepare_reply_task(rt, gen, session_id, tid, nick, text, uid))
            rt.prep_tasks[tid] = t

    async def _prepare_reply_task(
        self, rt: TaskRuntime, gen: int, session_id: int, trace_id: str, nick: str, text: str, uid: str,
    ) -> None:
        timeout_s = max(0.2, float(getattr(self.settings, "danmaku_prepare_timeout_seconds", 4.0) or 4.0))

        def _valid() -> bool:
            cur = self.runtimes.get(rt.task_id)
            return (
                cur is rt and cur.prep_generation == gen and cur.session_id == session_id
                and not self.grounded.access(cur).active and not cur.paused and not self.hub.is_paused(rt.task_id)
            )

        try:
            async def _work() -> _PreparedReply:
                cards = [sc for sc in rt.interrupt_scripts.get(TriggerType.KEYWORD.value, []) if live_qa.product(sc)]
                name, card = rt.conversation.lookup(cards, text, uid, time.monotonic()) if cards else ("", None)
                sc, reply, source, _reason = self._find_verified_answer(rt, text, nick, card=card, card_name=name)
                if sc is not None and reply:
                    from .deps import get_tts
                    role = sc.role or rt.current_role
                    revision = audio_revision(get_tts())
                    url = self._lookup_faq_audio_url(rt, sc, role, reply)
                    if url and source == "faq":
                        source = "faq_cache"
                    elif not url and self.settings.danmaku_warm_synthesize and rt.audio_dir and len(reply) <= 300:
                        url = await self._warm_synthesize(
                            rt.task_id,
                            {"text": reply, "voice_id": rt.assistant_voice_id if role == Role.ASSISTANT.value else rt.anchor_voice_id},
                            expected_runtime=rt,
                        )
                    return _PreparedReply(
                        trace_id=trace_id, nickname=nick, question=text,
                        session_id=session_id, prep_generation=gen,
                        reply=reply, script_id=sc.id, role=role, audio_url=url, audio_revision=revision,
                        source=source, kind="faq", ready_at=time.monotonic(),
                    )
                if is_property_question(text) or library.facets(text) & {"opening_date", "renovation_date"}:
                    return _PreparedReply(
                        trace_id=trace_id, nickname=nick, question=text,
                        session_id=session_id, prep_generation=gen,
                        reply=_compose_property_unknown(text),
                        role=rt.current_role, source="unknown", kind="fallback", mode="property_unknown",
                        ready_at=time.monotonic(),
                    )
                return _PreparedReply(
                    trace_id=trace_id, nickname=nick, question=text,
                    session_id=session_id, prep_generation=gen,
                    reply="", role=rt.current_role, source="", kind="complex", ready_at=time.monotonic(),
                )

            if not _valid():
                return
            prep = await asyncio.wait_for(_work(), timeout=timeout_s)
            if not _valid():
                return
            self._keep_prepared(rt, prep)
            if prep.reply:
                self.tracer.prepare_done(rt.task_id, trace_id, source=prep.source, kind=prep.kind)
        except asyncio.TimeoutError:
            if not _valid():
                return
            rt.prep_timeout_drops += 1
            self._keep_prepared(rt, _PreparedReply(
                trace_id=trace_id, nickname=nick, question=text,
                session_id=session_id, prep_generation=gen,
                reply=_compose_unknown(text), role=rt.current_role,
                source="timeout", kind="fallback", mode="timeout",
                ready_at=time.monotonic(), timed_out=True,
            ))
            self.tracer.prepare_done(rt.task_id, trace_id, source="timeout", kind="fallback")
        except asyncio.CancelledError:
            return
        finally:
            if rt.prep_tasks.get(trace_id) is asyncio.current_task():
                rt.prep_tasks.pop(trace_id, None)

    async def _semantic_batch(self, rt: TaskRuntime) -> None:
        if not rt.semantic_due:
            return
        rt.semantic_due = False
        if (self.grounded.access(rt).active or not self.settings.danmaku_semantic_merge or not rt.cfg.chat_repeat_window_seconds
                or not isinstance(self.platform, LocalPlatformCapabilities)):
            return
        names = {live_qa.product(sc) for sc in rt.interrupt_scripts.get(TriggerType.KEYWORD.value, [])} - {""}
        candidates = [q for q in rt.pending_replies
                      if live_qa.merge_candidate(q.text) and not is_property_question(q.text)
                      and not any(name in q.text for name in names)][:8]
        if len(candidates) < 2:
            return
        texts = [q.text for q in candidates]
        try:
            groups = await asyncio.wait_for(self.llm.semantic_groups(texts), timeout=1.5)
        except Exception as error:
            log.info("语义合并未采用 task=%s reason=%s", rt.task_id, type(error).__name__)
            return
        if self.runtimes.get(rt.task_id) is not rt or self.hub.is_paused(rt.task_id):
            return
        self._expire_pending_replies(rt)
        for i in sorted(live_qa.duplicate_indices(texts, groups), reverse=True):
            if candidates[i] in rt.pending_replies and candidates[groups[i]] in rt.pending_replies:
                rt.pending_replies.remove(candidates[i])
                rt.conversation.merged += 1

    async def _drain_pending_reply(self, rt: TaskRuntime) -> None:
        await self._semantic_batch(rt)
        if self.runtimes.get(rt.task_id) is not rt:
            return
        self._expire_pending_replies(rt)
        if not rt.pending_replies or self.hub.is_paused(rt.task_id) or time.time() < rt.busy_until:
            return
        now = time.monotonic()
        q = min(rt.pending_replies, key=lambda item: rt.conversation.priority(
            item.uid, item.text, now, now + _PENDING_REPLY_TTL_SECONDS - item.deadline))
        before = rt.answered_realtime + rt.answered_from_library + rt.answered_from_web + rt.spoken_fallback + rt.answered_partial
        try:
            consumed = await self._maybe_llm_reply(
                rt.task_id, q.nickname, q.text, deadline=q.deadline, trace_id=q.trace_id,
            )
        except _SpeechDeferred:
            consumed = False
        current = self.runtimes.get(rt.task_id)
        if current is not None and current.pending_replies is rt.pending_replies:
            if consumed and q in current.pending_replies:
                current.pending_replies.remove(q)
                after = current.answered_realtime + current.answered_from_library + current.answered_from_web + current.spoken_fallback + current.answered_partial
                if after > before:
                    current.conversation.remember(q.uid, time.monotonic())
            self._expire_pending_replies(current)

    async def _drain_danmaku(self, task_id: int) -> None:
        rt = self.runtimes[task_id]
        prev_session = rt.conversation.session
        rt.conversation.enter(rt.session_id)
        if prev_session != -1 and prev_session != rt.session_id:
            # 场次切换：立即取消上一场准备任务，禁止旧答案迟到播报
            self._cancel_prep_tasks(rt)
        if self.hub.is_paused(task_id) or time.time() < rt.busy_until:
            return
        self._expire_pending_replies(rt)
        if rt.pending_replies:
            # 上轮已通过去重的提问优先补答，不送回原始队列重新过滤。
            await self._drain_pending_reply(rt)
            return
        items = self.buffer.snapshot_and_clear(task_id)
        if not items:
            return
        scripts = rt.interrupt_scripts.get(TriggerType.KEYWORD.value, [])
        cards = [sc for sc in scripts if live_qa.product(sc)]
        keyword_scripts = [sc for sc in scripts if not live_qa.product(sc)]
        # 先按事件类型排，提问考虑购买意向和近期是否已答，同分保持 FIFO。
        batch_now = time.time()
        candid = []
        for event in items:
            arrived_at = _welcome_received_at(event, batch_now)
            if arrived_at is not None and batch_now - arrived_at >= _WELCOME_MAX_AGE_SECONDS:
                rt.expired_welcomes += 1
                continue
            candid.append(event)
        items = candid
        now = time.monotonic()
        items.sort(key=lambda event: (_danmaku_weight(event),
                   rt.conversation.priority(live_qa.viewer(event), event.get("content") or "", now)
                   if event.get("msg_type") == "chat" else -(_welcome_received_at(event, batch_now) or 0.0)))
        if rt.cfg.chat_repeat_window_seconds > 0 and not self.grounded.access(rt).active:
            protected = {uid for uid, (at, name) in rt.conversation.recent.items()
                         if cards and name and now - at < 60}
            items = _group_common_questions(items, keyword_scripts, protected)
        batch_counts: dict[str, int] = {}
        for ev in items:
            if ev.get("msg_type") == "chat":
                k = str(ev.get("content") or "").strip()
                batch_counts[k] = batch_counts.get(k, 0) + 1
        answered_batch_keys: set[tuple[str, str]] = set()
        for idx, ev in enumerate(items):
            current = self.runtimes.get(task_id)
            if current is None or current.send_lock is not rt.send_lock:
                return
            rt = current
            if self.hub.is_paused(task_id) or time.time() < rt.busy_until:
                self.buffer.requeue(task_id, items[idx:])
                return
            if self._invalid_scope(ev.get("_capture_scope"), self._capture_scope(rt)):
                self.tracer.filtered(task_id, ev.get("trace_id", ""), "cohost_scope_changed")
                continue
            t = ev["msg_type"]
            if rt.pending_replies and t != "chat":
                self.buffer.requeue(task_id, items[idx:])
                await self._drain_pending_reply(rt)
                return
            nick = ev.get("nickname", "")
            msg_id = str(ev.get("msg_id") or "")
            trace_id = str(ev.get("trace_id") or "")
            if not trace_id and msg_id:
                trace_id = self.tracer.capture(
                    task_id, msg_id, msg_type=t, content_len=len(str(ev.get("content") or "")),
                    captured_at=ev.get("ts") if isinstance(ev.get("ts"), (int, float)) else None,
                )
            if t == "member":
                arrived_at = _welcome_received_at(ev, batch_now)
                session_id = rt.session_id
                sent = await self._fire_interrupt(
                    task_id, TriggerType.WELCOME.value, {"nickname": nick}, arrived_at=arrived_at,
                )
                if sent and arrived_at is not None:
                    current = self.runtimes.get(task_id)
                    if current is not None and current.send_lock is rt.send_lock and current.session_id == session_id:
                        tail = []
                        for waiting in items[idx + 1:]:
                            seen = _welcome_received_at(waiting, batch_now)
                            if seen is not None and seen <= arrived_at:
                                current.coalesced_welcomes += 1
                            else:
                                tail.append(waiting)
                        self.buffer.requeue(task_id, tail)
                    return
            elif t == "follow" or ev.get("meta", {}).get("action") == "follow":
                await self._fire_interrupt(task_id, TriggerType.FOLLOW.value, {"nickname": nick})
            elif t in ("like", "gift"):
                trig = TriggerType.LIKE.value if t == "like" else TriggerType.GIFT.value
                await self._fire_interrupt(task_id, trig, {"nickname": nick, "content": ev.get("content", "")})
            elif t == "chat":
                text = ev.get("content", "")
                if _is_operator_chat(nick, text):
                    log.debug("跳过对方客服答复 task=%s trace=%s", task_id, trace_id)
                    if trace_id:
                        self.tracer.filtered(task_id, trace_id, "operator_reply")
                    continue
                if await self._try_order_command(task_id, nick, text):
                    continue
                uid = live_qa.viewer(ev)
                name, card = rt.conversation.lookup(cards, text, uid, time.monotonic()) if cards else ("", None)
                if not card and not _looks_like_question(text):
                    log.debug("跳过非提问 chat task=%s trace=%s", task_id, trace_id)
                    if trace_id:
                        self.tracer.filtered(task_id, trace_id, "not_question")
                    continue
                # Never throw away an entire batch of genuine repeated questions.
                # Keep one copy; for product-context follow-ups keep distinct products.
                batch_key = (text.strip(), str(card.id) if card else name or "")
                clear_question = any(h in text for h in _STRONG_QUESTION_HINTS) or "？" in text or "?" in text or (
                    len(text.strip()) <= 20 and _SHORT_INQUIRY_RE.search(text) is not None)
                duplicate_in_batch = batch_key in answered_batch_keys
                if batch_counts.get(text.strip(), 0) >= 3 and duplicate_in_batch and clear_question:
                    if trace_id:
                        self.tracer.filtered(task_id, trace_id, "merged_batch_question")
                    continue
                if not card and batch_counts.get(text.strip(), 0) >= 3 and not clear_question and not _COMMON_QUESTION.fullmatch(text.strip()):
                    log.debug("跳过刷屏文案 task=%s trace=%s", task_id, trace_id)
                    if trace_id:
                        self.tracer.filtered(task_id, trace_id, "batch_spam")
                    continue
                answered_batch_keys.add(batch_key)
                key = self._question_key(text, str(card.id) if card else name or "")
                now_ts = time.time()
                last_same = rt.recent_chat.get(key, 0.0)
                eff_window = self._effective_repeat_window(rt, key)
                if eff_window > 0 and last_same and now_ts - last_same < eff_window:
                    log.debug("跳过重复文案 task=%s trace=%s window=%.1f", task_id, trace_id, eff_window)
                    if trace_id:
                        self.tracer.filtered(task_id, trace_id, "repeat_window")
                    continue
                if self.grounded.access(rt).active or compound_qa.request(text):
                    self._hold_danmaku_reply(rt, nick, text, uid, trace_id=trace_id, msg_id=msg_id)
                    continue
                # 关键词命中与商品卡统一经过答案适用性检查，禁止仅凭关键词子串直接误播。
                direct: Script | None = None
                direct_source = ""
                if card is not None:
                    ok, _reason = self._applicable(rt, text, card, is_faq=True, is_product_card=True,
                    )
                    if ok:
                        direct = card
                        direct_source = "product_card"
                if direct is None:
                    for sc in keyword_scripts:
                        if any(k and k in text for k in (sc.keywords or [])):
                            ok, _reason = self._applicable(rt, text, sc, is_faq=True,
                            )
                            if ok:
                                direct = sc
                                direct_source = "faq"
                                break
                if direct:
                    short_text = library.select_short_answer(direct.text, target_max=60)
                    merged = {"time": datetime.now().strftime("%H点%M分"), "nickname": nick, "danmaku": text}
                    rendered, missing = self.llm.rewrite_variables(short_text, merged)
                    if missing:
                        rendered = re.sub(r"\s*\{\w+\}", "", rendered).strip()
                    if rendered:
                        role = direct.role or rt.current_role
                        url = self._lookup_faq_audio_url(rt, direct, role, rendered)
                        prepared = rt.prepared_replies.pop(trace_id, None)
                        if (prepared is not None and prepared.script_id == direct.id
                                and prepared.prep_generation == rt.prep_generation and prepared.session_id == rt.session_id
                                and prepared.role == role and prepared.reply == rendered):
                            url = url or prepared.current_audio()
                        outstanding = rt.prep_tasks.pop(trace_id, None)
                        if outstanding and not outstanding.done():
                            outstanding.cancel()
                        if url and direct_source == "faq":
                            direct_source = "faq_cache"
                        if trace_id:
                            self.tracer.prepare_done(task_id, trace_id, source=direct_source, kind="faq")
                        def current_legacy():
                            current = self.runtimes.get(task_id)
                            return rt if (current is rt and not rt.paused and not self.hub.is_paused(task_id)
                                          and not self.grounded.access(rt).active) else None
                        try:
                            sent = await self._emit_speak(
                                task_id, direct.id, role, direct.trigger, rendered,
                                audio_url=url, answer_to=nick, trace_id=trace_id,
                                send_check=current_legacy, dedup_key=key, dedup_outcome="answered",
                            )
                        except _SpeechDeferred:
                            self.buffer.requeue(task_id,items[idx:])
                            return

                        if sent is not None:
                            rt.answered_from_library += 1
                            rt.conversation.remember(uid, time.monotonic(), name)
                            if card and direct is card:
                                rt.conversation.product_hits += 1
                    else:
                        self._hold_danmaku_reply(rt, nick, text, uid, trace_id=trace_id, msg_id=msg_id)
                else:
                    # 仅在待答成功下发后记录 dedup 冷却，失败/播放错误不消耗冷却。
                    self._hold_danmaku_reply(rt, nick, text, uid, trace_id=trace_id, msg_id=msg_id)
        current = self.runtimes.get(task_id)
        if current is not None and current.send_lock is rt.send_lock:
            await self._drain_pending_reply(current)

    async def _try_order_command(self, task_id: int, nick: str, text: str) -> bool:
        """试着把这条弹幕当成互动口令回应；返回 True 表示「已消费」，调用方不再往下走。

        话术库里的配法：trigger=order，keywords 写口令值（「1」「2」都行，
        写「扣1」也认——两边都过同一条归一化），text 写该口令对应的回应。

        返回 True 的两种情况都是「这条弹幕已经被口令机制接管」：
        ① 真的播了一句；② 命中节流/占麦，这轮先不播。
        若返回 False，说明它不是口令（或是本任务没配的口令值），交给后面的提问/关键词分支。
        """
        rt = self.runtimes.get(task_id)
        if rt is None:
            return False
        order_scripts = rt.interrupt_scripts.get(TriggerType.ORDER.value, [])
        if not order_scripts:
            return False
        value = _parse_order_command(text)
        if not value:
            return False
        target = None
        for sc in order_scripts:
            # 话术库里口令值可能写成「1」「扣1」「扣个1」，两边都走同一条归一化再比。
            for kw in (sc.keywords or []):
                if kw and _parse_order_command(str(kw)) == value:
                    target = sc
                    break
            if target is not None:
                break
        if target is None:
            # 口令值不在本任务配的范围内（观众打的「5」），不是提问也不是关键词命中，
            # 放它继续往下走会被当成普通 chat 送进 LLM 现编。
            log.debug("未配置的口令 task=%s value=%s", task_id, value)
            return True
        now = time.time()
        gap = float(rt.cfg.order_min_interval_seconds or 0)
        last = rt.last_order.get(value, 0.0)
        if gap > 0 and last and now - last < gap:
            log.debug("口令节流 task=%s value=%s", task_id, value)
            return True
        if now < rt.busy_until:
            # 正在念上一句：这条口令不播，但也不该洩到提问分支去。
            return True
        rt.last_order[value] = now
        if len(rt.last_order) > 50:
            rt.last_order.clear()
            rt.last_order[value] = now
        log.info("口令命中 task=%s value=%s nick=%s script=%s", task_id, value, nick, target.id)
        if await self._speak_script(task_id, target, {"nickname": nick, "danmaku": text, "order": value}):
            rt.answered_from_library += 1
        return True

    def _library_candidates(self, rt: TaskRuntime) -> list[Script]:
        """可用来回答弹幕的话术池：所有已启用脚本，主播/助播主话术优先。

        为什么要带上 interrupt 脚本：关键词脚本本身就是「针对某类问题准备好的回答」，
        它当然也能回答被检索到的近似提问。
        """
        pool: list[Script] = []
        pool.extend(rt.interrupt_scripts.get(TriggerType.KEYWORD.value, []))
        pool.extend(rt.anchor_scripts)
        pool.extend(rt.assistant_scripts)
        for trigger, lst in rt.interrupt_scripts.items():
            # 口令话术不参与库检索：它回答的是「哪一个口令」，不是某个问题。
            # 放进候选池后，「1」这类单字文本极易被相似度误命中，
            # 变成观众随便问一句就播「扣 1 的朋友看这边」。
            if trigger == TriggerType.ORDER.value:
                continue
            pool.extend(lst)
        seen: set[int] = set()
        out: list[Script] = []
        for sc in pool:
            if sc.id in seen or live_qa.product(sc):
                continue
            seen.add(sc.id)
            out.append(sc)
        return out

    async def _maybe_llm_reply(
        self, task_id: int, nick: str, text: str, *, deadline: float | None = None, trace_id: str = "",
        cohost: Turn | None = None,
    ) -> bool:
        """返回是否已处理；中途暂停则保留原待答，过期/换场由队列丢弃并计数。"""
        origin = self.runtimes.get(task_id)
        if origin is None:
            return False
        session_id = origin.session_id
        generation = origin.prep_generation
        initial_grant = self.grounded.access(origin)
        dedup_key = self._question_key(text)

        def same_runtime() -> TaskRuntime | None:
            current = self.runtimes.get(task_id)
            if current is origin and current.prep_generation == generation and current.session_id == session_id:
                return current
            return None

        def ready(*, own_cmd_id=None) -> TaskRuntime | None:
            current = same_runtime()
            if current is None or current.paused or self.hub.is_paused(task_id):
                return None
            if self.grounded.access(current) != initial_grant:
                return None
            if cohost and (current.cohost.turns.get(cohost.trace) is not cohost
                           or cohost.grant != self.grounded.access(current)):
                return None
            if deadline is not None and (time.monotonic() >= deadline or (
                    time.time() < current.busy_until and (own_cmd_id is None or current.current_cmd_id != own_cmd_id))):
                return None
            return current

        send_check = ready
        approval_options = {}
        if cohost is not None:
            async def still_approved():
                try:
                    stamp = await asyncio.to_thread(self.grounded.approval_stamp, origin)
                except (OSError, ValueError, TypeError, RuntimeError):
                    stamp = None
                if stamp != cohost.approval or stamp is None:
                    # Keep the question, not this answer. Refresh with the original TTL.
                    if origin.cohost.turns.get(cohost.trace) is cohost:
                        if cohost.worker and not cohost.worker.done():
                            cohost.worker.cancel()
                        cohost.worker = cohost.result = cohost.approval = cohost.audio_url = None
                    return False
                return True
            approval_options["approval_check"] = still_approved

        async def speak_unknown(reply: str, mode: str) -> bool:
            current = ready()
            if current is None:
                return False
            now = time.time()
            gap = current.cfg.danmaku_off_library_seconds
            limited = gap > 0 and current.last_off_library_at and now - current.last_off_library_at < gap
            reason = "fallback_cooldown"
            if mode == "grounded_unknown" and gap > 0:
                # Different missing facts deserve separate acknowledgements. Never
                # let one unknown silence the whole room; still cap a burst at three.
                current.grounded_fallbacks = {k:v for k,v in current.grounded_fallbacks.items()
                                              if k[0] == session_id and now-v < gap}
                key = (session_id,reply)
                limited = key in current.grounded_fallbacks or len(current.grounded_fallbacks) >= 3
                reason = "same_missing_fact" if key in current.grounded_fallbacks else "missing_fact_burst_limit"
            if not reply or limited:
                if cohost is not None and (not await still_approved() or ready() is None):
                    return False
                if trace_id:
                    self.tracer.filtered(task_id, trace_id, reason if limited else "empty_fallback")
                self._note_unanswered(current, nick, text, mode, spoke=False)
                return True
            sent = await self._emit_speak(
                task_id, None, Role.ASSISTANT.value if mode == "grounded_unknown" else current.current_role,
                TriggerType.KEYWORD.value, reply, answer_to=nick, send_check=send_check, trace_id=trace_id,
                dedup_key=dedup_key, dedup_outcome="fallback", **approval_options,
            )
            current = same_runtime()
            if current is not None:
                if sent is not None:
                    current.spoken_fallback += 1
                    if mode == "grounded_unknown" and gap > 0:
                        current.grounded_fallbacks[(session_id,reply)] = now
                self._note_unanswered(current, nick, text, mode, spoke=sent is not None)
            return True

        rt = ready()
        if rt is None:
            return False

        if self.grounded.access(rt).active:
            if trace_id and cohost is None:
                self.tracer.prepare_started(task_id, trace_id)
            result = cohost.result if cohost is not None else await self.grounded.answer(rt, text, deadline=deadline)
            if result is None:
                return False
            if ready() is None:
                return False
            has_web = any(ev.source == "web" for ev in result.evidence)
            if trace_id and cohost is None:
                self._trace_grounded_ready(task_id, trace_id, result)
            if result.status == "unknown":
                return await speak_unknown(result.text,"grounded_unknown")
            audio_url = None
            if cohost is not None and cohost.audio_url and cohost.voice == rt.assistant_voice_id:
                from .deps import get_tts
                if cohost.audio_revision == audio_revision(get_tts()):
                    audio_url = cohost.audio_url
            sent = await self._emit_speak(
                task_id, None, Role.ASSISTANT.value, TriggerType.KEYWORD.value, result.text,
                audio_url=audio_url, **approval_options,
                answer_to=nick, send_check=send_check, trace_id=trace_id, dedup_key=dedup_key,
                dedup_outcome="partial" if result.status == "partial" else "answered",
            )
            cur = same_runtime()
            if cur is not None:
                if sent is None:
                    self._note_unanswered(cur,nick,text,"silent",spoke=False)
                elif result.status == "partial":
                    cur.answered_partial += 1
                    self._note_unanswered(cur,nick,text,"grounded_partial",spoke=True)
                elif has_web:
                    cur.answered_from_web += 1
                else:
                    cur.answered_from_library += 1
            return True

        req = compound_qa.request(text)
        if req:
            # One command for all independent parts. Only scoped, static FAQ content
            # may answer them. Do not send missing facts to search or a model.
            result = compound_qa.resolve(req, rt.interrupt_scripts.get(TriggerType.KEYWORD.value, []),
                                         rt.room_id, rt.user_id)
            kind = {"complete": "faq", "partial": "partial", "unknown": "fallback"}[result.status]
            if trace_id:
                self.tracer.prepare_started(task_id, trace_id)
                self.tracer.prepare_done(task_id, trace_id, source="compound_" + result.status, kind=kind)
            if result.status == "unknown":
                return await speak_unknown(result.text, "compound_unknown")
            sent = await self._emit_speak(
                task_id, None, rt.current_role, TriggerType.KEYWORD.value, result.text,
                answer_to=nick, send_check=send_check, trace_id=trace_id, dedup_key=dedup_key,
                dedup_outcome="partial" if result.missing else "answered",
            )
            current = same_runtime()
            if current is not None:
                if sent is None:
                    self._note_unanswered(current, nick, text, "silent", spoke=False)
                elif result.missing:
                    current.answered_partial += 1
                    self._note_unanswered(current, nick, text, "compound_partial", spoke=True)
                else:
                    current.answered_from_library += 1
            return True

        # 若后台并行准备已就绪且代次/场次一致，直接 0ms 下发，不重复检索/合成。
        if trace_id and (prep := rt.prepared_replies.pop(trace_id, None)) is not None:
            if prep.session_id == session_id and prep.prep_generation == rt.prep_generation and prep.reply:
                if prep.kind == "faq" and prep.script_id is not None:
                    sent = await self._emit_speak(
                        task_id, prep.script_id, prep.role or rt.current_role, TriggerType.KEYWORD.value,
                        prep.reply, audio_url=prep.current_audio(), answer_to=nick, send_check=send_check,
                        trace_id=trace_id, dedup_key=dedup_key, dedup_outcome="answered",
                    )
                    current = same_runtime()
                    if current is not None:
                        if sent is not None:
                            current.answered_from_library += 1
                        else:
                            self._note_unanswered(current, nick, text, "silent", spoke=False)
                    return True
                if prep.kind == "fallback":
                    return await speak_unknown(prep.reply, prep.mode or "unknown")

        if trace_id:
            self.tracer.prepare_started(task_id, trace_id)
        sc, reply, source, _reject = self._find_verified_answer(rt, text, nick)
        if sc is not None and reply:
            role = sc.role or rt.current_role
            url = self._lookup_faq_audio_url(rt, sc, role, reply)
            if url and source == "faq":
                source = "faq_cache"
            if trace_id:
                self.tracer.prepare_done(task_id, trace_id, source=source, kind="faq")
            log.info("弹幕命中话术库 task=%s source=%s -> script=%s", task_id, source, sc.id)
            sent = await self._emit_speak(
                task_id, sc.id, role, TriggerType.KEYWORD.value, reply,
                audio_url=url, answer_to=nick, send_check=send_check,
                trace_id=trace_id, dedup_key=dedup_key, dedup_outcome="answered",
            )
            current = same_runtime()
            if current is not None:
                if sent is not None:
                    current.answered_from_library += 1
                else:
                    self._note_unanswered(current, nick, text, "silent", spoke=False)
            return True

        # 自家参数只有自己的资料可信；不能把别家的搜索结果或模型猜测当成真值。
        if is_property_question(text) or library.facets(text) & {"opening_date", "renovation_date"}:
            if trace_id:
                self.tracer.prepare_done(task_id, trace_id, source="unknown", kind="fallback")
            return await speak_unknown(_compose_property_unknown(text), "property_unknown")

        # 只提供经适用性过滤的相关参考，避免把无关主稿或其他观众的说法当成事实。
        pool = self._library_candidates(rt)
        refs = [
            cand.text for cand, _, _ in library.search(text, pool, min_score=0.12, limit=4)
            if library.is_answer_applicable(text, cand.text, keywords=cand.keywords, is_faq=cand.trigger == TriggerType.KEYWORD.value)[0]
        ]
        context = [{"content": text}]
        if refs:
            context.append({"content": "参考话术：" + " / ".join(refs)})
        facts = ""
        found = []
        searched = rt.cfg.danmaku_websearch and self.search.enabled()
        timeout = max(0.2, float(getattr(self.settings, "danmaku_prepare_timeout_seconds", 4.0)))
        until = asyncio.get_running_loop().time() + timeout
        if searched:
            try:
                async with asyncio.timeout_at(until):
                    found = await self.search.search(text, limit=self.search.limit())
            except TimeoutError:
                if trace_id:
                    self.tracer.prepare_done(task_id, trace_id, source="timeout", kind="fallback")
                return await speak_unknown(_compose_unknown(text), "timeout")
            facts = format_facts(found)
        rt = ready()
        if rt is None:
            return False
        variables = {"nickname": nick, "danmaku": text}
        if facts:
            variables["_facts"] = facts
        try:
            async with asyncio.timeout_at(until):
                result = await self.platform.answer_question(
                    industry=rt.industry, role=rt.current_role, trigger="keyword",
                    context=context, variables=variables, max_candidates=1,
                )
        except TimeoutError:
            if trace_id:
                self.tracer.prepare_done(task_id, trace_id, source="timeout", kind="fallback")
            return await speak_unknown(_compose_unknown(text), "timeout")
        rt = ready()
        if rt is None:
            return False
        is_mock = result.provider == "mock"
        if result.candidates and not (is_mock or result.degraded):
            if trace_id:
                self.tracer.prepare_done(task_id, trace_id, source="llm", kind="complex")
            sent = await self._emit_speak(
                task_id, None, rt.current_role, TriggerType.KEYWORD.value, result.candidates[0],
                answer_to=nick, send_check=send_check, trace_id=trace_id,
                dedup_key=dedup_key, dedup_outcome="answered",
            )
            current = same_runtime()
            if current is not None:
                if sent is not None:
                    current.answered_realtime += 1
                else:
                    self._note_unanswered(current, nick, text, "silent", spoke=False)
            return True

        web_reply = _compose_from_facts(text, found) if facts else ""
        if web_reply:
            if trace_id:
                self.tracer.prepare_done(task_id, trace_id, source="web", kind="complex")
            sent = await self._emit_speak(
                task_id, None, rt.current_role, TriggerType.KEYWORD.value, web_reply,
                answer_to=nick, send_check=send_check, trace_id=trace_id,
                dedup_key=dedup_key, dedup_outcome="answered",
            )
            current = same_runtime()
            if current is not None:
                if sent is not None:
                    current.answered_from_web += 1
                else:
                    self._note_unanswered(current, nick, text, "silent", spoke=False)
            return True

        if trace_id:
            self.tracer.prepare_done(task_id, trace_id, source="unknown", kind="fallback")
        # mock 候选只允许诚实兜底；上游降级/空响应不宣称已回答，也不捏造事实。
        if not searched and is_mock and result.candidates:
            return await speak_unknown(result.candidates[0], "template")
        mode = "no_facts" if searched else "template" if result.degraded else "unknown"
        return await speak_unknown(_compose_unknown(text), mode)

    def _note_unanswered(self, rt: TaskRuntime, nick: str, text: str, mode: str, spoke: bool) -> None:
        """登记待补知识（内存计数 + 有活跃场次时落库）。"""
        rt.pending_knowledge += 1
        sid = rt.session_id
        if not sid:
            return
        rt.unanswerable += 1
        up = unanswered

        async def _write() -> None:
            await asyncio.to_thread(up.record, sid, rt.task_id, rt.user_id, text, nick, mode, spoke)

        self._spawn(_write())

    async def _maybe_report_time(self, task_id: int) -> None:
        rt = self.runtimes[task_id]
        now = time.time()
        if rt.cfg.report_time_interval_seconds <= 0 or now - rt.last_report_time < rt.cfg.report_time_interval_seconds:
            return
        # 弹幕优先：缓冲里还有没处理的弹幕时，报时让路。
        # 不让路的话，报时那句会占住麦（`busy_until` 推到这句时长之后），
        # 观众看到的顺序就变成「先报了时，才回答我刚才问的问题」，而且要多等一整句。
        # 这里不更新 last_report_time，等弹幕清空后的下一轮再报——报时晚几十秒无所谓。
        pending = self.buffer.pending(task_id) + len(rt.pending_replies)
        if pending:
            log.info("报时让路：缓冲区还有 %d 条弹幕 task=%s", pending, task_id)
            return
        rt.last_report_time = now
        scripts = rt.interrupt_scripts.get(TriggerType.REPORT_TIME.value, [])
        if scripts:
            await self._speak_script(task_id, scripts[0], {})
        else:
            now_str = datetime.now().strftime("%H点%M分")
            await self._emit_speak(task_id, None, rt.current_role, TriggerType.REPORT_TIME.value, f"现在是{now_str}，感谢宝子们一直陪伴～")

    async def _tick_opening(self, task_id: int) -> bool:
        """播开场白。返回 True 表示这一轮被开场白占用了（调用方应继续等下一轮）。

        开场白与常规话术的三点不同，都是「不能混用」的硬要求：
        1. 不受同文案频控约束——任务刚启动、上一轮播过同一句又立刻停止再启动时，
           `allow_speak` 会把开场白拦掉，用户看到的就是「点了启动没反应」；
        2. 不参与段落拼接——开场白是一条完整的开场，拼上后续话术会把自我介绍截成半句；
        3. 全部播完才放行——库里可能配了多条开场白，按优先级顺序逐条播完，
           中间不插播主话术（弹幕照常排队等开场白说完）。

        库里没有开场白时直接返回 False 并清掉 pending：任务照常从常规话术开始，
        不能因为「没配开场白」就卡在空转里。
        """
        rt = self.runtimes.get(task_id)
        if rt is None:
            return False
        pool = rt.opening_scripts
        if not pool:
            rt.opening_pending = False
            log.info("任务 %s 未配置开场白（trigger=opening），直接进入常规调度", task_id)
            return False
        if rt.opening_cursor >= len(pool):
            rt.opening_pending = False
            log.info("任务 %s 开场白播完（共 %d 条），进入常规调度", task_id, len(pool))
            return False
        sc = pool[rt.opening_cursor]
        rt.opening_cursor += 1
        # 变量渲染与常规话术保持一致（开场白里可能写 {time} 这类变量）
        merged = {"time": datetime.now().strftime("%H点%M分")}
        text, missing = self.llm.rewrite_variables(sc.text, merged)
        if missing:
            text = re.sub(r"\s*\{\w+\}", "", text).strip()
        if not text:
            log.warning("开场白内容为空，跳过 task=%s script=%s", task_id, sc.id)
            return True
        # 绕过 allow_speak：开场白是「启动」这个动作的固定第一条，频控会把它拦掉。
        payload = {"text": text, "role": sc.role, "trigger": TriggerType.OPENING.value,
                   "script_id": sc.id, "degraded": False,
                   "voice_id": rt.assistant_voice_id if sc.role == Role.ASSISTANT.value else rt.anchor_voice_id}
        url = self._prefetched_url_for(task_id, sc.id, sc.role, text)
        if url:
            payload["audio_url"] = url
        log.info("开场白 task=%s 第 %d/%d 条 script=%s", task_id, rt.opening_cursor, len(pool), sc.id)
        cmd = await self._send_speak(task_id, payload)
        if cmd is None:
            # 没有订阅端 / 全部发送失败：这一条没真正播出去，回到待播状态等下一次，
            # 否则「启动」时前端还没连上 WS，开场白就永远丢了。
            rt.opening_cursor -= 1
            return True
        if not url and self.settings.danmaku_warm_synthesize:
            self._spawn(self._warm_synthesize(task_id, payload))
        return True

    async def _tick_main_script(self, task_id: int, *, yield_to_danmaku: bool = False, cohost_sales_turn: bool = False) -> None:
        rt = self.runtimes[task_id]
        # 开场白没播完之前，常规话术一律不开口：否则「启动」后第一句可能不是开场白。
        # 库里没配开场白时不能拦——那种任务本来就该直接从常规话术开始，
        # 主循环会先调 _tick_opening 把 pending 清掉，这里只是防「绕过主循环直接驱动」的路径。
        if rt.opening_pending and rt.opening_scripts:
            return
        rt = self.runtimes[task_id]
        # 两条主循环话术之间保持静默间隔；从上一句播完算起，而不是从下发算起。
        # 但「本段还有句子没发完」不算两条话术之间——那是同一段话的内部换气，
        # 拦住它就变成每句之间停 8 秒，正是用户说的「段落之间间隔太久」。
        if not cohost_sales_turn and not rt.speak_sentences and rt.busy_until:
            deadline = rt.busy_until + rt.cfg.main_loop_interval_seconds
            if time.time() < deadline:
                return
            rt.last_main_deadline_attempted = deadline
        # 这一轮是被弹幕唤醒的：主脚本先让位，别把刚到的弹幕晾在缓冲里等下一句
        if yield_to_danmaku:
            return
        if self._pending_chat_count(rt):
            return
        # Keep both authored sales pools. In the selected lane only the host voices those scripts.
        dedicated = self.grounded.access(rt).active
        if rt.assistant_scripts and (not rt.anchor_scripts or random.random() < rt.cfg.assistant_switch_probability):
            if rt.current_role != Role.ASSISTANT.value:
                rt.current_role = Role.ASSISTANT.value
                if not dedicated:
                    await self.hub.emit(task_id, "SWITCH_VOICE", {"role": rt.current_role})
        pool = rt.anchor_scripts if rt.current_role == Role.ANCHOR.value else rt.assistant_scripts
        if not pool:
            if rt.current_role == Role.ASSISTANT.value and rt.anchor_scripts:
                rt.current_role = Role.ANCHOR.value
                if not dedicated:
                    await self.hub.emit(task_id, "SWITCH_VOICE", {"role": rt.current_role})
            return
        idx = rt.cursor_anchor if rt.current_role == Role.ANCHOR.value else rt.cursor_assistant
        # 段落化：一次拼相邻的几条，而不是只发一条。库里主话术几乎全是单句，
        # 逐条下发听着就是「一句一停」，观众感觉不到主播在介绍，只听到一条条短句。
        sc, used = self._join_segment(rt, pool, idx)
        if rt.current_role == Role.ANCHOR.value:
            rt.cursor_anchor += used
        else:
            rt.cursor_assistant += used
        # 先渲染变量得到最终要念的整段文本，再决定「逐句」还是「整段」下发。
        merged_vars = {"time": datetime.now().strftime("%H点%M分")}
        text, missing = self.llm.rewrite_variables(sc.text, merged_vars)
        if missing:
            text = re.sub(r"\s*\{\w+\}", "", text).strip()
        if not text:
            return
        # 逐句下发：只有一句时退回整段（能命中预合成音频，零延迟）；
        # 两句以上就切句排队，交给主循环一句一接 —— 句子之间是可以先答弹幕的空档。
        sales_role = Role.ANCHOR.value if dedicated else sc.role
        self._plan_sentence_queue(rt, text, sales_role)
        if rt.speak_sentences:
            # 立刻发第一句，剩下的由主循环一句一接。放在这里而不是等下一轮 tick，
            # 是因为 tick 之间至少要等 main_loop_interval_seconds，会让段首多一个空档。
            await self._continue_sentence(task_id)
        else:
            sent = await self._speak_script(task_id, sc, {}, **({"role_override": sales_role} if dedicated else {}))
            if sent and len(pool) > 1 and rt.current_role == Role.ANCHOR.value:
                self._warm_upcoming_piece(rt, True)
        if rt.current_role == Role.ASSISTANT.value:
            rt.current_role = Role.ANCHOR.value
            if not dedicated:
                await self.hub.emit(task_id, "SWITCH_VOICE", {"role": rt.current_role})

    async def _warm_next_segment(self, rt: TaskRuntime, pool: list[Script]) -> None:
        """上一段最后一句已发，只预热可确定的下一段首句，不发播报指令。"""
        texts, used = self._compose_segment(rt, pool, rt.cursor_anchor)
        if not used or not self._joinable(pool[rt.cursor_anchor % len(pool)]):
            return
        sentences = split_sentences("".join(texts))
        if used == 1 and len(sentences) == 1:
            sc = pool[rt.cursor_anchor % len(pool)]
            if self._prefetched_url_for(rt.task_id, sc.id, sc.role, sc.text):
                return
        if sentences:
            await self._warm_synthesize(
                rt.task_id, {"text": sentences[0], "voice_id": rt.anchor_voice_id}, expected_runtime=rt,
            )

    async def _fire_interrupt(
        self, task_id: int, trigger: str, variables: dict, *, arrived_at: float | None = None,
    ) -> bool:
        rt = self.runtimes[task_id]
        is_welcome = trigger == TriggerType.WELCOME.value
        welcome_session_id = rt.session_id

        def current_welcome() -> TaskRuntime | None:
            current = self.runtimes.get(task_id)
            if (current is None or current.send_lock is not rt.send_lock or
                    current.session_id != welcome_session_id):
                return None
            return current

        def expire_welcome(current: TaskRuntime) -> bool:
            if (is_welcome and isinstance(arrived_at, (int, float)) and arrived_at > 0 and
                    time.time() - arrived_at >= _WELCOME_MAX_AGE_SECONDS):
                current.expired_welcomes += 1
                return True
            return False

        if expire_welcome(rt):
            return False
        # 提问优先。不能让进场/点赞等占用已接纳的待答问题的播报窗口。
        pending_chat = self._pending_chat_count(rt)
        if trigger != TriggerType.KEYWORD.value and pending_chat:
            log.info("噪声让路：还有 %d 条提问待答 trigger=%s task=%s", pending_chat, trigger, task_id)
            return False
        if is_welcome or trigger == TriggerType.LIKE.value:
            now = time.time()
            last = rt.last_noise.get(trigger, 0.0)
            gap = rt.cfg.welcome_min_interval_seconds if is_welcome else rt.cfg.like_min_interval_seconds
            if gap > 0 and last and now - last < gap:
                return False
        nick = variables.get("nickname", "")
        if is_welcome:
            if self.hub.is_paused(task_id):
                return False
            if time.time() - rt.last_welcome.get(nick, 0) < rt.cfg.welcome_cooldown_seconds:
                return False
        elif trigger == TriggerType.LIKE.value:
            rt.last_noise[trigger] = time.time()
        def welcome_ready() -> TaskRuntime | None:
            current = current_welcome()
            if current is None or expire_welcome(current) or self.hub.is_paused(task_id):
                return None
            if time.time() < current.busy_until or self._pending_chat_count(current):
                return None
            return current

        scripts = rt.interrupt_scripts.get(trigger, [])
        delivered = False
        if is_welcome:
            try:
                if scripts:
                    delivered = await self._speak_script(task_id, scripts[0], variables, send_check=welcome_ready)
                else:
                    # 没配欢迎脚本也能立即准备短句，不在调度器里等待远程模型。
                    delivered = await self._emit_speak(
                        task_id, None, rt.current_role, trigger, _short_welcome(nick), send_check=welcome_ready,
                    ) is not None
            except _SpeechDeferred:
                return False
        elif scripts:
            delivered = await self._speak_script(task_id, scripts[0], variables)
        else:
            r = await self.llm.generate_scripts(
                industry=rt.industry, role=rt.current_role, trigger=trigger,
                context=[], variables=variables, max_candidates=1,
            )
            if r.candidates:
                delivered = await self._emit_speak(
                    task_id, None, rt.current_role, trigger, r.candidates[0], degraded=r.degraded,
                ) is not None
        if is_welcome and delivered:
            current = current_welcome()
            if current is not None:
                now = time.time()
                current.last_welcome[nick] = now
                current.last_noise[trigger] = now
        return delivered

    # ------------------------------------------------------------ 下发

    # ------------------------------------------------------------ 段落拼接

    def _compose_segment(self, rt: TaskRuntime, pool: list[Script], idx: int) -> tuple[list[str], int]:
        """按拼接规则算出「从 idx 开始这一段由哪几句话组成」。

        抽出来是因为预热要用它：`_join_segment` 负责下发，这里只算文本，
        下一段该拼哪几句、共多少字，两边必须是同一个答案，否则预热的键
        与实际请求的文本对不上，白烧一次合成。
        """
        n = len(pool)
        if n <= 0:
            return [], 0
        max_chars = int(rt.cfg.segment_join_max_chars or 0)
        max_scripts = int(rt.cfg.segment_join_max_scripts or 1)
        first = pool[idx % n]
        if max_chars <= 0 or max_scripts <= 1 or n <= 1:
            return [first.text.strip()], 1
        if not self._joinable(first):
            return [first.text.strip()], 1

        texts = [first.text.strip()]
        used = 1
        total = len(texts[0])
        while used < max_scripts and used < n:
            nxt = pool[(idx + used) % n]
            if not self._joinable(nxt):
                break
            piece = nxt.text.strip()
            joined_len = total + len(piece)
            if joined_len > max_chars:
                break
            texts.append(piece)
            total = joined_len
            used += 1
        return texts, used

    def _join_segment(self, rt: TaskRuntime, pool: list[Script], idx: int) -> tuple[Script, int]:
        """把轮播顺序里相邻的几条话术拼成一个「段」，一次下发。"""
        n = len(pool)
        if n <= 0:
            raise IndexError("话术池为空")
        texts, used = self._compose_segment(rt, pool, idx)
        if used <= 1:
            return pool[idx % n], 1
        first = pool[idx % n]
        merged = "".join(texts)
        rt.segment_scripts = [pool[(idx + i) % n] for i in range(used)]
        rt.segment_text = merged
        log.info(
            "段落拼接 task=%s 条数=%d 字数=%d scripts=%s",
            rt.task_id, used, len(merged), [getattr(x, "id", None) for x in rt.segment_scripts],
        )
        # 用第一条的 id/role/trigger 作为这段的身份，script_id 置空：
        # 拼出来的文本库里没有对应记录，拿首条的 id 去查预合成音频会因为
        # item.text != text 而失配，返回 None，自动回落到实时合成（语义正确）。
        return _SegmentScript(first, merged), used

    def _plan_sentence_queue(self, rt: TaskRuntime, text: str, role: str) -> None:
        """把一段话切成句子排进 `rt.speak_sentences`，交给主循环逐句下发。

        为什么不再整段下发：客户端 `new Audio(url)` 播的是一个整段 mp3，段内没有
        任何可停点。观众在这 8~20 秒里提问，服务端只能等整段播完才有机会开口，
        听感就是「问了一句，十几秒后才搭理」。切成句子后，句与句之间就是插入点，
        而且每句短、合成快、起播快。

        不改写任何事实：`split_sentences` 只在标点处断开，拼回去与原文逐字相同。
        """
        self._cancel_piece_warm(rt)
        sentences = split_sentences(text)
        if len(sentences) <= 1:
            # 切不开（本来就是一句话）：按老路整段下发，别为了逐句而逐句。
            rt.speak_sentences = []
            rt.speak_offset = 0
            return
        rt.speak_sentences = sentences
        rt.speak_offset = 0
        rt.speak_role = role
        # 句间停顿参考真人换气：默认 0.18 秒。原来是每句之间按
        # main_loop_interval_seconds=8 秒等，听起来像「一句一停」。
        rt.sentence_gap = float(getattr(rt.cfg, "sentence_gap_seconds", 0.18) or 0.0)

    async def _continue_sentence(self, task_id: int) -> bool:
        """把本段还没播的下一句发出去；本段已发完时清空队列并返回 False。

        返回 True 表示「这一轮已经处理了」，主循环应 `continue` 不要再去抢别的话。
        """
        rt = self.runtimes.get(task_id)
        if rt is None or not rt.speak_sentences:
            return False
        if rt.speak_offset >= len(rt.speak_sentences):
            rt.speak_sentences = []
            rt.speak_offset = 0
            return False
        queue = rt.speak_sentences
        rt.resume_piece = False
        text = queue[rt.speak_offset]
        rt.speak_offset += 1
        sent_last = rt.speak_offset == len(queue)
        if not text:
            return True
        # script_id 传 None：句子是段的一部分，库里没有对应记录；
        # 预合成音频按整段文本存的，单句必然失配，直接走实时合成（已由 _warm_synthesize 预热）。
        payload = await self._emit_speak(task_id, None, rt.speak_role or rt.current_role,
                                         TriggerType.ALWAYS.value, text, piece=True)
        if payload is None:
            # 这一句被同文案频控拦掉或没有订阅者：跳过它继续下一句，
            # 不能让整段卡在这里（卡住就是「话说到一半没了」）。
            log.info("逐句下发被拦，跳过 task=%s 第 %d 句", task_id, rt.speak_offset)
        elif rt.speak_sentences is queue or (sent_last and not rt.speak_sentences):
            self._warm_upcoming_piece(rt, sent_last)
        return True

    @staticmethod
    def _cancel_piece_warm(rt: TaskRuntime) -> None:
        warm = rt.next_piece_warm
        rt.next_piece_warm = None
        if warm and not warm.done():
            warm.cancel()

    def _warm_upcoming_piece(self, rt: TaskRuntime, sent_last: bool) -> None:
        # 只有当前句真正下发后才预热下一句；费用与并发不随段落句数增长，且无排播副作用。
        if (not self.settings.danmaku_warm_synthesize or self.runtimes.get(rt.task_id) is not rt
                or not rt.audio_dir or rt.paused or rt.waiting_for_live):
            return
        self._cancel_piece_warm(rt)
        if not sent_last and rt.speak_offset < len(rt.speak_sentences):
            voice = rt.assistant_voice_id if rt.speak_role == Role.ASSISTANT.value else rt.anchor_voice_id
            rt.next_piece_warm = self._spawn(self._warm_synthesize(
                rt.task_id, {"text": rt.speak_sentences[rt.speak_offset], "voice_id": voice}, expected_runtime=rt,
            ))
        elif (sent_last and len(rt.anchor_scripts) > 1 and rt.current_role == Role.ANCHOR.value
              and (not rt.assistant_scripts or rt.cfg.assistant_switch_probability <= 0)):
            # 主播独播可预期；助播切换不推测，避免提前合成根本不会播的另一段。
            rt.next_piece_warm = self._spawn(self._warm_next_segment(rt, rt.anchor_scripts))

    @staticmethod
    def _joinable(sc: Script) -> bool:
        """能不能参与拼接：有文本、无变量、不是空句。"""
        text = (sc.text or "").strip()
        if not text:
            return False
        if re.search(r"\{\w+\}", text):
            return False
        # 已经够长的一条自己就是一段，拼它反而更长，直接单发
        return len(text) <= 300

    async def _speak_script(
        self, task_id: int, sc: Script, variables: dict, *, role_override: str | None = None,
        send_check: Callable[[], TaskRuntime | None] | None = None,
    ) -> bool:
        """播一条话术，返回是否真的下发（被同文案频控拦掉时为 False）。"""
        merged = {"time": datetime.now().strftime("%H点%M分")}
        merged.update({k: v for k, v in (variables or {}).items() if v})
        text, missing = self.llm.rewrite_variables(sc.text, merged)
        if missing:
            # 有变量未填充：去掉占位符后播原文，避免把 {nickname} 读出来
            text = re.sub(r"\s*\{\w+\}", "", text).strip()
            if not text:
                return False
        kwargs = {"send_check": send_check} if send_check is not None else {}
        role = role_override or sc.role
        payload = await self._emit_speak(task_id, sc.id, role, sc.trigger, text,
                                         audio_url=self._prefetched_url_for(task_id, sc.id, role, text), **kwargs)
        return payload is not None

    async def _emit_speak(
        self, task_id: int, script_id: int | None, role: str, trigger: str, text: str,
        degraded: bool = False, audio_url: str | None = None, answer_to: str | None = None,
        piece: bool = False, *, send_check: Callable[[], TaskRuntime | None] | None = None,
        trace_id: str = "", dedup_key: str = "", dedup_outcome: str = "answered", approval_check=None,
    ) -> dict | None:
        rt = self.runtimes.get(task_id)
        if not rt:
            return None
        reservation = None
        if dedup_key or trigger == TriggerType.WELCOME.value or send_check is not None:
            reservation = self.hub.reserve_speak(task_id, text, rt.cfg.min_same_text_interval_seconds)
            if reservation is None:
                return None
        elif not self.hub.allow_speak(task_id, text, rt.cfg.min_same_text_interval_seconds):
            return None
        payload = {"text": text, "role": role, "trigger": trigger, "script_id": script_id, "degraded": degraded,
                   "voice_id": rt.assistant_voice_id if role == Role.ASSISTANT.value else rt.anchor_voice_id}
        if piece:
            payload["piece"] = True
        if answer_to:
            payload["answer_to"] = answer_to
        if audio_url:
            payload["audio_url"] = audio_url
        if trace_id:
            payload["trace_id"] = trace_id
        try:
            cmd = (await self._send_speak(task_id, payload) if send_check is None else
                   await self._send_speak(task_id, payload, send_check=send_check,
                                          **({"approval_check": approval_check} if approval_check else {})))
        except _SpeechDeferred:
            if reservation is not None:
                self.hub.release_unsent_speak(task_id, text, reservation)
            raise
        if cmd is None and reservation is not None:
            self.hub.release_unsent_speak(task_id, text, reservation)
        if cmd:
            if dedup_key and reservation is not None:
                rt.cmd_text_reservations[cmd.cmd_id] = (text, reservation)
                if len(rt.cmd_text_reservations) > 512:
                    rt.cmd_text_reservations.pop(next(iter(rt.cmd_text_reservations)))
            if dedup_key:
                self._record_chat_outcome(rt, dedup_key, cmd.cmd_id, dedup_outcome)
            if trace_id:
                rt.cmd_trace_id[cmd.cmd_id] = trace_id
                if len(rt.cmd_trace_id) > 512:
                    rt.cmd_trace_id.pop(next(iter(rt.cmd_trace_id)))
                self.tracer.dispatched(task_id, trace_id, cmd.cmd_id, audio_cached=bool(audio_url))
        if cmd and trigger == TriggerType.ALWAYS.value:
            rt.cohost.reply_streak = 0
            rt.cohost.last_sales_at = time.monotonic()
        elif cmd and approval_check is not None:
            rt.cohost.reply_streak += 1
        if cmd and trigger == TriggerType.KEYWORD.value and rt.speak_offset < len(rt.speak_sentences):
            rt.resume_piece = True
        if cmd and not audio_url and self.settings.danmaku_warm_synthesize:
            self._spawn(self._warm_synthesize(task_id, payload))
        return payload if cmd else None

    def _spawn(self, coro) -> asyncio.Task:
        """后台任务：失败只记日志，绝不影响播报主路径。"""
        def finished(task: asyncio.Task) -> None:
            self._bg.discard(task)
            if not task.cancelled() and (error := task.exception()) is not None:
                log.warning("后台预热任务失败", exc_info=error)

        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(finished)
        return task

    async def _warm_synthesize(
        self, task_id: int, payload: dict, *, expected_runtime: TaskRuntime | None = None,
    ) -> str | None:
        """把这一句提前合成到缓存目录，键与 /audio/synthesize 完全一致。

        客户端收到 SPEAK 后会立刻请求同一句的音频（约 20~60ms 后到达），
        两边若各自合成一次，就是一次白烧的付费调用，而且谁都要等满上游延迟。
        所以接口层与本方法都走 `tts.synthesize_cached()` 的 single-flight：
        先到的那个真正合成，后到的直接拿同一个结果。
        """
        rt = self.runtimes.get(task_id)
        if (rt is None or not rt.audio_dir or
                (expected_runtime is not None and (rt is not expected_runtime or rt.paused or rt.waiting_for_live))):
            return
        from .deps import get_tts
        from .tts import write_cached_audio

        tts = get_tts()
        text = str(payload.get("text") or "")
        if not text or len(text) > 300:
            return
        # 键必须和 /audio/synthesize 算得一模一样：接口是按 voice_id 查 Voice 拿
        # provider_voice_id 的，这里若图省事直接用 tts_voice，键对不上、预热白做。
        pid = instance_default(self.settings)
        vid = payload.get("voice_id")
        if vid:
            with Session(engine) as s:
                v = s.get(Voice, int(vid))
            if v and v.user_id in (0, rt.user_id) and v.status == "ready":
                pid = v.provider_voice_id
        stamp = audio_stamp(tts)
        key = tts.cache_key(text, pid)
        def ready_url(path):
            return media_url(self.settings.public_base_url, path.name)
        # Only published codec files, never a temporary atomic-write file.
        existing = next((p for p in rt.audio_dir.glob(f"{key}.*")
                         if p.suffix.lower() in {".wav", ".mp3", ".aac", ".m4a", ".ogg", ".opus", ".pcm"}
                         and p.is_file() and p.stat().st_size > 0), None)
        if existing is not None:
            return ready_url(existing)
        audio, ext, _dur = await tts.synthesize_cached(text, pid)
        if (audio and stamp == audio_stamp(tts) and (expected_runtime is None or
                (self.runtimes.get(task_id) is rt and not rt.paused and not rt.waiting_for_live))):
            actual = tts.actual_signature() if hasattr(tts, "actual_signature") else ""
            if actual.startswith("degraded:"):
                from .tts import degraded_cache_key
                key = degraded_cache_key(key, actual)
            target = rt.audio_dir / f"{key}.{ext}"
            write_cached_audio(target, audio)
            return ready_url(target)
        return None

    def _busy_seconds_for(self, rt: TaskRuntime, payload: dict) -> float:
        """本句占麦时长：预合成音频用真实时长，实时合成沿用偏长估算。"""
        script_id = payload.get("script_id")
        if script_id and payload.get("audio_url"):
            voice_id = payload.get("voice_id") or 0
            item = rt.audio_items.get((script_id, voice_id))
            if item is not None:
                duration_ms = getattr(item, "duration_ms", 0) or 0
                if duration_ms > 0:
                    return duration_ms / 1000.0 + 0.5  # 网络往返 + 起播缓冲
        if payload.get("piece"):
            # 逐句下发：每句都是已预热或即将命中的短音频，网络合成余量按句累加
            # 会变成句与句之间的空等，这里只算播放时长。
            # 但仍然不能估短：估短的后果是下一句在上一句还没播完时就发出去，
            # 客户端队列里两句接得太紧，听起来像抢话。0.08 是起播抖动，不是网络余量。
            return estimate_speak_seconds(payload.get("text", ""), network_allowance=0.0) + 0.08
        return estimate_speak_seconds(payload.get("text", ""))

    async def _send_speak(
        self, task_id: int, payload: dict, *, send_check: Callable[[], TaskRuntime | None] | None = None, approval_check=None,
    ):
        """串行准备：日志提交和占麦关联都早于首个网络发送。"""
        from .deps import get_tts
        # The source lookup and this call are consecutive. The send lock can wait behind another command.
        initial_revision = audio_revision(get_tts()) if payload.get("audio_url") else ""
        rt = self.runtimes[task_id]
        async with rt.send_lock:
            if payload.get("audio_url"):
                current_revision = audio_revision(get_tts())
                if not initial_revision or initial_revision != current_revision:
                    payload.pop("audio_url", None)
                else:
                    payload["tts_revision"] = current_revision
            if send_check is not None and send_check() is None:
                raise _SpeechDeferred
            rt = self.runtimes.get(task_id)
            if rt is None:
                return None
            if rt.waiting_for_live:
                return None
            prepared_id = None
            previous = (rt.current_cmd_id, rt.last_speak_time, rt.busy_until)

            def recheck_audio(cmd):
                if payload.get("audio_url") and payload.get("tts_revision") != audio_revision(get_tts()):
                    for key in ("audio_url", "tts_revision"):
                        payload.pop(key, None)
                        cmd.payload.pop(key, None)

            async def retry_target(cmd):
                # First socket may have disconnected after a long network wait.
                if not await approval_check() or send_check(own_cmd_id=cmd.cmd_id) is None:
                    raise _SpeechDeferred
                recheck_audio(cmd)

            async def prepare(cmd):
                nonlocal prepared_id
                if approval_check is not None and not await approval_check():
                    raise _SpeechDeferred
                if send_check is not None and send_check() is None:
                    raise _SpeechDeferred
                await self._log_broadcast(task_id, payload["script_id"], payload["role"],
                                          payload["trigger"], payload["text"], cmd.cmd_id,
                                          answer_to=payload.get("answer_to") or "")
                prepared_id = cmd.cmd_id
                if approval_check is not None and not await approval_check():
                    raise _SpeechDeferred
                if send_check is not None and send_check() is None:
                    raise _SpeechDeferred
                recheck_audio(cmd)
                current = self.runtimes.get(task_id)
                if current:
                    current.current_cmd_id = cmd.cmd_id
                    current.last_speak_time = time.time()
                    current.busy_until = time.time() + self._busy_seconds_for(current, payload)

            deferred = False
            try:
                cmd = await self.hub.emit(task_id, "SPEAK", payload, before_send=prepare, speech=True,
                                          **({"after_handoff": True, "before_retry": retry_target} if approval_check else {}))
            except _SpeechDeferred:
                cmd, deferred = None, True
            if cmd is None and prepared_id:
                # 所有连接发送失败：准备日志不作为下发统计，恢复之前的占麦。
                def remove_unsent():
                    with Session(engine) as s:
                        row = s.exec(select(BroadcastLog).where(BroadcastLog.task_id == task_id,
                                                                BroadcastLog.audio_url == prepared_id)).first()
                        if row and not row.played:
                            s.delete(row)
                            s.commit()
                await asyncio.to_thread(remove_unsent)
                current = self.runtimes.get(task_id)
                if current and current.current_cmd_id == prepared_id:
                    current.current_cmd_id, current.last_speak_time, current.busy_until = previous
            if deferred:
                raise _SpeechDeferred
            return cmd

    async def manual_speak(self, task_id: int, text: str, role: str = Role.ANCHOR.value) -> dict:
        """手动插播：不受暂停与频控限制，直接下发。"""
        rt = self.runtimes.get(task_id)
        if not rt:
            raise ValueError("任务未启动")
        if rt.waiting_for_live:
            return {"delivered": False, "reason": "waiting_for_live"}
        payload = {"text": text, "role": role, "trigger": TriggerType.MANUAL.value, "script_id": None, "degraded": False,
                   "voice_id": rt.assistant_voice_id if role == Role.ASSISTANT.value else rt.anchor_voice_id}
        cmd = await self._send_speak(task_id, payload)
        if cmd is None:
            return {"delivered": False, "reason": "no_subscriber"}
        return {"delivered": True, "cmd_id": cmd.cmd_id}

    def notify_first_frame(self, task_id: int, cmd_id: str, latency_ms: int | None = None, *, client_source: str = 'android') -> bool:
        """客户端本地首帧开始播放回报（与已下发、已播完严格区分，不代表观众已听到）。"""
        if not cmd_id:
            return False
        return self.tracer.first_frame(task_id, cmd_id, latency_ms=latency_ms, client_source=client_source)

    def notify_playback_failed(self, task_id: int, cmd_id: str, error: str = "") -> bool:
        """客户端播放失败回报：记录失败并撤回该条回答占用的去重冷却。"""
        if not cmd_id:
            return False
        rt = self.runtimes.get(task_id)
        if rt is not None:
            known = cmd_id in rt.cmd_dedup_key
            self._rollback_chat_cooldown(rt, cmd_id)
            if known and rt.last_fallback_cmd_id == cmd_id:
                rt.last_fallback_cmd_id = ""
                rt.last_off_library_at = 0.0
            if known and rt.current_cmd_id == cmd_id:
                rt.busy_until = min(rt.busy_until, time.time())
                self.buffer.wake(task_id)
        return self.tracer.play_failed(task_id, cmd_id, error=error)

    def notify_played(self, task_id: int, cmd_id: str, latency_ms: int | None = None) -> bool:
        """客户端回报「已播完」时提前收掉占麦，让排队的插话立刻能上。

        注意这里把 busy_until 设成「现在」而不是 0：主循环的静默间隔是从上一句播完算起的，
        清成 0 会让间隔门失效，变成一句话刚说完就接下一句。
        """
        if cmd_id:
            rt_ack = self.runtimes.get(task_id)
            if rt_ack is not None:
                rt_ack.cmd_text_reservations.pop(cmd_id, None)
                rt_ack.cmd_dedup_key.pop(cmd_id, None)
            self.tracer.played(task_id, cmd_id, latency_ms=latency_ms)
        rt = self.runtimes.get(task_id)
        if not rt or not cmd_id or rt.current_cmd_id != cmd_id:
            return False
        rt.busy_until = min(rt.busy_until, time.time())
        rt.current_cmd_id = None
        rt.consecutive_skips = 0
        if rt.speak_sentences and rt.speak_offset >= len(rt.speak_sentences):
            rt.speak_sentences = []
            rt.speak_offset = 0
        elif rt.speak_sentences:
            rt.busy_until = time.time() + max(0.0, float(rt.sentence_gap or 0.0))
        self.buffer.wake(task_id)
        return True

    async def skip_current(self, task_id: int) -> bool:
        rt = self.runtimes.get(task_id)
        if not rt:
            return False
        async with rt.send_lock:
            current = self.runtimes.get(task_id)
            if not current or current.waiting_for_live:
                return False
            current.current_cmd_id = None
            current.busy_until = time.time()   # 跳过后立刻放行，间隔从此刻起算
            current.consecutive_skips += 1
            delivered = await self.hub.emit(task_id, "SKIP", {"reason": "manual"}) is not None
            limit = current.cfg.max_consecutive_skips
            if limit > 0 and current.consecutive_skips >= limit:
                log.warning("任务 %s 连续跳过 %d 次达到上限 %d，自动停止", task_id, current.consecutive_skips, limit)
                current.auto_stopped_reason = f"连续跳过 {current.consecutive_skips} 次达到上限 {limit}，已自动停止"
                self._auto_stop_reasons[task_id] = current.auto_stopped_reason
                await self.stop(task_id)
                await self._persist_stop(task_id)
                return False
            return delivered

    async def _persist_stop(self, task_id: int) -> None:
        """把库里的任务状态落成 stopped，避免自动停止后台仍显示直播中。"""
        def _write() -> None:
            from ..models import LiveTask as _LiveTask
            from ..models import TaskStatus as _TaskStatus

            with Session(engine) as s:
                t = s.get(_LiveTask, task_id)
                if t and t.status == _TaskStatus.RUNNING.value:
                    t.status = _TaskStatus.STOPPED.value
                    t.stopped_at = datetime.now(timezone.utc)
                    s.add(t)
                    s.commit()

        try:
            await asyncio.to_thread(_write)
        except Exception:  # noqa: BLE001
            log.exception("任务 %s 落库停止状态失败", task_id)

    async def _log_broadcast(self, task_id: int, script_id: int | None, role: str, trigger: str, text: str, cmd_id: str | None = None, answer_to: str = "") -> None:
        def _write() -> None:
            with Session(engine) as s:
                s.add(BroadcastLog(task_id=task_id, script_id=script_id, role=role, trigger=trigger, final_text=text, audio_url=cmd_id or "", answer_to=answer_to))
                s.commit()

        await asyncio.to_thread(_write)

    async def _report_loop(self, task_id: int) -> None:
        rt = self.runtimes.get(task_id)
        if not rt:
            return
        while task_id in self.runtimes:
            try:
                await asyncio.sleep(30)
                await self.hub.emit(task_id, "REPORT", {"event": "heartbeat", "role": rt.current_role, "ts": time.time()})
            except asyncio.CancelledError:
                return


def build_engine(
    settings: Settings,
    llm: LLMGateway,
    hub: CommandHub,
    buffer: DanmakuBuffer,
    platform: PlatformCapabilities | None = None,
) -> SchedulerEngine:
    return SchedulerEngine(settings, llm, hub, buffer, platform=platform)
