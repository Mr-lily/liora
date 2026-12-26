"""规则式事实抽取（V2 核心库，零模型、不调用任何模型）。

字段对齐契约 Fact：
``product, attribute, raw_value, normalized_value, unit, time_cond, conditions[],
source_ids[], status, origin, note``。

抽取纪律（C2b 门禁修订）：
- 价格表拆成**带坐标的待核事实**，不整表口播；折扣（X 折）不计为价格。
- 不建 statement 兜底事实；同一出处重复抽取的事实去重合并。
- 产品/房型只认原文显式的房型或版本名，**不回退章节标题**，避免跨轮次跨套餐混组。
- 段落只抽价格/房型/版本；权益、限制、餐数等结构化事实只从表格单元格抽。
- 条件与例外短语随主事实保留。状态一期一律 ``extracted``，不标 ``confirmed``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .docx_reader import Block

# ---- 属性类型 ----
ATTR_PRICE = "price"
ATTR_DATE = "date_range"
ATTR_RIGHTS = "rights"
ATTR_LIMIT = "limit"
ATTR_ROOM = "room_type"
ATTR_STATEMENT = "statement"

STATUS_EXTRACTED = "extracted"
STATUS_CONFIRMED = "confirmed"
STATUS_REJECTED = "rejected"
STATUS_CONFLICT = "conflict"

ORIGIN_WORD = "word"

_CURRENCY_UNITS = {"元", "块", "块钱", "圆"}
_COUNT_UNITS = {"份", "人", "晚", "间", "次", "张", "套", "条", "位", "餐"}

# ¥/￥ 前缀归到「元」；折扣（9.6 折）不参与价格抽取
_PRICE_RE = re.compile(
    r"[¥￥]?\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>元|块钱|块|圆)"
)
# 问答格只认货币符号或「元/圆」报价；裸「块」多为差价/口语，不进价格事实
_QA_PRICE_RE = re.compile(
    r"[¥￥]?\s*(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>元|圆)"
)
_COUNT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>份|人|晚|间|次|张|套|条|位|餐)"
)
_DISCOUNT_RE = re.compile(r"\d+(?:\.\d+)?\s*折")
_ROOM_RE = re.compile(
    r"(海景房|湖景房|山景房|园景房|大床房|双床房|标间|标准间|套房|亲子房|"
    r"家庭房|单间|大床|双床)"
)
_VERSION_RE = re.compile(r"(省内版|跨省版|双人份|单人份|[甲乙]区版)")

_DATE_PATTERNS = [
    # 完整年份日期（含年份，核对时不得丢年份）
    re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?"),
    re.compile(r"\d{4}[.-/]\d{1,2}[.-/]\d{1,2}"),
    # 月日范围端点
    re.compile(r"\d{1,2}月\d{1,2}日(?:到|至|—|–|-|~)\d{1,2}月\d{1,2}日?"),
    re.compile(r"周[一二三四五六日天](?:到|至|—|–|-|~)周?[一二三四五六日天]?"),
    re.compile(r"\d{1,2}月\d{1,2}日?"),
    re.compile(r"周[一二三四五六日天]"),
    re.compile(r"节假日(?:除外|通用|不适用|可用)?"),
    re.compile(r"平日|周末|旺季|淡季"),
]

_CONDITION_KEYWORDS = (
    "仅", "部分", "至少", "除外", "不含", "无需", "预约", "补差", "房型",
    "节假日", "平日", "周末", "限", "免费", "赠送", "适用", "不可用", "通用",
)
_CONDITION_SPLIT = re.compile(r"[，,。；;！!？?]")

_RIGHTS_KEYWORDS = ("包含", "权益", "赠送", "免费", "享", "提供", "门票", "早餐", "含")
_LIMIT_KEYWORDS = ("不含", "除外", "无需", "限", "不可用", "补差", "预约", "至少", "部分")


@dataclass
class Fact:
    fact_id: str | None
    product: str
    attribute: str
    raw_value: str
    normalized_value: str
    unit: str
    time_cond: str
    conditions: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)
    status: str = STATUS_EXTRACTED
    origin: str = ORIGIN_WORD
    note: str = ""

    def conflict_key(self) -> str:
        """P4 冲突分组键：产品/房型 ＋ 属性 ＋ 单位 ＋ 时段条件。"""
        return "|".join([
            (self.product or "").strip(),
            self.attribute,
            self.unit.strip(),
            self.time_cond.strip(),
        ])


# ---------------------------------------------------------------- 抽取辅助

def extract_date_phrases(text: str) -> list[str]:
    # 完整年份写法整体保留（年份参与核对，不拆成月日）
    year_phrases = _DATE_PATTERNS[0].findall(text) + _DATE_PATTERNS[1].findall(text)
    remainder = text
    for pat in (_DATE_PATTERNS[0], _DATE_PATTERNS[1]):
        remainder = pat.sub(" ", remainder)

    ranges = _DATE_PATTERNS[2].findall(remainder) + _DATE_PATTERNS[3].findall(remainder)
    phrases: list[str] = list(year_phrases) + ranges
    if not ranges:
        phrases += _DATE_PATTERNS[4].findall(remainder)
        phrases += _DATE_PATTERNS[5].findall(remainder)
    phrases += _DATE_PATTERNS[6].findall(text)
    phrases += _DATE_PATTERNS[7].findall(text)
    seen: set[str] = set()
    out: list[str] = []
    for p in phrases:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def extract_condition_phrases(text: str) -> list[str]:
    phrases: list[str] = []
    for clause in _CONDITION_SPLIT.split(text):
        clause = clause.strip()
        if clause and any(k in clause for k in _CONDITION_KEYWORDS):
            phrases.append(clause)
    return phrases


def _explicit_product(text: str) -> str:
    m = _ROOM_RE.search(text)
    if m:
        return m.group(1)
    v = _VERSION_RE.search(text)
    if v:
        return v.group(1)
    return ""


def _time_cond(text: str) -> str:
    return "；".join(extract_date_phrases(text))


def _source_id(block: Block) -> str:
    return f"b{block.block_index}"


def _row_product(blocks: list[Block], block: Block) -> str:
    """同行首列若是房型/版本，挂到该产品上；否则留空，不回退章节名。"""
    if block.kind != "table_cell" or block.table_index is None or block.row is None:
        return ""
    for other in blocks:
        if (
            other.kind == "table_cell"
            and other.table_index == block.table_index
            and other.row == block.row
            and other.col == 0
        ):
            product = _explicit_product(other.text)
            if product:
                return product
    return ""


def _make_fact(
    blocks: list[Block],
    block: Block,
    attribute: str,
    raw_value: str,
    normalized_value: str,
    unit: str,
    note: str = "",
) -> Fact:
    return Fact(
        fact_id=None,
        product=_explicit_product(block.text) or _row_product(blocks, block),
        attribute=attribute,
        raw_value=raw_value.strip(),
        normalized_value=normalized_value.strip(),
        unit=unit,
        time_cond=_time_cond(block.text),
        conditions=extract_condition_phrases(block.text),
        source_ids=[_source_id(block)],
        note=note,
    )


def _dedupe(facts: list[Fact]) -> list[Fact]:
    """同产品/属性/原值/单位/时段的重复事实合并出处。"""
    merged: dict[tuple, Fact] = {}
    for fact in facts:
        key = (
            fact.product, fact.attribute, fact.raw_value,
            fact.unit, fact.time_cond, tuple(fact.conditions),
        )
        if key in merged:
            existing = merged[key]
            for sid in fact.source_ids:
                if sid not in existing.source_ids:
                    existing.source_ids.append(sid)
        else:
            merged[key] = fact
    return list(merged.values())


# ---------------------------------------------------------------- 主入口

def extract_facts(
    blocks: list[Block],
    table_categories: dict[int, str] | None = None,
) -> list[Fact]:
    """抽取事实。``table_categories`` 标注表格用途，internal 表不产事实。"""
    if table_categories is None:
        # 延迟导入避免 facts ↔ rules 循环依赖；未传分类时按表头自行归类
        from .rules import categorize_tables
        table_categories = categorize_tables(blocks)
    facts: list[Fact] = []

    for block in blocks:
        text = block.text
        if not text or block.is_heading or block.is_table_header:
            continue
        # 一期规则抽取只从结构化表格单元格产事实；段落事实交人工条目溯源，
        # 避免把口播句误抽成待核事实（过度抽取）。
        if block.kind != "table_cell":
            continue
        category = table_categories.get(block.table_index)
        if category == "internal":
            continue

        # 折扣片段先摘掉，避免 9.6 被当成价格数字
        clean_text = _DISCOUNT_RE.sub(" ", text)

        if category in ("price", "qa"):
            price_re = _PRICE_RE if category == "price" else _QA_PRICE_RE
            for m in price_re.finditer(clean_text):
                facts.append(_make_fact(
                    blocks, block, ATTR_PRICE, m.group(0), m.group("num"), m.group("unit"),
                    note="价格表条目，待人工核对" if category == "price" else "",
                ))
            if category in ("price", "qa"):
                dates = extract_date_phrases(text)
                if dates:
                    facts.append(_make_fact(
                        blocks, block, ATTR_DATE, "；".join(dates), "；".join(dates), "",
                    ))

    return _dedupe(facts)
