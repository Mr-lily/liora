"""Word 话术导入 V2 临时任务表（C4）。

四张表靠 ``create_all`` 自建，**不改既有表结构**；只存本次导入的临时事实与成稿，
不写话术库（``scripts``）。字段对齐冻结契约第 3 节「最小对象字段」。

- ``WordImportJob``：任务状态机与检查点；临时数据按账号/任务保存，24 小时过期。
- ``WordImportSource``：带坐标的原文块（无页码，不编页码）。
- ``WordImportFact``：抽取/人工核对后的事实，``origin`` 区分 Word 原文与人工补证。
- ``WordImportItem``：三栏成稿条目（原文 / 事实与出处 / 成稿）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlmodel import JSON, Column, Field, SQLModel

from . import utcnow

# ---- 任务阶段（契约：排队 → 解析 → 分类/制稿 → 待核 → 可提交） ----
STAGE_QUEUED = "queued"
STAGE_PARSING = "parsing"
STAGE_DRAFTING = "drafting"
STAGE_REVIEW = "review"
STAGE_COMMITTABLE = "committable"

# ---- 任务生命周期状态 ----
STATUS_ACTIVE = "active"
STATUS_CANCELED = "canceled"
STATUS_FAILED = "failed"
STATUS_EXPIRED = "expired"
STATUS_BUDGET_EXHAUSTED = "budget_exhausted"
# 已提交：成功写入话术库并留存真实回执；向导生命周期终态，不可再改判 / 重生成 / 二次提交
STATUS_COMMITTED = "committed"

_TERMINAL_STATUSES = {
    STATUS_CANCELED, STATUS_FAILED, STATUS_EXPIRED, STATUS_BUDGET_EXHAUSTED, STATUS_COMMITTED,
}

# ---- Item 状态（契约 Item.status） ----
ITEM_PENDING = "pending"
ITEM_BLOCKED = "blocked"
ITEM_COMMITTABLE = "committable"
ITEM_COMMITTED = "committed"

# ---- Item 用途分类（P0-2 门禁：只有 script 可进播报库） ----
USAGE_SCRIPT = "script"                    # 可口播话术，唯一允许提交入库的用途
USAGE_FAQ = "faq"                           # 问答审核稿，永不 committable、不进播报库
USAGE_INTERNAL = "internal"                  # 内部备注 / 场控 / 幕后，不进播报库
USAGE_PENDING_REVIEW = "pending_review"      # 待核条目，人工核准前不进播报库
USAGE_VALID = (USAGE_SCRIPT, USAGE_FAQ, USAGE_INTERNAL, USAGE_PENDING_REVIEW)

# ---- Fact 状态 / 来源 ----
FACT_EXTRACTED = "extracted"
FACT_CONFIRMED = "confirmed"
FACT_REJECTED = "rejected"
FACT_CONFLICT = "conflict"

ORIGIN_WORD = "word"
ORIGIN_MANUAL = "manual"


class WordImportJob(SQLModel, table=True):
    """一次 Word 导入任务。临时数据，24 小时后不可继续提交。"""

    __tablename__ = "word_import_jobs"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    # 任务绑定的内部房间（live_rooms.id）；全局池（NULL）禁止写入话术库
    room_id: int | None = Field(default=None, foreign_key="live_rooms.id")
    template_id: str = ""
    template_version: str = ""
    doc_sha256: str = ""
    idempotency_key: str = Field(index=True, default="")

    stage: str = STAGE_QUEUED
    status: str = STATUS_ACTIVE
    # 修订号：事实改动 / 单条重生成后递增；旧修订号提交 → 409
    revision: int = 1
    # 后台独占认领：认领工作者标识与认领时间；未认领为 None
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    # 过期清理标记：原文件 / 出处原文 / 临时稿已擦除，只保留回执等必要记录
    scrubbed: bool = False

    # 预算记账：{requests, input_tokens, output_tokens, amount_cny, budget_exhausted}
    cost: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    # 检查点载荷：原始文件字节（base64）、警告、失败原因、缓存键、上次提交回执
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    # 上次成功提交回执：{created_ids, skipped, blocked, idempotency_key}；重复提交幂等返回它
    receipt: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))

    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime = Field(default_factory=utcnow)

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL_STATUSES

    @property
    def is_canceled(self) -> bool:
        return self.status == STATUS_CANCELED


class WordImportSource(SQLModel, table=True):
    """一条获准显示的原文坐标块。"""

    __tablename__ = "word_import_sources"

    job_id: int = Field(primary_key=True, index=True, foreign_key="word_import_jobs.id")
    source_id: str = Field(primary_key=True)
    doc_sha256: str = ""
    kind: str = ""  # paragraph | table_cell
    section_path: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    block_index: int = 0
    table_index: int | None = None
    row: int | None = None
    col: int | None = None
    char_start: int = 0
    char_end: int = 0
    text: str = ""


class WordImportFact(SQLModel, table=True):
    """一条事实；``origin=manual`` 表示人工补证/改判，与 Word 原文分开标注。"""

    __tablename__ = "word_import_facts"

    job_id: int = Field(primary_key=True, index=True, foreign_key="word_import_jobs.id")
    fact_id: str = Field(primary_key=True)
    product: str = ""
    attribute: str = ""
    raw_value: str = ""
    normalized_value: str = ""
    unit: str = ""
    time_cond: str = ""
    conditions: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    source_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    status: str = FACT_EXTRACTED
    origin: str = ORIGIN_WORD
    note: str = ""


class WordImportItem(SQLModel, table=True):
    """一条三栏成稿条目。"""

    __tablename__ = "word_import_items"

    job_id: int = Field(primary_key=True, index=True, foreign_key="word_import_jobs.id")
    item_id: str = Field(primary_key=True)
    revision: int = 1
    # 用途分类：只有 script 可提交入库；faq/internal/pending_review 一律门禁拦截
    usage: str = USAGE_SCRIPT

    source_text: str = ""
    facts_text: str = ""
    draft_text: str = ""
    step: str | None = None
    role: str = "anchor"
    trigger: str = "always"
    keywords: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    source_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    fact_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    status: str = ITEM_PENDING
    blocking_reason: list[str] = Field(default_factory=list, sa_column=Column(JSON))
