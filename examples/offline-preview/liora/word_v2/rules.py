"""P0–P5 规则引擎（V2 核心库，零模型）。

优先级（契约第 3 节）：
P0 隐私/目录页码/内部备注/场控指令/占位符/明确「不播/待核」→ 一律不进播报池
    （即使像问答或出现在话术列）。
P1 保结构：标题层级、原始段落顺序、表号/行列/表头保留；标题本身不当话术。
P2 七步归属：欢迎→痛点→卖点→使用→机制→上链接→背书；「上链接」标题本身不播、
    标题下正文保留；无明确结构不硬凑七步；多步歧义转手审。
P3 保留条件与例外：「仅、部分、至少、除外、不含、无需」、预约、补差、房型、日期范围
    必须随主事实保留；无法完整表达就阻断。
P4 事实冲突：按「产品/房型＋属性＋单位＋时段条件」分组，重叠范围内互斥值报冲突；
    不按末段/次数/低价擅自择一；产品不明（仅回退章节名）的事实不参与跨块冲突。
P5 保真放行：每条可播稿可定位出处；规则无法判断语义等价就转人工。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .docx_reader import Block
from .facts import ATTR_PRICE, Fact

# ---- P0 原因码 ----
R_PRIVACY = "privacy"
R_TOC_PAGE = "toc_page"
R_INTERNAL_NOTE = "internal_note"
R_STAGE_DIRECTION = "stage_direction"
R_DO_NOT_READ = "do_not_read"
R_HEADING = "heading"
R_TABLE_HEADER = "table_header"
R_PLACEHOLDER = "placeholder"
R_PLACEHOLDER_MANUAL = "placeholder_manual"
R_INTERNAL_TABLE = "internal_table"

# ---- Item 状态（契约 Item.status） ----
STATUS_PENDING = "pending"
STATUS_BLOCKED = "blocked"
STATUS_COMMITTABLE = "committable"

# ---- 条目用途分类（P0-2：问答 / 内部 / 待核与主循环话术分轨） ----
USAGE_SCRIPT = "script"                  # 主循环口播话术
USAGE_FAQ = "faq"                        # 问答审核稿条目：不经主循环 always 触发，待人工核准
USAGE_INTERNAL = "internal"              # 内部/幕后/场控：不产出可提交条目
USAGE_PENDING_REVIEW = "pending_review"  # 其他待核条目

# FAQ 条目不继承主循环 always 触发，走独立审核栏
FAQ_TRIGGER = "faq_review"
FAQ_BLOCK_REASON = "FAQ 需人工核准后走独立审核栏，不进主循环播报池"

# ---- 七步（固定顺序） ----
STEP_WELCOME = "welcome"
STEP_PAIN = "pain_point"
STEP_SELLING = "selling_point"
STEP_USAGE = "usage"
STEP_MECHANISM = "mechanism"
STEP_OFFER = "offer"
STEP_ENDORSEMENT = "endorsement"

SEVEN_STEPS = [
    STEP_WELCOME, STEP_PAIN, STEP_SELLING, STEP_USAGE,
    STEP_MECHANISM, STEP_OFFER, STEP_ENDORSEMENT,
]

# 正文内联步骤标签（「欢迎语｜……」）→ 步骤 key
STEP_LABELS: dict[str, str] = {
    "欢迎语": STEP_WELCOME, "开场": STEP_WELCOME, "打招呼": STEP_WELCOME,
    "圈人群痛点": STEP_PAIN, "痛点": STEP_PAIN, "顾虑": STEP_PAIN,
    "产品卖点": STEP_SELLING, "卖点": STEP_SELLING, "优势": STEP_SELLING,
    "使用方法": STEP_USAGE, "怎么用": STEP_USAGE, "流程": STEP_USAGE,
    "产品机制": STEP_MECHANISM, "机制": STEP_MECHANISM, "权益清单": STEP_MECHANISM,
    "上链接": STEP_OFFER, "下单": STEP_OFFER,
    "背书": STEP_ENDORSEMENT, "口碑": STEP_ENDORSEMENT,
}

_STEP_KEYWORDS: dict[str, tuple[str, ...]] = {
    STEP_WELCOME: ("欢迎", "开场", "留人", "进场", "打招呼", "见面礼"),
    STEP_PAIN: ("痛点", "顾虑", "担心", "困扰", "烦恼"),
    STEP_SELLING: ("卖点", "优势", "特色", "亮点", "划算", "性价比", "值得"),
    STEP_USAGE: ("使用", "怎么用", "流程", "领取", "预约方式", "兑换", "核销"),
    STEP_MECHANISM: ("包含", "权益", "机制", "清单", "实名", "核验", "一人一张", "免票"),
    STEP_OFFER: ("上链接", "下单", "购买"),
    STEP_ENDORSEMENT: ("背书", "口碑", "评价", "品牌", "老客", "回头客", "信任"),
}

# ---- P0 正则 ----
_PHONE_RE = re.compile(r"1[3-9]\d{9}")
_ID_RE = re.compile(r"\d{17}[\dXx]")
_PRIVACY_WORD = re.compile(r"手机号|联系电话|微信号|身份证|银行卡|QQ号|微信同号|账号报备")
_PAGE_ONLY_RE = re.compile(r"^\s*\d{1,4}\s*$")
_TOC_LEADER_RE = re.compile(r"[·…．.]{3,}\s*\d{1,4}\s*$")

# 占位符：【待填/现场报数/指定房型/时间…】、下划线填空、倒计时催单
_PLACEHOLDER_RE = re.compile(
    r"【[^】]*(?:待填|待确认|待定|现场报数|指定房型|时间|日期|人数|套餐|X|__)[^】]*】"
    r"|〔[^〕]*(?:待填|待确认|待定)[^〕]*〕"
    r"|_{2,}|（\s*）|\(\s*\)"
)
_COUNTDOWN_RE = re.compile(r"倒计时|库存报数|\d+\s*秒后|最后\s*\d+\s*(?:单|份|份库存)|催单")

# 明确不播/待核（强信号，命中即拦截）
_DO_NOT_READ_RE = re.compile(
    r"不播|待核|待确认|待定|别报|没最终定|未编造|尚缺|删掉|旧稿|"
    r"无依据|不敢说|未最终定|未确认不口播"
)

# 软待核信号：口径需以页面/预约/后台为准、尚未定、不敢保证等 → 条目落 pending（不阻断）
_SOFT_PENDING_RE = re.compile(
    r"以(?!卡内权益页).{1,12}(?:为准|确认)|还没完全定|不跟你说死|"
    r"不敢.{0,4}保证|一会儿报|稍后报|到时候以|尽量|"
    r"按酒店正常|特殊情况|加价规则|补差规则"
)
# 推算/算账/锁价表述：数字虽在原文，但结论为二次推算或价格收口待核 → 转人工，
# 不把数字相等当语义通过。只认价格口径上的推算；餐数/人数合计不算推算报价。
_ARITHMETIC_RE = re.compile(
    r"摊到|折合|折算|相当于|算下来|推算|一天.{0,6}毛|"
    r"加起来.{0,8}(?:元|块|块钱|圆)|合计.{0,8}(?:元|块|块钱|圆)|"
    r"把价格锁住|价格锁住|可能就贵"
)
# 附加费类（非房价主报价）：清洁费/加收/押金等口径需人工确认，不直接放行
_SURCHARGE_RE = re.compile(
    r"清洁费|加收|另收|押金|超时费|服务费|手续费"
)

# 内部备注形态：开头括号标签 + 标签内关键词
_TAG_RE = re.compile(r"^[【〔［\[]([^】〕］\]]{1,16})")
# 全文所有括号标签（前置 / 后置 / 带编号 / 多标签），不限于开头（B1）
_TAG_ALL_RE = re.compile(r"[【〔［\[]([^】〕］\s]{1,16})[】〕］\]]")
_TAG_INTERNAL_KW = (
    "时机", "备注", "内部", "幕后", "培训", "说明", "注", "说给你听", "自用", "速览",
    "速查", "规则", "要求", "口径", "清单", "合规", "红线", "背景", "报备", "对照",
    "场控", "拍摄", "分镜", "排班", "会议", "运营", "中控",
)
# 括号包裹的旁白/备注（如〔说给你听：…〕）
_PAREN_NOTE_RE = re.compile(r"〔[^〕]*说给你听[^〕]*〕")
# 括号内是动作/镜头提示（展示/并排/特写…），不是内部备注标签
_TAG_ACTION_PREFIX = ("展示", "并排", "特写", "镜头", "切到", "指向", "手指")
# 轮次标题、第N条标题、步骤提示编号、主推摘要
_ROUND_TITLE_RE = re.compile(r"^\s*第\s*\d+\s*轮")
_ITEM_TITLE_RE = re.compile(r"^\s*第\s*\d+\s*条[｜:]")
_CUE_NUMBER_RE = re.compile(r"^\s*\d{2}\s*[　.\s]")
_HOST_SUMMARY_RE = re.compile(r"^\s*(?:主推|整场回顾)")

# 内部/规则类关键词（命中即不进播报池）
_INTERNAL_WORDS = (
    "内部", "培训", "给主播", "仅供", "幕后", "说给你听", "自用", "速览", "速查",
    "报备", "审核通过", "发布后", "话题", "出镜", "拍摄", "护栏", "布草", "设施",
    "肖像", "非商业", "真人出镜", "视频预览", "不得删除", "请勿踩", "不得翻越",
    "不得破坏", "完整名称", "合作背景", "探店时间", "注意事项", "内容要求",
    "内容形式", "特别说明", "来客后台核对", "内部群聊", "禁用词", "绝对化",
    "全网最低", "假背书", "私下转账", "口径统一", "三处一致", "文案库",
    "建议播出时机", "索引", "开播前核对", "备注", "合规红线", "缺项", "旧稿",
    "中控", "群聊记录", "请酒店复核", "提词卡", "节奏表",
    "房型说明", "原稿", "只报团购价", "灰底小字", "照着念", "不用念",
    "不念", "开播提醒", "不要念", "每轮循环都要讲",
)
# 标题内的括号场控提示（归属判定时剔除）
_CUE_BRACKET_RE = re.compile(r"[【〔［\[][^】〕］\]]*[】〕］\]]")
# 分隔线 / 元信息行
_SEPARATOR_RE = re.compile(r"^\s*[-—_=*·]{3,}\s*$")
# 强内部 / 场控章节：整棵子树阻断，可播子标题不能把它 lifted（只有真正退出该
# 章节——同层或更高层新标题把祖先标题挤出 section_path——才恢复）。
_STRONG_INTERNAL_SECTIONS = re.compile(
    r"注意事项|拍摄|场控|脚本提示|分镜|提词|镜头安排|出镜流程|卡点|备忘|"
    r"内部|幕后|流程表|拍摄清单|复盘会|人员分工|备注|提词卡|节奏表|"
    r"原稿|群聊记录|未确认不口播"
)
# 元信息 / 行政章节：旧行为保留——可播子标题可退出该章（正文仍由内部词逐句拦截）。
_META_INTERNAL_SECTIONS = re.compile(
    r"内容要求|报备|合作背景|时间安排|内容形式|特别说明|使用说明|口径|合规|"
    r"达人须知|材料|信息来源|附录|请酒店复核"
)
# 明确可播章节：命中后章节内段落恢复可播
_PLAYABLE_SECTIONS = re.compile(r"口播文案|高频问答|开场|先讲明白|主推套餐|房型怎么选|宠物|逼单|背书|现场背书")
# 接话/答疑章节：条目可建，但口径待核，默认 pending
_PENDING_SECTIONS = re.compile(r"接话|答疑|反问")
# FAQ 章节标题：与问答标记 / 表头三者结合判定用途
_FAQ_SECTION_RE = re.compile(
    r"高频问答|常见问题|常见咨询|常见问答|问答汇总|观众提问|问大家|"
    r"FAQ|faq|问答|咨询"
)
# 段落 / 单元格前缀问答标记（含角色前缀 顾客/客服、拉丁 Q/A、全角冒号）。
# 角色前缀必须带冒号（`：`/`:`）才算问答标记；裸「主播」开头的普通话术不算（M5）。
_Q_PREFIX_RE = re.compile(
    r"^\s*(?:请问|家人问|观众问|用户问|亲们问|顾客问|客人问|问题|顾客|客人|"
    r"观众|问|Q)\s*[：:]"
)
_A_PREFIX_RE = re.compile(
    r"^\s*(?:主播答|小编答|客服答|答句|回答|回复|客服|店员|工作人员|主播|答|A)\s*[：:]"
)
# 自然问句：句末 吗/呢/问号，或疑问词；仅作收紧识别，不单独作为放行依据
_NATURAL_QUESTION_RE = re.compile(
    r"(吗[？?]?\s*$|呢[？?]?\s*$|[？?]\s*$|怎么|为什么|为何|哪些|哪个|能不能|"
    r"可不可以|能否|有没有|多少钱|几时|何时|哪里|哪家|几个人|几位|是否)"
)

_STAGE_RE = re.compile(
    r"场控|准备好?链接|把链接挂|挂链接|切下?一个?品|下一个产品|放背景音乐|举牌|"
    r"停顿\s*\d*秒?|看公屏|切镜头|音效|后台操作|调整话术"
)

# 表格用途分类
_TABLE_QA_RE = re.compile(r"问|答")
_TABLE_PRICE_RE = re.compile(r"价|套餐|房型|原价|补贴|餐数|名额|材料")
_TABLE_INTERNAL_RE = re.compile(
    r"时间|讲什么|重点|序号|要求|项目|详情|还要填|填在|是否|说明|方式|状态"
)
# 表头无法识别的多列表：不默认 script，整表落待核（B3）
TABLE_UNKNOWN = "unknown"


@dataclass
class Verdict:
    playable: bool
    reason_code: str = ""
    reason: str = ""


@dataclass
class StepAssignment:
    step: str | None = None
    ambiguous: bool = False
    reason: str = ""


@dataclass
class UsageVerdict:
    """条目用途判定结果。``clear=False`` 表示识别不清，落待核，不得默认当 script。"""

    usage: str
    reason: str
    clear: bool = True


@dataclass
class Conflict:
    key: str
    fact_ids: list[str] = field(default_factory=list)
    values: list[str] = field(default_factory=list)
    product: str = ""
    attribute: str = ""


# 硬阻断代码：保留为 blocked 条目（不销毁出处），不进播报池
BLOCKED_CODES = {R_PLACEHOLDER, R_DO_NOT_READ, R_PRIVACY}


@dataclass
class RulesResult:
    playable: list[Block] = field(default_factory=list)
    blocked: list[tuple[Block, Verdict]] = field(default_factory=list)
    structural: list[Block] = field(default_factory=list)
    suppressed: list[tuple[Block, Verdict]] = field(default_factory=list)
    ambiguous: list[tuple[Block, str]] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    table_categories: dict[int, str] = field(default_factory=dict)
    pending_section_blocks: set[int] = field(default_factory=set)
    soft_pending_blocks: set[int] = field(default_factory=set)
    arithmetic_blocks: set[int] = field(default_factory=set)
    surcharge_blocks: set[int] = field(default_factory=set)


# ---------------------------------------------------------------- 表格分类

def _section_status(section_path: list[str]) -> tuple[bool, bool]:
    """按标题层级解析章节归属：返回 ``(internal, pending)``。

    自根向叶逐级继承：

    - 强内部 / 场控章节一旦命中，其**整棵子树**保持阻断，可播子标题不能把内部
      祖先的阻断 lifted（只有真正退出该章节——祖先标题不再出现在路径里——才恢复）。
    - 元信息章节下出现明确可播子标题时退出该章；正文仍由内部词逐句拦截。
    - 同一标题里同时含可播词与内部词时，内部词优先。
    """
    strong = meta = pending = False
    for heading in section_path or []:
        raw = heading or ""
        # 先识别全文括号内部标签（前置/后置/编号/多标签），再剥装饰：不能先剥掉
        # 【内部】再按可播词判词（B1）
        tagged_internal = _internal_tag_hit(raw)
        h = _CUE_BRACKET_RE.sub("", raw).strip()
        if tagged_internal or _STRONG_INTERNAL_SECTIONS.search(h):
            # 强内部命中：整棵子树保持阻断；待核 / 可播子标题都不能 lifted，
            # 只有真正退出该章节（祖先标题不再出现在路径里）才恢复。
            strong, meta, pending = True, False, False
            continue
        if strong:
            # 仍在强内部子树内：只记录待核标记，不解除阻断
            if _PENDING_SECTIONS.search(h):
                pending = True
            continue
        if _META_INTERNAL_SECTIONS.search(h):
            meta, pending = True, False
        elif _PENDING_SECTIONS.search(h):
            pending, meta = True, False
        elif _PLAYABLE_SECTIONS.search(h):
            meta, pending = False, False
    return (strong or meta), pending


def categorize_tables(blocks: list[Block]) -> dict[int, str]:
    """按表头把表格分为 qa / price / internal / script。"""
    by_table: dict[int, list[Block]] = {}
    for block in blocks:
        if block.kind == "table_cell":
            key = block.table_index if block.table_index is not None else -1
            by_table.setdefault(key, []).append(block)

    categories: dict[int, str] = {}
    for table_index, cells in by_table.items():
        columns = {c.col for c in cells}
        header = " ".join(c.text for c in cells if c.row == 0)
        if len(columns) <= 1:
            # 单列口播表：首行是正文，不是价格/规则表
            categories[table_index] = "script"
        elif _TABLE_QA_RE.search(header):
            categories[table_index] = "qa"
        elif _TABLE_PRICE_RE.search(header):
            categories[table_index] = "price"
        elif _TABLE_INTERNAL_RE.search(header):
            categories[table_index] = "internal"
        else:
            # 表头无法识别的多列表：不默认 script，独立标记待核（B3）
            categories[table_index] = TABLE_UNKNOWN
    return categories


# ---------------------------------------------------------------- 用途判定（P0-2）

def _has_q_marker(text: str) -> bool:
    return bool(_Q_PREFIX_RE.match(text or ""))


def _has_a_marker(text: str) -> bool:
    return bool(_A_PREFIX_RE.match(text or ""))


def strip_q_prefix(text: str) -> str:
    """去掉问句前缀「问：/请问：…」，保留问题本体。"""
    return _Q_PREFIX_RE.sub("", text or "").strip()


def strip_a_prefix(text: str) -> str:
    """去掉答句前缀「答：/主播答：…」，保留回答本体。"""
    return _A_PREFIX_RE.sub("", text or "").strip()


def _is_natural_question(text: str) -> bool:
    t = (text or "").strip()
    return bool(_Q_PREFIX_RE.match(t) or _NATURAL_QUESTION_RE.search(t))


def _internal_tag_hit(text: str) -> bool:
    """全文任意位置的括号标签命中内部关键词（前置/后置/编号/多标签，B1）。

    动作 / 镜头提示括号（展示/并排/特写…）豁免，不按内部备注处理。
    """
    if not text:
        return False
    for m in _TAG_ALL_RE.finditer(text):
        label = m.group(1)
        if label.startswith(_TAG_ACTION_PREFIX):
            continue
        if any(k in label for k in _TAG_INTERNAL_KW):
            return True
    return False


def _leading_internal_tag(text: str) -> bool:
    """开头括号标签命中内部关键词（先识别标签，再剥装饰）。"""
    return _internal_tag_hit(text)


# -- 鸭子类型访问：Block / to_source_dict 字典 / 后台 Shim 都兼容 --

def _b_text(b: object) -> str:
    if isinstance(b, dict):
        return str(b.get("text") or "")
    return str(getattr(b, "text", "") or "")


def _b_section_path(b: object) -> list[str]:
    if isinstance(b, dict):
        return list(b.get("section_path") or [])
    return list(getattr(b, "section_path", None) or [])


def _b_table_index(b: object):
    if isinstance(b, dict):
        return b.get("table_index")
    return getattr(b, "table_index", None)


def _b_is_header(b: object) -> bool:
    if isinstance(b, dict):
        return bool(b.get("is_table_header"))
    return bool(getattr(b, "is_table_header", False))


def _b_kind(b: object) -> str:
    if isinstance(b, dict):
        return str(b.get("kind") or "")
    return str(getattr(b, "kind", "") or "")


def _b_col(b: object):
    if isinstance(b, dict):
        return b.get("col")
    return getattr(b, "col", None)


def _b_row(b: object):
    if isinstance(b, dict):
        return b.get("row")
    return getattr(b, "row", None)


def _b_block_index(b: object):
    if isinstance(b, dict):
        return b.get("block_index")
    return getattr(b, "block_index", None)


def _header_is_qa(header: str) -> bool:
    h = header or ""
    has_q = ("问" in h) or re.search(r"(?<![A-Za-z])Q(?![A-Za-z])", h) is not None
    has_a = ("答" in h) or re.search(r"(?<![A-Za-z])A(?![A-Za-z])", h) is not None
    return has_q and has_a


def _is_q_block(b: object) -> bool:
    text = _b_text(b)
    return _has_q_marker(text) or _is_natural_question(text)


def _is_a_block(b: object) -> bool:
    return _has_a_marker(_b_text(b))


# 自然答句开头词：区别于口播反问后紧跟的普通叙述段（M5 防连坐）
_ANSWER_OPEN_RE = re.compile(
    r"^\s*(可以|能够|能|可以的|没问题|是的|对|当然|有的|没有|"
    r"直接|我们|酒店这边|套餐里|卡包含|门票包含|早餐包含)"
)


def _answer_like(text: str) -> bool:
    return bool(_ANSWER_OPEN_RE.match(text or ""))


def _adjacent_pair_flags(source: object, scope: list[object]) -> tuple[bool, bool]:
    """只按**真实相邻**关系判定：问句的下一相邻段是答句，或答句的上一相邻段是
    问句 → 成对（faq）；带问答标记 / 自然问句但找不到相邻搭档 → 孤句（待核）。

    不扫描整章 / 整表找任意搭档（M5）。``scope`` 必须已按文档顺序排好，且限定在
    同章节段落或同表同行单元格内。
    """
    pos = next(
        (i for i, b in enumerate(scope) if _b_block_index(b) == _b_block_index(source)),
        None,
    )
    if pos is None:
        return False, False
    prev = scope[pos - 1] if pos > 0 else None
    nxt = scope[pos + 1] if pos + 1 < len(scope) else None
    text = _b_text(source)
    has_marker = _has_q_marker(text) or _has_a_marker(text)

    if _has_q_marker(text) or _is_natural_question(text):
        if nxt is not None and (
            _is_a_block(nxt) or _answer_like(_b_text(nxt))
        ):
            return True, False
        return False, True
    if _is_a_block(source):
        if prev is not None and _is_q_block(prev):
            return True, False
        return False, has_marker
    if prev is not None and _is_q_block(prev) and _answer_like(text):
        return True, False
    return False, False


def _adjacent_pair_from_texts(texts: list[str]) -> tuple[bool, bool]:
    """旧 ``sibling_texts`` 列表回退：同样只按列表顺序的相邻关系判定。"""
    ordered = list(texts)
    paired = False
    orphan = False
    for i, t in enumerate(ordered):
        prev = ordered[i - 1] if i > 0 else None
        nxt = ordered[i + 1] if i + 1 < len(ordered) else None
        if _has_q_marker(t) or _is_natural_question(t):
            if nxt is not None and (
                _has_a_marker(nxt) or _answer_like(nxt)
            ):
                paired = True
            else:
                orphan = True
        elif _has_a_marker(t):
            if prev is not None and (
                _has_q_marker(prev) or _is_natural_question(prev)
            ):
                paired = True
            else:
                orphan = True
        elif prev is not None and (
            _has_q_marker(prev) or _is_natural_question(prev)
        ) and _answer_like(t):
            paired = True
    return paired, orphan


def _judge_usage_core(
    *,
    texts: list[str],
    section_path: list[str],
    table_header: str = "",
    table_category: str = "",
    sibling_texts: list[str] | None = None,
    source_kinds: list[str] | None = None,
    paired_qa: bool = False,
    orphan_qa: bool = False,
) -> UsageVerdict:
    """结合**完整章节路径 + 整表表头 + 相邻问答**判定条目用途（核心，零模型）。

    - ``internal``：内部 / 幕后章节或内部标签，不进播报池。
    - ``faq``：明确属于问答（问答表头 / 问答表型，或 FAQ 章节内成对问答），
      走独立审核栏，永不可提交。
    - ``pending_review``：识别不清（FAQ 章节内配对不全、孤立问答标记、未知表型），
      落待核，**不默认当 script**。
    - ``script``：只有能肯定是普通口播话术才放行。
    """
    internal, _ = _section_status(section_path)
    joined = " ".join(t for t in texts if t)
    if internal or _internal_tag_hit(joined):
        return UsageVerdict(USAGE_INTERNAL, "内部/幕后章节或内部标签下的条目，不进播报池")

    siblings = list(sibling_texts or [])
    all_texts = list(texts) + [t for t in siblings if t not in texts]

    # 出处原文为空 / 坐标解析不到：识别不清，落待核，不得默认当 script
    if not joined.strip() and not (table_header or "").strip() and not any(
        (t or "").strip() for t in siblings
    ):
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "出处原文为空或坐标解析不到，用途识别不清，待人工核定",
            clear=False,
        )

    header_qa = _header_is_qa(table_header)
    section_faq = bool(_FAQ_SECTION_RE.search(" ".join(section_path or [])))

    # B3：表头无法识别的多列表 → 整表待核，不默认 script
    if table_category == TABLE_UNKNOWN:
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "表头无法识别的多列表格，用途待人工核定", clear=False,
        )

    if table_category == "qa" or header_qa:
        if paired_qa or table_category == "qa":
            return UsageVerdict(USAGE_FAQ, "问答表头/表型识别为 FAQ，走独立审核栏")
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "问答表头下问/答配对识别不清，待人工核定用途", clear=False,
        )

    if section_faq:
        if paired_qa:
            return UsageVerdict(USAGE_FAQ, "问答章节内相邻成对问答，走独立审核栏")
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "问答章节内条目，问答配对/表型识别不清，待人工核定用途",
            clear=False,
        )

    if paired_qa:
        return UsageVerdict(USAGE_FAQ, "相邻问答成对，走独立审核栏")

    if orphan_qa:
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "含问答标记或自然问句但相邻搭档不清，待人工核定用途",
            clear=False,
        )

    # 未知结构（非问答章节、无问答表头、无显式前缀）：仅自然语气像问句的表格格，
    # 不冒充口播稿，落待核；新增检测只用于收紧，不用于放行。
    if any(_is_natural_question(t) for t in all_texts) and any(
        k == "table_cell" for k in (source_kinds or [])
    ):
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "表格结构识别不清，仅自然语气推断为问答，待人工核定", clear=False,
        )

    return UsageVerdict(USAGE_SCRIPT, "普通口播话术", clear=True)


def _scope_blocks(source: object, all_blocks: list[object]) -> list[object]:
    """同章节段落 / 同表同行单元格，按文档顺序返回（相邻判定的范围，M5）。

    单列表的问答按行上下相邻配对，邻域为整张表正文；多列表只在同一行内相邻。
    """
    table_index = _b_table_index(source)
    if table_index is not None:
        same_table = [b for b in all_blocks if _b_table_index(b) == table_index]
        cols = {_b_col(b) for b in same_table}
        if len(cols) <= 1:
            return same_table
        row = _b_row(source)
        return [b for b in same_table if _b_row(b) == row]
    section_path = _b_section_path(source)
    return [
        b for b in all_blocks
        if _b_section_path(b) == section_path and not _b_is_header(b)
    ]


def judge_usage_with_context(
    item_sources: list[object],
    all_blocks: list[object] | None = None,
) -> UsageVerdict:
    """完整上下文用途判定（第三轮契约函数）。

    - ``item_sources``：该条目引用的出处块（Block / 坐标字典 / 后台 Shim 鸭子类型）。
    - ``all_blocks``：该任务**全部**出处块（整表含表头行、同章节相邻问答、完整
      ``section_path``）；真读整表表头与兄弟格，不靠固定标记。
    """
    sources = [b for b in (item_sources or []) if b is not None]
    if not sources:
        return UsageVerdict(
            USAGE_PENDING_REVIEW, "缺少出处块，用途识别不清，待人工核定", clear=False,
        )
    all_blocks = list(all_blocks or [])
    first = sources[0]
    section_path = _b_section_path(first)
    texts = [_b_text(b) for b in sources]
    table_index = _b_table_index(first)

    header = ""
    category = ""
    siblings: list[str] = []
    kinds: list[str] = []
    if table_index is not None:
        same_table = [b for b in all_blocks if _b_table_index(b) == table_index]
        header = " ".join(_b_text(b) for b in same_table if _b_is_header(b))
        cols = {_b_col(b) for b in same_table}
        if len(cols) <= 1:
            # 单列口播表：首行是正文不是真表头，全部参与相邻问答配对
            body = same_table
        else:
            # 多列表：表头标签（家人问/主播答）不参与问/答成对识别
            body = [b for b in same_table if not _b_is_header(b)]
        siblings = [_b_text(b) for b in body]
        if all_blocks:
            category = categorize_tables(all_blocks).get(table_index, "")
        kinds = [_b_kind(b) for b in sources]
    else:
        siblings = [
            _b_text(b) for b in all_blocks
            if _b_section_path(b) == section_path and not _b_is_header(b)
        ]

    # 相邻配对：逐出处块在其真实邻域（同章节 / 同表同行）内判定，不取整章任意搭档
    paired_qa = False
    orphan_qa = False
    if all_blocks:
        for source in sources:
            scope = _scope_blocks(source, all_blocks)
            paired, orphan = _adjacent_pair_flags(source, scope)
            paired_qa = paired_qa or paired
            orphan_qa = orphan_qa or orphan
    else:
        paired_qa, orphan_qa = _adjacent_pair_from_texts(siblings + texts)

    return _judge_usage_core(
        texts=texts,
        section_path=section_path,
        table_header=header,
        table_category=category,
        sibling_texts=siblings,
        source_kinds=kinds,
        paired_qa=paired_qa,
        orphan_qa=orphan_qa,
    )


def judge_usage(
    *,
    text: str = "",
    section_path: list[str] | None = None,
    table_header: str = "",
    table_category: str = "",
    sibling_texts: list[str] | None = None,
) -> UsageVerdict:
    """薄封装：保留旧关键字签名，内部委托完整上下文判定核心。"""
    siblings = list(sibling_texts or [])
    paired_qa, orphan_qa = _adjacent_pair_from_texts(siblings + [text])
    return _judge_usage_core(
        texts=[text],
        section_path=list(section_path or []),
        table_header=table_header,
        table_category=table_category,
        sibling_texts=siblings,
        paired_qa=paired_qa,
        orphan_qa=orphan_qa,
    )


def rejudge_usage(
    source: "Block | dict[str, object]",
    blocks: list[object] | None = None,
) -> UsageVerdict:
    """按原文坐标重判用途：提交侧事务内调用，**不信存量 usage 标签**。

    薄封装：传入全量 ``blocks`` 时委托 :func:`judge_usage_with_context` 补齐
    整表表头 / 兄弟格 / 同章节相邻问答；缺全量块时按坐标字段最小上下文重判。
    """
    if blocks is not None:
        return judge_usage_with_context([source], blocks)

    if isinstance(source, Block):
        text = source.text or ""
        section_path = list(source.section_path or [])
    else:
        text = str(source.get("text") or "")
        section_path = list(source.get("section_path") or [])

    return _judge_usage_core(
        texts=[text],
        section_path=section_path,
        table_header="",
        table_category="",
        sibling_texts=[],
    )


# ---------------------------------------------------------------- P0 拦截

def evaluate_block(
    block: Block,
    context: dict[str, str] | None = None,
) -> Verdict:
    """P0 + P1 单块判定。

    ``context`` 携带 ``internal_section`` / ``pending_section`` / ``table_category``。
    结构块（标题/表头）同样不可播，但原因不同。
    """
    context = context or {}
    text = block.text
    if not text:
        return Verdict(False, R_INTERNAL_NOTE, "空块")

    category = context.get("table_category", "")

    # 1) 内部/场控/隐私章节归属优先于表型与可播标签：章节判定对段落、表格、
    #    子标题统一生效（标题本身在结构骨架分支单独保留为结构块）。
    if context.get("internal_section") and not block.is_heading:
        if block.kind == "table_cell":
            return Verdict(False, R_INTERNAL_TABLE, "内部规则章节下的表格，不进播报池")
        return Verdict(False, R_INTERNAL_NOTE, "内部规则章节下的备注，不进播报池")

    # 2) 内部规则表整表抑制（先于占位/隐私判定，避免表内备注被当成可播阻断稿）
    if block.kind == "table_cell" and category == "internal":
        return Verdict(False, R_INTERNAL_TABLE, "内部规则表，不进播报池")

    # 3) 结构骨架：标题 / 分隔线 / 目录页码
    if block.is_heading:
        return Verdict(False, R_HEADING, "章节标题（保结构保留，标题本身不播）")
    if _SEPARATOR_RE.match(text):
        return Verdict(False, R_INTERNAL_NOTE, "分隔线元信息，不进播报池")
    if _PAGE_ONLY_RE.match(text) or _TOC_LEADER_RE.search(text):
        return Verdict(False, R_TOC_PAGE, "目录页码/页码行，不进播报池")

    # 4) 内部形态：括号标签（全文任意位置，前置/后置/编号/多标签）/ 旁注 /
    #    轮次条目标题 / 步骤提示 / 主推摘要
    if _internal_tag_hit(text):
        return Verdict(False, R_INTERNAL_NOTE, "内部备注标签，写给执行人看，不进播报池")
    if _PAREN_NOTE_RE.search(text):
        return Verdict(False, R_INTERNAL_NOTE, "旁注（说给你听），不进播报池")
    if (
        _ROUND_TITLE_RE.match(text) or _ITEM_TITLE_RE.match(text)
        or _CUE_NUMBER_RE.match(text) or _HOST_SUMMARY_RE.match(text)
    ):
        return Verdict(False, R_INTERNAL_NOTE, "轮次/条目标题/步骤提示/摘要，结构骨架，不播")
    if re.match(r"^\s*重要[:：]", text) or any(k in text for k in _INTERNAL_WORDS):
        return Verdict(False, R_INTERNAL_NOTE, "内部/规则/合规备注，不进播报池")

    inline_step, _ = parse_inline_label(text)
    if _STAGE_RE.search(text) and inline_step != STEP_OFFER:
        return Verdict(False, R_STAGE_DIRECTION, "场控指令/舞台动作，不进播报池")

    # 5) 硬阻断：明确不播/待核、占位符/倒计时（保留 blocked 条目，不成稿）
    if _DO_NOT_READ_RE.search(text):
        return Verdict(False, R_DO_NOT_READ, "明确标注不播/待核/待定，不进播报池")
    if "现场报数" in text:
        return Verdict(False, R_PLACEHOLDER, "现场报数/库存数未确定，不进播报池")
    if _COUNTDOWN_RE.search(text):
        return Verdict(False, R_PLACEHOLDER, "倒计时催单，信息未确定，不进播报池")
    if _PLACEHOLDER_RE.search(text):
        return Verdict(
            False, R_PLACEHOLDER_MANUAL,
            "含待填空白/未填时间日期，转人工补全后放行",
        )

    # 6) 隐私：只认真实手机号/证件号；裸词（身份证/账号报备）由内部表/章节抑制
    if _PHONE_RE.search(text) or _ID_RE.search(text):
        return Verdict(False, R_PRIVACY, "含真实联系方式/证件号，不进播报池")

    # 7) 表头：问答表/价格表表头保留为结构；单列口播表首行按正文处理
    if block.is_table_header:
        if category == "script":
            pass
        else:
            return Verdict(False, R_TABLE_HEADER, "表头行（保结构保留，不当话术）")

    return Verdict(True, "", "")


# ---------------------------------------------------------------- P2 七步归属

def parse_inline_label(text: str) -> tuple[str | None, str]:
    """剥离正文内联步骤标签（如「欢迎语｜……」），返回 (step_key, 剩余正文)。"""
    m = re.match(r"^\s*(?P<label>[^｜:：]{2,10})[｜:：]\s*(?P<rest>.*)$", text)
    if not m:
        return None, text
    label = m.group("label").strip()
    return STEP_LABELS.get(label), m.group("rest").strip()


def _match_steps(text: str) -> list[str]:
    return [step for step, keywords in _STEP_KEYWORDS.items() if any(k in text for k in keywords)]


def assign_step(
    section_path: list[str],
    text: str,
    inherited: str | None,
    allow_body_keyword: bool = True,
) -> StepAssignment:
    """归属到七步之一。内联标签/章节标题优先；正文关键词只兜底；无结构不硬凑。"""
    inline_step, _ = parse_inline_label(text)
    if inline_step:
        return StepAssignment(step=inline_step)

    heading_text = section_path[-1] if section_path else ""
    heading_hits = _match_steps(heading_text)
    if len(heading_hits) == 1:
        return StepAssignment(step=heading_hits[0])

    if inherited:
        return StepAssignment(step=inherited)

    if not allow_body_keyword:
        return StepAssignment(reason="表格话术步骤归属待人工判定")

    hits = _match_steps(text)
    if len(hits) == 1:
        return StepAssignment(step=hits[0])
    if len(hits) > 1:
        return StepAssignment(reason="正文同时触发多个步骤线索，归属待人工判定")
    return StepAssignment(reason="无明确结构线索，不硬凑七步，转人工")


# ---------------------------------------------------------------- P4 冲突

def _is_currency_price(fact: Fact) -> bool:
    """只有显式产品、货币单位的纯价格事实才参与互斥判定。"""
    if fact.attribute != ATTR_PRICE:
        return False
    if not fact.product.strip():
        return False
    if fact.unit not in ("元", "块", "块钱", "圆"):
        return False
    return bool(re.fullmatch(r"\d+(?:\.\d+)?", fact.normalized_value or ""))


def detect_conflicts(facts: list[Fact]) -> list[Conflict]:
    """同产品/房型 + 同属性 + 同单位 + 时段条件重叠才判互斥；计数/权益不混入。"""
    groups: dict[str, list[Fact]] = {}
    for fact in facts:
        if not _is_currency_price(fact):
            continue
        groups.setdefault(fact.conflict_key(), []).append(fact)

    conflicts: list[Conflict] = []
    for key, group in groups.items():
        values = {f.normalized_value for f in group if f.normalized_value}
        if len(values) > 1:
            conflict = Conflict(
                key=key,
                fact_ids=[f.fact_id or f.source_ids[0] for f in group],
                values=sorted(values),
                product=group[0].product,
                attribute=group[0].attribute,
            )
            for f in group:
                f.status = "conflict"
            conflicts.append(conflict)
    return conflicts


# ---------------------------------------------------------------- P3 条件保留

# 条件短语里的通用词：不参与「具体条件是否保留」的比对（共享通用词相同不算条件保留）
# 注意：周末 / 平日是区分性时段词，不能当通用词剥掉——「仅周末适用」与「仅平日适用」
# 互为未保留条件。
_CONDITION_GENERIC = {
    "仅", "部分", "至少", "除外", "不含", "无需", "限", "免费", "赠送",
    "适用", "不可用", "通用", "预约", "补差", "房型",
    "可以", "使用", "不可",
}
_CONDITION_TOKEN_RE = re.compile(r"[一-龥A-Za-z0-9]+")


def _condition_tokens(phrase: str) -> set[str]:
    """剥掉通用条件词后的具体限定 token（如「周末」「周一」「接送服务」）。"""
    return {t for t in _CONDITION_TOKEN_RE.findall(phrase or "") if t not in _CONDITION_GENERIC and len(t) > 1}


def missing_conditions(fact: Fact, draft_text: str) -> list[str]:
    """P3：主事实绑定的条件/例外短语若在成稿里缺失，返回缺失项。

    比对口径：先看整短语是否原样保留；否则按具体限定 token 子集判断，
    不能用数字相同或共享通用词（仅/除外/不含…）相同代替条件保留——
    「仅周末适用」与「仅周一适用」互为未保留条件。
    """
    missing: list[str] = []
    draft_norm = draft_text or ""
    draft_tokens = _condition_tokens(draft_norm)
    for phrase in fact.conditions:
        if not phrase:
            continue
        if phrase in draft_norm:
            continue
        phrase_tokens = _condition_tokens(phrase)
        if phrase_tokens and not (phrase_tokens <= draft_tokens):
            missing.append(phrase)
    return missing


# ---------------------------------------------------------------- 管线汇总

def apply_rules(blocks: list[Block], facts: list[Fact]) -> RulesResult:
    result = RulesResult()
    result.table_categories = categorize_tables(blocks)
    inherited_step: str | None = None

    for block in blocks:
        internal_section, pending_section = _section_status(block.section_path)

        context = {
            "internal_section": internal_section,
            "pending_section": pending_section,
            "table_category": result.table_categories.get(
                block.table_index if block.table_index is not None else -1, ""
            ),
        }
        verdict = evaluate_block(block, context)
        if not verdict.playable:
            if verdict.reason_code in BLOCKED_CODES or verdict.reason_code == R_PLACEHOLDER_MANUAL:
                result.blocked.append((block, verdict))
            elif verdict.reason_code in (R_HEADING, R_TABLE_HEADER):
                result.structural.append(block)
                if verdict.reason_code == R_HEADING:
                    assign = assign_step(block.section_path, block.text, None)
                    inherited_step = assign.step if not assign.ambiguous else inherited_step
            else:
                result.suppressed.append((block, verdict))
            continue

        assignment = assign_step(block.section_path, block.text, inherited_step)
        if assignment.ambiguous:
            result.ambiguous.append((block, assignment.reason))
        elif not assignment.step:
            result.ambiguous.append((block, assignment.reason))

        if context.get("pending_section"):
            result.pending_section_blocks.add(block.block_index)
        if _SOFT_PENDING_RE.search(block.text):
            result.soft_pending_blocks.add(block.block_index)
        if _ARITHMETIC_RE.search(block.text):
            result.arithmetic_blocks.add(block.block_index)
        if _SURCHARGE_RE.search(block.text):
            result.surcharge_blocks.add(block.block_index)
        result.playable.append(block)

    result.conflicts = detect_conflicts(facts)
    return result
