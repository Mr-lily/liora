"""Word 话术导入 V2 · FAQ 审核稿（一期只出审核稿）。

职责边界（对齐冻结契约 T-013 第 5 节、方案开工稿第 4 节）：
- 把「已确认事实 ＋ 原文出处」整理成 FAQ 审核稿：问法、关键词、适用条件、
  答案原文与出处坐标、审核状态。
- **只出审核稿**：不导出、不写 ``scripts`` 表、不进播报池；导出开关一期默认关闭。
- 关键词与适用条件都是数据字段，本模块不写死任何业务文案，也不做关键词匹配/打分。
- 自包含：只用标准库，**不 import 同包其他模块**（docx_reader / facts / rules /
  templates / draft / validator 由其他执行方并行编写，本模块不依赖它们）。

审核状态：
- ``pending_review`` 默认值：人工尚未核准，禁止进播报池。
- ``approved``：人工核准后才可被门禁/导出流程放行。
- ``rejected``：核否决。
- ``blocked``：阻断（缺日期/人数/房型等必要条件、含未填占位、事实冲突等）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

# ---- 审核状态 ----
STATUS_PENDING = "pending_review"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_BLOCKED = "blocked"

VALID_STATUSES = (STATUS_PENDING, STATUS_APPROVED, STATUS_REJECTED, STATUS_BLOCKED)

# ---- 条件类型（数据字段取值，匹配 facts.py 的属性口径，不绑定具体业务） ----
COND_DATE_RANGE = "date_range"      # 日期范围 / 有效期 / 节假日
COND_PARTY_SIZE = "party_size"      # 人数 / 份数
COND_ROOM_TYPE = "room_type"         # 房型
COND_EXCLUSION = "exclusion"         # 除外 / 不含 / 另收
COND_RESERVATION = "reservation"     # 预约 / 补差 / 改期
COND_PRICE = "price"                 # 价格 / 加价
COND_RIGHTS = "rights"               # 包含权益
COND_OTHER = "other"

VALID_CONDITION_KINDS = (
    COND_DATE_RANGE, COND_PARTY_SIZE, COND_ROOM_TYPE, COND_EXCLUSION,
    COND_RESERVATION, COND_PRICE, COND_RIGHTS, COND_OTHER,
)

# 未填占位：答案里出现这些，说明还需要人工/听众补信息，不得放行。
_PLACEHOLDER_PATTERNS = (
    re.compile(r"【[^】]*】"),       # 【待填】【现场报数】
    re.compile(r"_{2,}"),           # ______
    re.compile(r"待填|待定|待核|未确认"),
)

_BLANK_KEYWORD = re.compile(r"^\s*$")


def _clean_text(value: Any) -> str:
    """去首尾空白；非字符串一律转成空串，避免脏数据混进审核稿。"""
    if value is None:
        return ""
    return str(value).strip()


def clean_keywords(values: Iterable[Any]) -> list[str]:
    """清洗关键词：去空白、去纯空白项、去重保序。

    纯空白关键词直接剔除（对应门禁边界：空关键词 / 纯空白直接拒绝）。
    """
    out: list[str] = []
    seen: set[str] = set()
    for raw in values or []:
        kw = _clean_text(raw)
        if _BLANK_KEYWORD.match(kw):
            continue
        if kw not in seen:
            seen.add(kw)
            out.append(kw)
    return out


def _has_unresolved_placeholder(text: str) -> bool:
    """答案里是否还留着需要补充的占位（库存份数、时间、未核事实等）。"""
    t = _clean_text(text)
    return any(pat.search(t) for pat in _PLACEHOLDER_PATTERNS)


# ---------------------------------------------------------------- 出处坐标

@dataclass(frozen=True)
class SourceRef:
    """答案在 Word 原文里的出处坐标（对齐契约 Source 最小对象；不编页码）。"""

    source_id: str
    doc_title: str = ""
    section_path: tuple[str, ...] = ()
    block_index: int | None = None
    table_index: int | None = None
    row: int | None = None
    col: int | None = None
    char_start: int | None = None
    char_end: int | None = None
    text: str = ""

    @classmethod
    def from_dict(cls, record: dict[str, Any]) -> "SourceRef":
        return cls(
            source_id=_clean_text(record.get("source_id")),
            doc_title=_clean_text(record.get("doc_title")),
            section_path=tuple(_clean_text(x) for x in record.get("section_path") or ()),
            block_index=_as_int(record.get("block_index")),
            table_index=_as_int(record.get("table_index")),
            row=_as_int(record.get("row")),
            col=_as_int(record.get("col")),
            char_start=_as_int(record.get("char_start")),
            char_end=_as_int(record.get("char_end")),
            text=_clean_text(record.get("text")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "doc_title": self.doc_title,
            "section_path": list(self.section_path),
            "block_index": self.block_index,
            "table_index": self.table_index,
            "row": self.row,
            "col": self.col,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "text": self.text,
        }


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 条件

@dataclass(frozen=True)
class Condition:
    """适用条件：日期范围 / 人数 / 房型 / 除外 / 预约补差等。

    ``required=True`` 表示该条件是答案成立的必要前提，必须原样写进批准答案，
    并在下发正文中核到——调度器不会自动补条件。
    """

    kind: str
    value: str
    required: bool = True
    note: str = ""

    @classmethod
    def from_dict(cls, record: dict[str, Any]) -> "Condition":
        kind = _clean_text(record.get("kind")) or COND_OTHER
        if kind not in VALID_CONDITION_KINDS:
            kind = COND_OTHER
        return cls(
            kind=kind,
            value=_clean_text(record.get("value")),
            required=bool(record.get("required", True)),
            note=_clean_text(record.get("note")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "value": self.value,
            "required": self.required,
            "note": self.note,
        }


# ---------------------------------------------------------------- FAQ 审核条目

@dataclass
class FaqReviewItem:
    faq_id: str
    product: str
    question_variants: list[str]
    keywords: list[str]
    conditions: list[Condition]
    answer_text: str
    source_refs: list[SourceRef]
    status: str = STATUS_PENDING
    notes: str = ""

    # ---- 派生属性 ----

    @property
    def is_approved(self) -> bool:
        return self.status == STATUS_APPROVED

    @property
    def unresolved_placeholder(self) -> bool:
        return _has_unresolved_placeholder(self.answer_text)

    def missing_required_conditions(self) -> list[Condition]:
        """必填条件里，取值没有原样出现在答案正文中的那些（条件丢失 → 阻断）。"""
        missing: list[Condition] = []
        body = _clean_text(self.answer_text)
        for cond in self.conditions:
            if not cond.required:
                continue
            if cond.value and cond.value not in body:
                missing.append(cond)
        return missing

    def to_dict(self) -> dict[str, Any]:
        return {
            "faq_id": self.faq_id,
            "product": self.product,
            "question_variants": list(self.question_variants),
            "keywords": list(self.keywords),
            "conditions": [c.to_dict() for c in self.conditions],
            "answer_text": self.answer_text,
            "source_refs": [s.to_dict() for s in self.source_refs],
            "status": self.status,
            "notes": self.notes,
        }


# ---------------------------------------------------------------- 审核稿装配

# 事实属性 → FAQ 条件类型（对齐 facts.py 属性口径，不绑定具体业务）
_ATTR_TO_CONDITION_KIND = {
    "price": COND_PRICE,
    "date_range": COND_DATE_RANGE,
    "rights": COND_RIGHTS,
    "limit": COND_EXCLUSION,
    "room_type": COND_ROOM_TYPE,
}


def _source_ref_from_block(block: Any, doc_title: str) -> SourceRef:
    """从 Block 风格对象（坐标属性齐备）装配出处坐标；取不到的字段留空。"""
    section = getattr(block, "section_path", None) or []
    return SourceRef(
        source_id=f"b{getattr(block, 'block_index', '')}" if getattr(block, "block_index", None) is not None else "",
        doc_title=doc_title,
        section_path=tuple(section),
        block_index=getattr(block, "block_index", None),
        table_index=getattr(block, "table_index", None),
        row=getattr(block, "row", None),
        col=getattr(block, "col", None),
        char_start=getattr(block, "char_start", None),
        char_end=getattr(block, "char_end", None),
        text=getattr(block, "text", "") or "",
    )


def _conditions_from_facts(facts: list[Any]) -> list[Condition]:
    conditions: list[Condition] = []
    for fact in facts:
        attr = getattr(fact, "attribute", "")
        kind = _ATTR_TO_CONDITION_KIND.get(attr, COND_OTHER)
        value = getattr(fact, "raw_value", "") or getattr(fact, "normalized_value", "")
        if not value:
            continue
        conditions.append(Condition(kind=kind, value=_clean_text(value), required=True))
        for cond in getattr(fact, "conditions", []) or []:
            if cond:
                conditions.append(Condition(kind=kind, value=_clean_text(cond), required=True))
    return conditions


def build_review_draft(
    *,
    items: Iterable[Any] | None = None,
    facts: list[Any] | None = None,
    blocks: list[Any] | None = None,
    product: str = "",
    doc_title: str = "",
) -> "ReviewDraft":
    """从（已确认/待核事实 ＋ 原文块/条目）生成 FAQ 审核稿。

    - 只收录 ``usage == "faq"`` 的条目；脚本 / 内部条目不进审核稿。
    - 产出仅为 ``ReviewDraft`` 审核视图：**不写 ``scripts`` 表、不进播报池**；
      库层条目不预设 ``approved``，一律留 ``pending_review``，由人工核准后走独立审核栏。
    - 入参鸭子类型（DraftItem / Fact / Block 风格对象即可），本模块不反向依赖同包类型。
    """
    facts = list(facts or [])
    blocks = list(blocks or [])
    block_by_index = {
        getattr(b, "block_index", None): b for b in blocks if getattr(b, "block_index", None) is not None
    }
    fact_by_id = {getattr(f, "fact_id", None): f for f in facts}

    records: list[dict[str, Any]] = []
    for item in items or []:
        if getattr(item, "usage", "script") != "faq":
            continue

        source_refs: list[SourceRef] = []
        for sid in getattr(item, "source_ids", []) or []:
            block = None
            if isinstance(sid, str) and sid.startswith("b") and sid[1:].isdigit():
                block = block_by_index.get(int(sid[1:]))
            if block is not None:
                source_refs.append(_source_ref_from_block(block, doc_title))
            else:
                source_refs.append(SourceRef(source_id=_clean_text(sid), doc_title=doc_title))

        attached = [
            fact_by_id[fid] for fid in (getattr(item, "fact_ids", []) or [])
            if fid in fact_by_id
        ]
        conditions = _conditions_from_facts(attached)

        question_variants = [v for v in (getattr(item, "keywords", []) or []) if v]
        source_text = getattr(item, "source_text", "") or ""
        if source_text and not question_variants:
            question_variants = [source_text]

        records.append({
            "faq_id": getattr(item, "item_id", "") or "",
            "product": product,
            "question_variants": question_variants,
            "keywords": list(getattr(item, "keywords", []) or []),
            "conditions": [c.to_dict() for c in conditions],
            "answer_text": getattr(item, "draft_text", "") or "",
            "source_refs": [s.to_dict() for s in source_refs],
            "status": STATUS_PENDING,
            "notes": getattr(item, "blocking_reason", "") and "; ".join(item.blocking_reason) or "",
        })

    return ReviewDraft.compile(records)


def _validate_item(item: FaqReviewItem) -> list[str]:
    """通用校验（不含业务文案）：返回问题清单，空列表即通过校验。"""
    issues: list[str] = []

    if not _clean_text(item.faq_id):
        issues.append("缺少 faq_id")
    if not item.question_variants:
        issues.append("没有任何问法")
    elif any(not _clean_text(v) for v in item.question_variants):
        issues.append("存在空白问法")
    if not item.keywords:
        issues.append("关键词为空或全为空白，直接拒绝")
    if not _clean_text(item.answer_text):
        issues.append("答案原文为空")
    if item.is_approved and not item.source_refs:
        issues.append("已批准条目必须带原文出处")
    if item.unresolved_placeholder:
        issues.append("答案仍含未填占位，需要补充后才可播报")
    for cond in item.missing_required_conditions():
        issues.append(f"必填条件未写进答案：{cond.kind}={cond.value}")
    return issues


def _build_item(record: dict[str, Any]) -> FaqReviewItem:
    status = _clean_text(record.get("status")) or STATUS_PENDING
    if status not in VALID_STATUSES:
        status = STATUS_PENDING
    variants = [_clean_text(v) for v in record.get("question_variants") or record.get("variants") or []]
    variants = [v for v in variants if v]
    sources_raw = record.get("source_refs") or record.get("sources") or []
    conditions_raw = record.get("conditions") or []
    item = FaqReviewItem(
        faq_id=_clean_text(record.get("faq_id") or record.get("id")),
        product=_clean_text(record.get("product")),
        question_variants=variants,
        keywords=clean_keywords(record.get("keywords")),
        conditions=[Condition.from_dict(c) for c in conditions_raw],
        answer_text=_clean_text(record.get("answer_text") or record.get("answer")),
        source_refs=[SourceRef.from_dict(s) for s in sources_raw],
        status=status,
        notes=_clean_text(record.get("notes")),
    )
    # 含未填占位的条目不得保留 approved 状态：需要听众/人工补信息，只留审核稿。
    if item.unresolved_placeholder and item.is_approved:
        item.status = STATUS_BLOCKED
    return item


@dataclass
class ReviewDraft:
    """一份 FAQ 审核稿：条目清单 ＋ 逐条校验问题；一期不落库、不导出。"""

    items: list[FaqReviewItem] = field(default_factory=list)
    issues: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def compile(cls, records: Iterable[dict[str, Any]]) -> "ReviewDraft":
        """从已确认事实/出处记录装配审核稿；关键词、条件全部来自记录字段。"""
        items: list[FaqReviewItem] = []
        issues: dict[str, list[str]] = {}
        for record in records:
            item = _build_item(record)
            item_issues = _validate_item(item)
            if item_issues:
                issues[item.faq_id or "<no-id>"] = item_issues
            items.append(item)
        return cls(items=items, issues=issues)

    # ---- 分组 ----

    def approved(self) -> list[FaqReviewItem]:
        """人工核准且校验通过的条目；这是唯一可被门禁/导出流程考虑的集合。"""
        return [it for it in self.items if it.is_approved and not self.issues.get(it.faq_id)]

    def pending_review(self) -> list[FaqReviewItem]:
        return [it for it in self.items if it.status == STATUS_PENDING]

    def blocked(self) -> list[FaqReviewItem]:
        return [it for it in self.items if it.status == STATUS_BLOCKED]

    def rejected(self) -> list[FaqReviewItem]:
        return [it for it in self.items if it.status == STATUS_REJECTED]

    def releaseable(self) -> list[FaqReviewItem]:
        """可放行条目：approved ＋ 无校验问题 ＋ 无未填占位。

        答复需要听众补充日期/人数等信息才能成立的条目，不会出现在这里。
        """
        return [
            it for it in self.approved()
            if not it.unresolved_placeholder and not it.missing_required_conditions()
        ]

    def to_review_rows(self) -> list[dict[str, Any]]:
        """审核稿视图（只用于人工核对）：不写库、不导出播报池。"""
        rows = []
        for it in self.items:
            row = it.to_dict()
            row["issues"] = list(self.issues.get(it.faq_id, []))
            row["releaseable"] = it in self.releaseable()
            rows.append(row)
        return rows


__all__ = [
    "SourceRef", "Condition", "FaqReviewItem", "ReviewDraft", "build_review_draft",
    "STATUS_PENDING", "STATUS_APPROVED", "STATUS_REJECTED", "STATUS_BLOCKED",
    "VALID_STATUSES", "VALID_CONDITION_KINDS", "clean_keywords",
    "COND_DATE_RANGE", "COND_PARTY_SIZE", "COND_ROOM_TYPE", "COND_EXCLUSION",
    "COND_RESERVATION", "COND_PRICE", "COND_RIGHTS", "COND_OTHER",
]
