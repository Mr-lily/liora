"""任务状态机与分阶段持久化（C4，返修 B：后台化 / 原子提交 / 试点隔离 / 清理）。

阶段：排队 → 解析 → 分类/制稿 → 待核 → 可提交；另有取消 / 失败 / 过期 / 预算耗尽。

返修后纪律（对齐外部评审 P0-2 / P1-2 / P1-3 / P1-4）：

- ``POST /jobs`` 只持久化入队并回任务号，**不在回 202 前同步跑完整管线**；后台工作者
  独占认领任务执行；取消 / 过期后迟到结果一律丢弃。
- ``GET /jobs/{id}`` 只读已持久化阶段，**不重跑检查点**；轮询用 ``stage`` 表示进度。
- 提交按「用途 + 审核状态」双重拒绝：``usage != script`` 或状态非 committable 的条目
  整批不写；修订号在事务内条件更新校验（不是先读后写）；回执按提交键 + 请求指纹留存，
  同键异请求拒绝。
- 试点隔离：总开关打开后，仍需账号在获批名单、房间在内部测试房间名单（默认空 = 未开放）。
- 过期后不再返回原文；原文件、出处与临时稿被擦除，只留回执等必要记录。
- 解析缓存复用一期不启用；即便未来复用解析，也绝不同步复用人工确认。

本模块不调用旧提交的 ``_prefetch_in_background`` / ``_reload_running_tasks``，
也不发起任何真实模型或 TTS 调用。
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import update as sa_update
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, delete, select

from ...db.session import engine
from ...models import (
    LiveRoom,
    LiveTask,
    Role,
    Script,
    TaskStatus,
    WordImportFact,
    WordImportItem,
    WordImportJob,
    WordImportSource,
    FACT_CONFLICT,
    FACT_CONFIRMED,
    FACT_EXTRACTED,
    FACT_REJECTED,
    ITEM_BLOCKED,
    ITEM_COMMITTABLE,
    ITEM_COMMITTED,
    ITEM_PENDING,
    ORIGIN_MANUAL,
    STATUS_ACTIVE,
    STATUS_BUDGET_EXHAUSTED,
    STATUS_CANCELED,
    STATUS_COMMITTED,
    STATUS_EXPIRED,
    STATUS_FAILED,
    STAGE_DRAFTING,
    STAGE_PARSING,
    STAGE_QUEUED,
    STAGE_REVIEW,
    STAGE_COMMITTABLE,
)
from ...models.word_import import (
    USAGE_FAQ,
    USAGE_INTERNAL,
    USAGE_PENDING_REVIEW,
    USAGE_SCRIPT,
)
from ..room_boundary import RoomOccupied, assert_room_free, begin_room_write, room_serial
from . import (
    DocxSecurityError,
    DraftItem,
    Fact,
    apply_rules,
    build_items,
    extract_facts,
    get_template,
    read_docx,
    run_pipeline,
    validate_items,
)
from .cost import BudgetLedger

log = logging.getLogger("ailive.word_v2.jobs")

TEMP_TTL = timedelta(hours=24)

_VALID_FACT_STATUSES = {FACT_EXTRACTED, FACT_CONFIRMED, FACT_REJECTED, FACT_CONFLICT}

# 解析缓存复用一期保持不启用：跨任务复用解析链路未接线；这里钉死开关，避免误读旧任务。
REUSE_PARSING_ENABLED = False

# 后台工作者轮询间隔（秒）
WORKER_POLL_SECONDS = 0.5

_worker_thread: threading.Thread | None = None
_worker_stop = threading.Event()


# ------------------------------------------------------------------ 异常 → HTTP

class JobError(Exception):
    status_code = 400

    def __init__(self, detail: str, status_code: int | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if status_code is not None:
            self.status_code = status_code


class JobNotFound(JobError):
    status_code = 404


class JobConflict(JobError):
    status_code = 409


class JobExpired(JobError):
    status_code = 410


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ 试点隔离配置

def _env_id_set(name: str) -> set[int | str]:
    from ...core.config import get_settings
    raw = str(getattr(get_settings(), name.lower(), "") or "").strip()
    if raw == "*":
        return {"*"}
    out: set[int | str] = set()
    for piece in raw.split(","):
        piece = piece.strip()
        if piece.isdigit():
            out.add(int(piece))
    return out


def pilot_denial(user_id: int, room_id: int | None) -> str | None:
    """试点白名单：获批账号 + 内部测试房间；**两份名单缺省即拒绝**（fail closed）。

    - 获批账号名单为空：视为试点未开放，一律拒绝。
    - 测试房间名单为空：同样视为未开放，不再退化成「不限房间」；名单非空时房间必须命中。
    - 名单值 ``*`` 仅用于测试夹具放行全部房间，生产配置不得使用通配。
    """
    allowed_users = _env_id_set("WORD_IMPORT_V2_ALLOWED_USER_IDS")
    if not allowed_users:
        return "试点未开放：尚未配置获批账号名单"
    if user_id not in allowed_users:
        return "当前账号不在试点获批名单内"
    allowed_rooms = _env_id_set("WORD_IMPORT_V2_TEST_ROOM_IDS")
    if not allowed_rooms:
        return "试点未开放：尚未配置内部测试房间名单"
    if room_id is not None and "*" not in allowed_rooms and room_id not in allowed_rooms:
        return "当前房间不在内部测试房间名单内"
    return None


# ------------------------------------------------------------------ 原文坐标用途重判（P0-2）
#
# 提交侧**不信任存量 ``usage`` 标签**：标签可能是错标（单列 FAQ 被标成普通脚本）。
# 每条提交条目按其出处坐标（``WordImportSource`` 行）重新判定用途，并且把**该任务
# 全部出处块**（整表含表头行、同章节相邻问答、完整 ``section_path``）一起传给核心库
# 做上下文判定；只看条目自己引用的一格，会漏掉同表搭档问答与表头标记。
#
# 契约（核心库并行返修交付）：
# ``rules.judge_usage_with_context(item_sources, all_blocks) -> UsageVerdict(usage, reason)``，
# 入参为条目出处块序列 + 任务全量块序列；出参用途取
# ``USAGE_SCRIPT / USAGE_FAQ / USAGE_INTERNAL / USAGE_PENDING_REVIEW``。
# 核心库函数尚未就绪时退到薄封装 ``rejudge_usage(source, blocks=all_blocks)``；
# 再不可用走本模块兼容兜底：判不清一律按 ``pending_review`` 拒绝（fail closed）。

_INTERNAL_SECTION_RE = re.compile(
    r"注意事项|内容要求|拍摄|报备|合作背景|时间安排|内容形式|特别说明|使用说明|口径|"
    r"合规|达人须知|材料|节奏表|提词卡|信息来源|附录|原稿|群聊记录|未确认不口播|"
    r"幕后|内部|培训"
)
_INTERNAL_TEXT_RE = re.compile(
    r"说给你听|【备注|〔说给|给主播自己看|不要播|不念|不用念|内部|培训|幕后|自用|"
    r"速览|速查|报备|出镜|拍摄|场控|护栏|布草|注意事项|内容要求|特别说明|说明|来客后台核对|"
    r"禁用词|口径|提词卡|节奏表|照着念|开播提醒"
)
# 问句前缀：中文称呼 + 英文 Q（全角/半角冒号都收）
_Q_PREFIX_RE = re.compile(
    r"^\s*(?:问|请问|家人问|观众问|用户问|亲们问|主播问|顾客|客人|游客|Q)\s*[：:]?"
)
_A_PREFIX_RE = re.compile(
    r"^\s*(?:答|主播答|回答|答句|回复|小编答|客服|前台|A)\s*[：:]?"
)
_QUESTION_END_RE = re.compile(r"[？?]\s*$")
# FAQ 章节标题：含英文 FAQ、常见咨询 / 常见问题等口径
_FAQ_SECTION_RE = re.compile(
    r"高频问答|常见问题|常见咨询|问答汇总|观众提问|问大家|FAQ|faq|问答|答疑|反问|咨询"
)
# 括号配对全量扫描：【内部】开场 / 开场【场控】等前置后置、多标签都收
_BRACKET_PAIR_RE = re.compile(r"[【〔［\[]([^】〕］\]]{1,16})[】〕］\]]")
_INTERNAL_TAG_WORDS = ("内部", "备注", "培训", "自用", "说明", "注", "场控", "拍摄", "幕后", "口径", "报备", "须知", "草稿")

def _load_context_fn():
    """优先取核心库上下文判定函数 ``judge_usage_with_context``；未交付返回 None。"""
    from . import rules

    return getattr(rules, "judge_usage_with_context", None)


def _load_legacy_fn():
    """核心库旧薄封装 ``rejudge_usage`` 等；都不可用返回 None。"""
    from . import draft, rules

    for mod in (rules, draft):
        for name in ("rejudge_usage", "classify_usage_by_source", "reclassify_usage"):
            fn = getattr(mod, name, None)
            if callable(fn):
                return fn
    return None


def _load_fact_binding_reason_fn():
    """取核心库 ``validator.is_fact_binding_reason(text)``；A 未导出时返回 None。

    契约：该函数对 ``validate_item`` 产出的全部 needs_manual / errors 文案返回
    True，其余阶段（口径 / 推算 / 附加费 / 步骤 / 模板等规则类）文案返回 False。
    """
    from . import validator

    return getattr(validator, "is_fact_binding_reason", None)


def _is_fact_binding_reason(reason: str) -> bool:
    """判断旧阻断原因是否属「事实绑定类」；函数未导出时默认 False（不清洗旧原因）。"""
    fn = _load_fact_binding_reason_fn()
    if fn is None:
        return False
    try:
        return bool(fn(reason or ""))
    except Exception:  # noqa: BLE001 判定异常按规则类保留，不误清
        return False


class _RejudgeBlockShim:
    """出处行 → 核心库 ``Block`` 鸭子类型（供兄弟格 / 表头补齐读取）。

    表头标记按坐标真读：``row == 0`` 即表头行，不再固定为假。
    """

    def __init__(self, source: WordImportSource) -> None:
        self.kind = source.kind
        self.block_index = source.block_index
        self.text = source.text or ""
        self.section_path = list(source.section_path or [])
        self.table_index = source.table_index
        self.row = source.row
        self.col = source.col
        self.is_table_header = source.row == 0
        # 核心库 Block 鸭子类型字段；持久化出处行不单独存标题标记，按 kind 判定
        # （reader 阶段标题段落 kind=paragraph + is_heading=True，未来若分出
        # 独立 heading kind 此处自动对齐）。
        self.is_heading = source.kind == "heading"

    def to_source_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "section_path": self.section_path,
            "block_index": self.block_index,
            "table_index": self.table_index,
            "row": self.row,
            "col": self.col,
            "kind": self.kind,
            "is_table_header": self.is_table_header,
            "is_heading": self.is_heading,
        }


def _same_scope(a: WordImportSource, b: WordImportSource) -> bool:
    """同表同行组，或同章节段落——用于在全量块里找问答搭档。"""
    if a.table_index is not None and b.table_index is not None:
        return a.table_index == b.table_index
    return list(a.section_path or []) == list(b.section_path or [])


def _looks_like_faq(sources: list[WordImportSource], all_sources: list[WordImportSource]) -> bool:
    texts = [(s.text or "") for s in sources]
    section = " / ".join(seg for s in sources for seg in (s.section_path or []))
    if _FAQ_SECTION_RE.search(section):
        return True
    has_q = any(_Q_PREFIX_RE.match(t) or _QUESTION_END_RE.search(t) for t in texts)
    has_a = any(_A_PREFIX_RE.match(t) for t in texts)
    if has_q and has_a:
        return True
    # 表格同行两格：一格问句、一格答句（问答表落库时问/答同 row）
    by_row: dict[tuple[int, int], list[str]] = {}
    for s in sources:
        if s.kind == "table_cell":
            by_row.setdefault((s.table_index or -1, s.row or -1), []).append(s.text or "")
    for row_texts in by_row.values():
        if len(row_texts) >= 2 and any(_QUESTION_END_RE.search(t) for t in row_texts):
            return True
    # 条目只挂了问/答一格时，到全量块里找同表 / 同章节的搭档
    if has_q:
        return any(
            _same_scope(s, partner) and _A_PREFIX_RE.match(partner.text or "")
            for partner in all_sources if partner not in sources
        )
    if has_a:
        return any(
            _same_scope(s, partner) and (
                _Q_PREFIX_RE.match(partner.text or "") or _QUESTION_END_RE.search(partner.text or "")
            )
            for partner in all_sources if partner not in sources
        )
    return False


def _fallback_rejudge(
    sources: list[WordImportSource], all_sources: list[WordImportSource]
) -> tuple[str, str]:
    """兼容兜底重判（fail-closed）：核心库函数异常 / 未交付时使用。

    兜底不再默认信任为脚本：内部章节 / 内部标签 / 内部文案 → internal；
    相邻问答配对 → faq；孤立问句、未知多列表、其余判不清一律 pending_review。
    """
    if not sources:
        return USAGE_PENDING_REVIEW, "缺少出处坐标，用途识别不清，不可放行"
    joined = "\n".join((s.text or "") for s in sources)
    section = " / ".join(seg for s in sources for seg in (s.section_path or []))
    # 强内部祖先章节：整棵子树保持阻断，不被后面的答疑/接话标题洗白
    if _INTERNAL_SECTION_RE.search(section):
        return USAGE_INTERNAL, "出处归属内部/幕后章节子树，不进播报池"
    # 全量括号标签扫描：前置 / 后置 / 多标签，任一中括号词命中即内部
    for match in _BRACKET_PAIR_RE.finditer(joined):
        if any(k in match.group(1) for k in _INTERNAL_TAG_WORDS):
            return USAGE_INTERNAL, "括号标签为内部备注形态，不进播报池"
    if _INTERNAL_TEXT_RE.search(joined):
        return USAGE_INTERNAL, "出处为内部/幕后备注形态，不进播报池"
    if _looks_like_faq(sources, all_sources):
        return USAGE_FAQ, "出处为问答成对内容，属 FAQ 审核稿，不进主循环播报池"
    if not joined.strip():
        return USAGE_PENDING_REVIEW, "出处原文为空，用途识别不清"
    # 孤立问句：带问号但在全量块里找不到答句搭档 → 待核，不冒充口播稿
    if any(_QUESTION_END_RE.search(s.text or "") for s in sources):
        return USAGE_PENDING_REVIEW, "出处为孤立问句，问答配对不清，待人工核定"
    # 未知多列表：多列表格且无明确口播结构信号 → 待核
    cols = {s.col for s in sources if s.kind == "table_cell"}
    if any(s.kind == "table_cell" for s in sources) and len(cols) > 1:
        return USAGE_PENDING_REVIEW, "未知多列表格结构识别不清，待人工核定"
    # 兜底 fail-closed：判不清一律不进播报池
    return USAGE_PENDING_REVIEW, "用途识别不清，待人工核定"


def rejudge_usage_for(
    sources: list[WordImportSource],
    all_sources: list[WordImportSource] | None = None,
) -> tuple[str, str]:
    """按出处坐标 + 全量上下文重判用途；优先核心库函数，兜底规则识别不清即拒绝。

    汇总口径：任一出处判为 faq / internal / 识别不清，整条条目按最严用途拒绝，
    不允许「一部分出处是脚本」盖过另一部分出处的 FAQ / 幕后判定。
    ``all_sources`` 为该任务全部出处块（整表含表头行、同章节相邻问答）；缺省退化为
    仅条目自身出处。
    """
    all_sources = list(all_sources) if all_sources is not None else list(sources)
    # 全量块按 block_index 升序的文档顺序排列（字典 / 行序不保证文档顺序）
    all_sources = sorted(all_sources, key=lambda s: (s.block_index or 0, s.source_id or ""))
    if not sources:
        # fail closed：没有任何出处坐标，用途识别不清，直接拒绝
        return USAGE_PENDING_REVIEW, "缺少出处坐标，用途识别不清，不可放行"
    joined = "\n".join((s.text or "").strip() for s in sources)
    if not joined:
        # fail closed：出处原文为空时核心库也可能误判普通话术，这里直接按识别不清拒绝
        return USAGE_PENDING_REVIEW, "出处原文为空，用途识别不清"

    item_shims = [_RejudgeBlockShim(s) for s in sources]
    all_shims = [_RejudgeBlockShim(s) for s in all_sources]

    ctx_fn = _load_context_fn()
    if ctx_fn is not None:
        try:
            verdict = ctx_fn(item_shims, all_shims)
            usage = getattr(verdict, "usage", None)
            if usage in (USAGE_SCRIPT, USAGE_FAQ, USAGE_INTERNAL, USAGE_PENDING_REVIEW):
                return usage, getattr(verdict, "reason", "") or ""
        except Exception:  # noqa: BLE001 重判异常不得放行，回落兜底
            log.exception("核心库上下文用途重判异常，回落兼容兜底")

    legacy = _load_legacy_fn()
    if legacy is not None:
        try:
            verdicts = [legacy(shim.to_source_dict(), blocks=all_shims) for shim in item_shims]
            usages = [getattr(v, "usage", None) for v in verdicts]
            for priority in (USAGE_FAQ, USAGE_INTERNAL, USAGE_PENDING_REVIEW):
                if priority in usages:
                    verdict = next(v for v in verdicts if getattr(v, "usage", None) == priority)
                    return priority, getattr(verdict, "reason", "") or ""
            if all(u == USAGE_SCRIPT for u in usages):
                return USAGE_SCRIPT, ""
        except Exception:  # noqa: BLE001 重判异常不得放行，回落兜底
            log.exception("核心库用途重判异常，回落兼容兜底")

    return _fallback_rejudge(sources, all_sources)


# ------------------------------------------------------------------ 缓存键

def cache_key(user_id: int, doc_sha256: str, template_id: str, template_version: str) -> str:
    """缓存隔离键：账号 + 文档哈希 + 规则与模板版本。

    规则引擎一期无独立版本号，模板版本同时代表规则/模板组合版本。
    """
    return f"{user_id}|{doc_sha256}|{template_id}@{template_version}"


def find_reusable_job(
    session: Session,
    user_id: int,
    doc_sha256: str,
    template_id: str,
    template_version: str,
    exclude_job_id: int | None = None,
) -> WordImportJob | None:
    """找同账号/同哈希/同模板规则版本、未过期的既往任务，用于复用解析。

    一期复用链路不启用（``REUSE_PARSING_ENABLED = False``）。即便未来接线复用，
    过期 / 既往任务的人工确认也不随之复用：复用方事实状态一律回到 extracted。
    """
    if not REUSE_PARSING_ENABLED:
        return None
    q = select(WordImportJob).where(
        WordImportJob.user_id == user_id,
        WordImportJob.doc_sha256 == doc_sha256,
        WordImportJob.template_id == template_id,
    )
    for prior in session.exec(q).all():
        if exclude_job_id is not None and prior.id == exclude_job_id:
            continue
        if prior.status == STATUS_EXPIRED:
            continue
        if prior.template_version != template_version:
            continue
        # 复用解析时不得复用人工确认：显式断言既往任务的确认不被带过来。
        if prior.receipt:
            continue
        return prior
    return None


# ------------------------------------------------------------------ 载荷 / 持久化

def _decode_payload(job: WordImportJob) -> bytes:
    raw = (job.payload or {}).get("data_b64", "")
    return base64.b64decode(raw) if raw else b""


def _encode_payload(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _persist_sources(session: Session, job: WordImportJob, read: Any) -> None:
    session.exec(delete(WordImportSource).where(WordImportSource.job_id == job.id))
    for block in read.blocks:
        sid = f"b{block.block_index}"
        d = block.to_source_dict(sid, read.doc_sha256)
        session.add(WordImportSource(
            job_id=job.id,
            source_id=sid,
            doc_sha256=d["doc_sha256"],
            kind=d["kind"],
            section_path=list(d["section_path"]),
            block_index=d["block_index"],
            table_index=d["table_index"],
            row=d["row"],
            col=d["col"],
            char_start=d["char_start"],
            char_end=d["char_end"],
            text=d["text"],
        ))


def _persist_facts(session: Session, job: WordImportJob, facts: list[Any]) -> None:
    session.exec(delete(WordImportFact).where(WordImportFact.job_id == job.id))
    for fact in facts:
        session.add(WordImportFact(
            job_id=job.id,
            fact_id=fact.fact_id or "",
            product=fact.product,
            attribute=fact.attribute,
            raw_value=fact.raw_value,
            normalized_value=fact.normalized_value,
            unit=fact.unit,
            time_cond=fact.time_cond,
            conditions=list(fact.conditions),
            source_ids=list(fact.source_ids),
            status=fact.status,
            origin=fact.origin,
            note=fact.note,
        ))


def _persist_items(session: Session, job: WordImportJob, items: list[Any]) -> None:
    session.exec(delete(WordImportItem).where(WordImportItem.job_id == job.id))
    for item in items:
        usage = getattr(item, "usage", USAGE_SCRIPT) or USAGE_SCRIPT
        session.add(WordImportItem(
            job_id=job.id,
            item_id=item.item_id,
            revision=job.revision,
            usage=usage,
            source_text=item.source_text,
            facts_text=item.facts_text,
            draft_text=item.draft_text,
            step=item.step,
            role=item.role,
            trigger=item.trigger,
            keywords=list(item.keywords),
            source_ids=list(item.source_ids),
            fact_ids=list(item.fact_ids),
            status=item.status,
            blocking_reason=list(item.blocking_reason),
        ))


def _fact_rows_to_objects(facts: list[WordImportFact]) -> list[Fact]:
    """把持久化事实行还原成核心库 ``Fact`` 对象，供重校验使用。"""
    out: list[Fact] = []
    for f in facts:
        out.append(Fact(
            fact_id=f.fact_id,
            product=f.product,
            attribute=f.attribute,
            raw_value=f.raw_value,
            normalized_value=f.normalized_value,
            unit=f.unit,
            time_cond=f.time_cond,
            conditions=list(f.conditions or []),
            source_ids=list(f.source_ids or []),
            status=f.status,
            origin=f.origin,
            note=f.note,
        ))
    return out


# ------------------------------------------------------------------ 后台执行

def _generation_writeback(
    session: Session, job: WordImportJob, worker_id: str, **values: Any,
) -> int:
    """同一代次条件更新：仅当任务仍活跃且认领方仍是本工作者时才写回检查点。

    行计数 0 表示任务已被取消 / 过期 / 租约被其他工作者接管，迟到结果必须丢弃，
    不得覆盖新认领者或终态。
    """
    res = session.exec(
        sa_update(WordImportJob)
        .where(
            WordImportJob.id == job.id,
            WordImportJob.status == STATUS_ACTIVE,
            WordImportJob.claimed_by == worker_id,
        )
        .values(**values)
    )
    return getattr(res, "rowcount", 0)


def execute_job(session: Session, job: WordImportJob, worker_id: str = "default") -> None:
    """分阶段执行零模型管线；每阶段落检查点。安全失败 → 终态 failed。

    后台独占认领后调用；执行中途任务被取消 / 过期 / 认领方变更，则丢弃迟到结果。
    所有写回都走同一代次条件更新（活跃 + 认领方匹配），不先读后写。
    """
    if job.status != STATUS_ACTIVE:
        return
    if job.claimed_by is not None and job.claimed_by != worker_id:
        return
    data = _decode_payload(job)

    # 阶段：解析
    if _generation_writeback(session, job, worker_id, stage=STAGE_PARSING) != 1:
        return
    session.commit()
    try:
        read = read_docx(data)
    except DocxSecurityError as exc:
        if _generation_writeback(
            session, job, worker_id, status=STATUS_FAILED,
            payload={**(job.payload or {}), "error": exc.reason},
        ) != 1:
            session.rollback()
            return
        session.commit()
        return

    # 迟到结果保护：解析期间任务可能已被取消 / 过期 / 租约易主
    session.refresh(job)
    if job.status != STATUS_ACTIVE or job.claimed_by != worker_id:
        return

    job.doc_sha256 = read.doc_sha256
    job.payload["warnings"] = list(read.warnings)

    # 阶段：分类 / 制稿
    if _generation_writeback(session, job, worker_id, stage=STAGE_DRAFTING) != 1:
        return
    session.commit()
    facts = extract_facts(read.blocks)
    rules = apply_rules(read.blocks, facts)
    try:
        template = get_template(job.template_id)
    except KeyError:
        if _generation_writeback(
            session, job, worker_id, status=STATUS_FAILED,
            payload={**(job.payload or {}), "error": f"未知模板：{job.template_id}"},
        ) != 1:
            session.rollback()
            return
        session.commit()
        return
    items = build_items(read, facts, rules, template)
    # 初始管线：人工已确认集合此时为空（复用解析也不得带过来人工确认）
    confirmed = [f for f in facts if f.status == FACT_CONFIRMED]
    validate_items(items, facts, read.blocks, confirmed_facts=confirmed)
    job.template_version = template.version

    _persist_sources(session, job, read)
    _persist_facts(session, job, facts)
    _persist_items(session, job, items)

    session.refresh(job)
    if job.status != STATUS_ACTIVE or job.claimed_by != worker_id:
        # 取消 / 过期 / 租约易主后到达的制稿结果不落库
        return
    final_stage = STAGE_COMMITTABLE if any(i.status == ITEM_COMMITTABLE for i in items) else STAGE_REVIEW
    if _generation_writeback(session, job, worker_id, stage=final_stage) != 1:
        return
    session.commit()


CLAIM_STALE_AFTER = timedelta(seconds=120)


def _claim_free(job: WordImportJob, worker_id: str) -> bool:
    if job.claimed_by is None:
        return True
    if job.claimed_by == worker_id:
        return True
    if job.claimed_at is None:
        return True
    # 认领超时（认领者进程崩溃）→ 允许其他工作者接管
    return _now() - job.claimed_at > CLAIM_STALE_AFTER


def claim_next_job(session: Session, worker_id: str) -> WordImportJob | None:
    """独占认领一个在排队 / 解析 / 制稿阶段的活跃任务；事务内条件更新防双认领。"""
    pending = session.exec(
        select(WordImportJob).where(
            WordImportJob.status == STATUS_ACTIVE,
            WordImportJob.stage.in_([STAGE_QUEUED, STAGE_PARSING, STAGE_DRAFTING]),
        )
    ).all()
    stale_cutoff = _now() - CLAIM_STALE_AFTER
    for job in pending:
        if not _claim_free(job, worker_id):
            continue
        res = session.exec(
            sa_update(WordImportJob)
            .where(
                WordImportJob.id == job.id,
                WordImportJob.status == STATUS_ACTIVE,
                # 同一代次条件：未认领 / 本工作者持有 / 旧租约已超时，三选一才可接管
                (
                    (WordImportJob.claimed_by.is_(None))
                    | (WordImportJob.claimed_by == worker_id)
                    | (WordImportJob.claimed_at < stale_cutoff)
                ),
            )
            .values(claimed_by=worker_id, claimed_at=_now())
        )
        if getattr(res, "rowcount", 0) == 1:
            session.commit()
            session.refresh(job)
            return job
    return None


def drain_pending(session: Session, worker_id: str = "test") -> int:
    """同步排空所有待处理任务（测试 / 恢复入口用）；返回处理条数。"""
    ran = 0
    while True:
        job = claim_next_job(session, worker_id)
        if job is None:
            break
        execute_job(session, job, worker_id)
        ran += 1
    return ran


def _worker_loop() -> None:
    while not _worker_stop.wait(WORKER_POLL_SECONDS):
        try:
            with Session(engine) as session:
                job = claim_next_job(session, "background-worker")
                if job is not None:
                    execute_job(session, job, "background-worker")
                purge_expired_jobs(session)
        except Exception:  # noqa: BLE001 后台循环不得崩退
            log.exception("Word V2 后台任务循环异常")


def start_background_worker() -> None:
    """启动后台认领工作者（幂等）。"""
    global _worker_thread
    if _worker_thread is not None and _worker_thread.is_alive():
        return
    _worker_stop.clear()
    _worker_thread = threading.Thread(
        target=_worker_loop, daemon=True, name="word-v2-job-worker"
    )
    _worker_thread.start()


def stop_background_worker() -> None:
    global _worker_thread
    _worker_stop.set()
    if _worker_thread is not None:
        _worker_thread.join(timeout=2)
        _worker_thread = None


# ------------------------------------------------------------------ 任务创建

def create_job(
    session: Session,
    user_id: int,
    room_id: int | None,
    template_id: str,
    idempotency_key: str,
    data: bytes,
) -> tuple[WordImportJob, bool]:
    """创建任务并持久化入队；不在这里同步跑管线。返回 (job, created)。"""
    # 幂等：同账号同键直接返回既有任务
    existing = session.exec(
        select(WordImportJob).where(
            WordImportJob.user_id == user_id,
            WordImportJob.idempotency_key == idempotency_key,
        )
    ).first()
    if existing is not None:
        return existing, False

    # 试点隔离：获批账号 + 内部测试房间
    denial = pilot_denial(user_id, room_id)
    if denial is not None:
        raise JobConflict(denial, status_code=403)

    # 只阻断「仍在流水线中」的任务；已落到待核/可提交阶段的任务不算在跑，
    # 离开页面后可继续核对，不阻塞新的导入。
    active = session.exec(
        select(WordImportJob).where(
            WordImportJob.user_id == user_id,
            WordImportJob.status == STATUS_ACTIVE,
            WordImportJob.stage.in_([STAGE_QUEUED, STAGE_PARSING, STAGE_DRAFTING]),
        )
    ).first()
    if active is not None:
        raise JobConflict("该账号已有一项在跑的导入任务，请先完成或取消它")

    if room_id is None:
        raise JobError("必须绑定任务房间；禁止写入全局池")
    begin_room_write(session)
    room = session.get(LiveRoom, room_id, populate_existing=True)
    if room is None or room.user_id != user_id:
        raise JobNotFound("直播间不存在或不属于当前账号")

    try:
        template = get_template(template_id)
    except KeyError:
        raise JobError(f"未知模板：{template_id}") from None

    now = _now()
    job = WordImportJob(
        user_id=user_id,
        room_id=room_id,
        template_id=template_id,
        template_version=template.version,
        idempotency_key=idempotency_key,
        stage=STAGE_QUEUED,
        status=STATUS_ACTIVE,
        revision=1,
        cost=BudgetLedger().to_dict(),
        payload={"data_b64": _encode_payload(data), "warnings": []},
        created_at=now,
        expires_at=now + TEMP_TTL,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    return job, True


# ------------------------------------------------------------------ 读取与恢复

_SQLITE_LOCK_ATTEMPTS = 25
_SQLITE_LOCK_BASE_DELAY = 0.004
_SQLITE_LOCK_MAX_DELAY = 0.05


def _is_sqlite_lock_error(exc: BaseException) -> bool:
    """只认 SQLite 锁冲突（database table is locked / database is locked）。

    共享缓存库的 ``SQLITE_LOCKED`` 不走 busy timeout（同进程表级锁即时失败），
    由调用方有限次重试；其它数据库错误原样上抛，不掩盖锁序缺陷。
    """
    cur: BaseException | None = exc
    depth = 0
    while cur is not None and depth < 6:
        text = str(cur).lower()
        if "database table is locked" in text or "database is locked" in text:
            return True
        nxt = getattr(cur, "orig", None)
        if nxt is None:
            nxt = cur.__cause__ or cur.__context__
        cur = nxt if isinstance(nxt, BaseException) else None
        depth += 1
    return False


def _with_sqlite_lock_retry(fn):
    """有限次重试 SQLite 锁冲突（仅锁类 OperationalError，其它异常立刻抛出）。

    每次重试前由 ``fn`` 自行 ``session.rollback()`` 清掉失败事务，绝不带着
    半截状态重放；重试次数与退避封顶（总计 < 1 秒），不无条件重试写操作。
    """
    delay = _SQLITE_LOCK_BASE_DELAY
    for attempt in range(_SQLITE_LOCK_ATTEMPTS):
        try:
            return fn()
        except OperationalError as exc:
            if not _is_sqlite_lock_error(exc) or attempt == _SQLITE_LOCK_ATTEMPTS - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 1.5, _SQLITE_LOCK_MAX_DELAY)


def get_job(session: Session, job_id: int, user_id: int) -> WordImportJob:
    def _attempt() -> WordImportJob:
        session.rollback()
        job = session.get(WordImportJob, job_id)
        if job is None or job.user_id != user_id:
            raise JobNotFound("任务不存在或不属于当前账号")
        ensure_fresh(session, job)
        return job

    return _with_sqlite_lock_retry(_attempt)


def find_job_by_key(session: Session, user_id: int, key: str) -> WordImportJob | None:
    """按键找单：先按建单幂等键查；未命中再按提交回执键查（回包丢失后的恢复路径）。"""
    if not key:
        return None
    job = session.exec(
        select(WordImportJob).where(
            WordImportJob.user_id == user_id,
            WordImportJob.idempotency_key == key,
        )
    ).first()
    if job is not None:
        return job
    for candidate in session.exec(
        select(WordImportJob).where(WordImportJob.user_id == user_id)
    ).all():
        if (candidate.receipt or {}).get("idempotency_key") == key:
            return candidate
    return None


def ensure_fresh(session: Session, job: WordImportJob) -> None:
    """过期置终态并擦除临时数据；状态更新与擦除在同一事务；**不重跑检查点**。"""
    if job.status == STATUS_ACTIVE and job.expires_at < _now():
        job.status = STATUS_EXPIRED
        scrub_job(session, job)
        session.commit()


def scrub_job(session: Session, job: WordImportJob) -> dict[str, int]:
    """幂等擦除：删除整批临时条目 / 事实 / 出处（含 ``keywords`` 等提取字段）与原文件
    字节；只保留回执、状态与最小元数据。

    不因 ``scrubbed=True`` 提前跳过：旧版本已标记擦除但仍残留条目 / 事实 / 来源行的
    任务，这里按残留状态补清（DELETE 幂等，重复调用安全，回执不删）。返回各类实际
    删除行数（rowcount 取不到时记 0）。
    """
    payload = dict(job.payload or {})
    payload.pop("data_b64", None)
    job.payload = payload

    deleted: dict[str, int] = {}
    for label, model in (
        ("sources", WordImportSource),
        ("facts", WordImportFact),
        ("items", WordImportItem),
    ):
        res = session.exec(delete(model).where(model.job_id == job.id))
        deleted[label] = getattr(res, "rowcount", 0) or 0
    job.scrubbed = True
    return deleted


def purge_expired_jobs(session: Session) -> int:
    """按 ``expires_at`` 直查清扫（不依赖任务是否被读过）。

    活跃任务过期：同一事务内置 ``expired`` 并擦除；其他终态任务补齐擦除。回执保留。
    ``touched`` 只统计本轮有实际行被擦除的任务；已无残留的幂等重扫不计入。
    """
    now = _now()
    stale = session.exec(
        select(WordImportJob).where(WordImportJob.expires_at < now)
    ).all()
    touched = 0
    for job in stale:
        if job.status == STATUS_ACTIVE:
            job.status = STATUS_EXPIRED
        counts = scrub_job(session, job)
        if any(counts.values()):
            touched += 1
    if stale:
        session.commit()
    return touched


def _assert_mutable(job: WordImportJob) -> None:
    if job.status == STATUS_CANCELED:
        raise JobConflict("任务已取消，后续提交与调用无效，不可重新启用")
    if job.status == STATUS_EXPIRED:
        raise JobExpired("任务已过期，不可继续提交")
    if job.status == STATUS_FAILED:
        raise JobConflict("任务失败，不可继续提交")
    if job.status == STATUS_BUDGET_EXHAUSTED:
        raise JobConflict("预算已耗尽，不可继续提交")
    if job.status == STATUS_COMMITTED:
        raise JobConflict("任务已提交入库，不可再改判 / 重生成 / 二次提交")


def _assert_revision_atomic(session: Session, job: WordImportJob, revision: int) -> None:
    """事务内条件更新做修订号校验：``WHERE id=? AND revision=? AND status=active AND expires_at>now``。

    行计数 1 才放行；条件纳入「未取消、未过期、未失败、未预算耗尽、未提交」：
    ``status=active`` 排除已落终态的任务，``expires_at>now`` 排除已过 TTL 但还没被
    清扫标记的活跃行。不是先读 ``job.revision`` 再比较的先读后写，避免并发下两个
    请求都读到旧修订号。
    """
    res = session.exec(
        sa_update(WordImportJob)
        .where(
            WordImportJob.id == job.id,
            WordImportJob.revision == revision,
            WordImportJob.status == STATUS_ACTIVE,
            WordImportJob.expires_at > _now(),
        )
        .values(revision=revision)
    )
    if getattr(res, "rowcount", 0) != 1:
        raise JobConflict("修订号不符，请刷新后重试")


# ------------------------------------------------------------------ 事实 / 条目操作

def patch_fact(
    session: Session,
    job: WordImportJob,
    fact_id: str,
    revision: int,
    status: str,
    normalized_value: str | None,
    note: str | None,
) -> list[str]:
    """人工改判事实；相关条目转待核，不沿用旧确认；人工补证标注 origin=manual。

    改判后以库里最新事实集合为准重校验：冲突 / 被驳回事实挂接的条目不得放行。
    """
    _assert_mutable(job)
    _assert_revision_atomic(session, job, revision)
    if status not in _VALID_FACT_STATUSES:
        raise JobError(f"非法事实状态：{status}")

    fact = session.exec(
        select(WordImportFact).where(
            WordImportFact.job_id == job.id, WordImportFact.fact_id == fact_id
        )
    ).first()
    if fact is None:
        raise JobNotFound("事实不存在")

    fact.status = status
    if normalized_value is not None:
        fact.normalized_value = normalized_value
    if note is not None:
        fact.note = note
    fact.origin = ORIGIN_MANUAL

    # 用最新事实集合重校验挂接条目
    latest_facts = _fact_rows_to_objects(
        session.exec(select(WordImportFact).where(WordImportFact.job_id == job.id)).all()
    )
    conflict_ids = {f.fact_id for f in latest_facts if f.status in (FACT_CONFLICT, FACT_REJECTED)}

    affected: list[str] = []
    items = session.exec(select(WordImportItem).where(WordImportItem.job_id == job.id)).all()
    for item in items:
        if fact_id in (item.fact_ids or []) or conflict_ids.intersection(item.fact_ids or []):
            item.status = ITEM_PENDING
            item.blocking_reason = ["事实已被人工修改或仍处于冲突/驳回，需重新核对"]
            affected.append(item.item_id)

    job.revision += 1
    session.commit()
    return affected


def regenerate_item(
    session: Session,
    job: WordImportJob,
    item_id: str,
    revision: int,
) -> WordImportItem:
    """单条重生成：出新修订号，条目回到待核；旧稿可比但需重新核对。

    重生成后以最新已确认事实重新校验，不沿用改判前的旧结论。
    """
    _assert_mutable(job)
    _assert_revision_atomic(session, job, revision)

    item = session.exec(
        select(WordImportItem).where(
            WordImportItem.job_id == job.id, WordImportItem.item_id == item_id
        )
    ).first()
    if item is None:
        raise JobNotFound("条目不存在")

    data = _decode_payload(job)
    result = run_pipeline(data, job.template_id)
    fresh = next((i for i in result.items if i.item_id == item_id), None)
    if fresh is None:
        raise JobError("重生成后未找到对应条目")

    # 以库里最新事实集合重校验，而不是沿用管线初次跑出来的旧审核状态
    latest_facts = _fact_rows_to_objects(
        session.exec(select(WordImportFact).where(WordImportFact.job_id == job.id)).all()
    )
    conflict_ids = {f.fact_id for f in latest_facts if f.status in (FACT_CONFLICT, FACT_REJECTED)}
    attached_conflict = conflict_ids.intersection(list(fresh.fact_ids or []))

    item.source_text = fresh.source_text
    item.facts_text = fresh.facts_text
    item.draft_text = fresh.draft_text
    item.keywords = list(fresh.keywords)
    item.source_ids = list(fresh.source_ids)
    item.fact_ids = list(fresh.fact_ids)
    item.step = fresh.step
    item.role = fresh.role
    item.trigger = fresh.trigger
    item.usage = getattr(fresh, "usage", USAGE_SCRIPT) or USAGE_SCRIPT
    item.status = ITEM_PENDING
    reasons = ["已单条重生成，需重新核对"]
    if attached_conflict:
        reasons.append("挂接事实处于冲突/驳回状态，待人工裁定")
    item.blocking_reason = reasons
    job.revision += 1
    item.revision = job.revision
    session.commit()
    session.refresh(item)
    return item


class _SourceBlockShim:
    """把持久化出处行适配成 ``validator`` 期望的 Block 鸭子类型。"""

    def __init__(self, source: WordImportSource) -> None:
        self.kind = source.kind
        self.block_index = source.block_index
        self.text = source.text or ""
        self.section_path = list(source.section_path or [])
        self.style = ""
        self.heading_level: int | None = None
        self.is_heading = False
        self.is_table_header = False
        self.table_index = source.table_index
        self.row = source.row
        self.col = source.col
        self.char_start = source.char_start
        self.char_end = source.char_end


def _revalidate_item_against_sources(
    item: WordImportItem,
    facts: list[WordImportFact],
    sources: list[WordImportSource],
    confirmed: list[WordImportFact],
) -> Any:
    """对照原文逐项重验：最新已确认事实 + 完整出处坐标，复用核心库校验器。"""
    from .validator import validate_item

    draft = DraftItem(
        item_id=item.item_id,
        role=item.role,
        trigger=item.trigger,
        usage=item.usage,
        keywords=list(item.keywords or []),
        source_text=item.source_text or "",
        facts_text=item.facts_text or "",
        draft_text=item.draft_text or "",
        source_ids=list(item.source_ids or []),
        fact_ids=list(item.fact_ids or []),
        status=item.status,
        blocking_reason=list(item.blocking_reason or []),
    )
    blocks = [_SourceBlockShim(s) for s in sources]
    return validate_item(
        draft, _fact_rows_to_objects(facts), blocks, confirmed_facts=_fact_rows_to_objects(confirmed)
    )


def confirm_item(
    session: Session,
    job: WordImportJob,
    item_id: str,
    revision: int,
) -> WordImportItem:
    """人审放行确认（带修订号）：对照原文逐项重验通过后才允许放行。

    - 用库里最新已确认事实 + 完整出处坐标重跑校验；校验错误 → blocked，仅存疑 → pending。
    - FAQ / 幕后（internal）条目永久禁入播报库，本动作不得解除其禁入。
    - 旧「事实绑定类」原因由新 report 重新给出，确认时清掉；口径 / 推算 / 附加费 /
      步骤 / 模板等规则类旧原因保留。只有 report 无 errors、无 needs_manual 且保留
      原因为空才置 committable。
    - 用途以重判结果为唯一权威同步到 ``item.usage``，消除
      ``usage=pending_review`` 与 ``status=committable`` 的矛盾状态。
    - 数据库锁冲突（SQLite 共享缓存表锁等）有限次重试整次动作：每轮先 rollback
      清掉失败事务并重读最新任务，确认/提交的修订号条件更新保证重放幂等。
    """
    job_id = job.id

    def _attempt() -> WordImportItem:
        session.rollback()
        fresh = session.get(WordImportJob, job_id)
        if fresh is None:
            raise JobNotFound("任务不存在或不属于当前账号")
        return _confirm_item_once(session, fresh, item_id, revision)

    return _with_sqlite_lock_retry(_attempt)


def _confirm_item_once(
    session: Session,
    job: WordImportJob,
    item_id: str,
    revision: int,
) -> WordImportItem:
    _assert_mutable(job)
    # 进入房间锁前先结束锁外只读事务，避免共享缓存表读锁与锁内写入冲突（SQLITE_LOCKED）。
    # 锁的 key 必须先取成普通 int：rollback 会让 job 属性过期，等到 ``with`` 里再读
    # ``job.room_id`` 会触发一次延迟 SELECT（重新开启读事务并持有表读锁）——等锁期间
    # 仍持有读锁，另一线程锁内写入就会抛 ``database table is locked``（共享缓存实测）。
    lock_room_id = job.room_id
    session.rollback()
    with room_serial(lock_room_id):
        session.refresh(job)
        _assert_mutable(job)
        _assert_revision_atomic(session, job, revision)

        item = session.exec(
            select(WordImportItem).where(
                WordImportItem.job_id == job.id, WordImportItem.item_id == item_id
            )
        ).first()
        if item is None:
            raise JobNotFound("条目不存在")

        facts = session.exec(
            select(WordImportFact).where(WordImportFact.job_id == job.id)
        ).all()
        sources = session.exec(
            select(WordImportSource).where(WordImportSource.job_id == job.id)
        ).all()
        sources_by_id = {s.source_id: s for s in sources}
        attached_sources = [
            sources_by_id[sid] for sid in (item.source_ids or []) if sid in sources_by_id
        ]
        # 永久禁入：存量标签或按「条目出处 + 全量上下文」重判为 FAQ / 幕后 / 用途不明，
        # 人审动作都不得解除；只有重判为 script、仅因事实问题待核的条目才允许经人审放行。
        rejudged_usage, rejudge_reason = rejudge_usage_for(attached_sources, sources)
        if item.usage in (USAGE_FAQ, USAGE_INTERNAL) or rejudged_usage in (
            USAGE_FAQ,
            USAGE_INTERNAL,
            USAGE_PENDING_REVIEW,
        ):
            raise JobConflict(
                f"{rejudged_usage} 条目永久禁入播报库，不能通过人审放行"
                + (f"（{rejudge_reason}）" if rejudge_reason else "")
            )
        confirmed = [f for f in facts if f.status == FACT_CONFIRMED]

        report = _revalidate_item_against_sources(item, facts, attached_sources, confirmed)

        # 旧原因分流：事实绑定类由新 report 重新给出，清掉；规则类旧原因保留
        kept_old = [
            r for r in (item.blocking_reason or []) if not _is_fact_binding_reason(r)
        ]
        if report.errors:
            item.status = ITEM_BLOCKED
            item.blocking_reason = list(dict.fromkeys(kept_old + list(report.errors)))
        elif report.needs_manual:
            item.status = ITEM_PENDING
            item.blocking_reason = list(
                dict.fromkeys(kept_old + list(report.needs_manual))
            )
        elif kept_old:
            # 规则类旧原因仍在：不跳级放行，保持待核
            item.status = ITEM_PENDING
            item.blocking_reason = list(dict.fromkeys(kept_old))
        else:
            item.status = ITEM_COMMITTABLE
            item.blocking_reason = []
        # 用途以重判结果为唯一权威同步；走到这里重判必为 script，杜绝矛盾状态
        item.usage = rejudged_usage

        job.revision += 1
        item.revision = job.revision
        session.commit()
        session.refresh(item)
    return item


def cancel_job(session: Session, job: WordImportJob) -> None:
    """取消：终态后迟到结果无效，不可重新启用。

    取消与提交共用房间串行边界；状态转换走条件更新（仅活跃 → 取消），
    与并发提交竞态时不覆盖已提交任务的终态。数据库锁冲突有限次重试整次动作。
    """
    job_id = job.id

    def _attempt() -> None:
        session.rollback()
        fresh = session.get(WordImportJob, job_id)
        if fresh is None:
            raise JobNotFound("任务不存在或不属于当前账号")
        _cancel_job_once(session, fresh)

    _with_sqlite_lock_retry(_attempt)


def _cancel_job_once(session: Session, job: WordImportJob) -> None:
    # 进入房间锁前先结束锁外只读事务，避免共享缓存表读锁与锁内写入冲突（SQLITE_LOCKED）
    # 锁 key 先取成普通 int：rollback 后访问 job.room_id 会触发延迟 SELECT（重新开读事务）
    room_pk = job.room_id
    session.rollback()
    with room_serial(room_pk):
        # 锁内重读：并发提交可能已把任务推进终态，锁外快照不可信（否则会把
        # 「提交先胜」误判成仍可取消，条件更新 0 行后静默返回 200）。
        session.refresh(job)
        # 终态（已提交 / 已取消 / 已过期 / 失败 / 预算耗尽）迟到的取消无效，不可重新启用
        _assert_mutable(job)
        res = session.exec(
            sa_update(WordImportJob)
            .where(WordImportJob.id == job.id, WordImportJob.status == STATUS_ACTIVE)
            .values(status=STATUS_CANCELED)
        )
        if getattr(res, "rowcount", 0) == 1:
            session.commit()
        else:
            session.rollback()
            raise JobConflict("任务已不在活跃状态，无法取消", status_code=409)


# ------------------------------------------------------------------ 提交

def _existing_texts(session: Session, user_id: int, room_id: int) -> set[str]:
    rows = session.exec(
        select(Script).where(Script.user_id == user_id, Script.room_id == room_id)
    ).all()
    return {s.text.strip() for s in rows if s.text and s.text.strip()}


def _request_fingerprint(
    room_id: int | None, revision: int, item_ids: list[str], by_id: dict[str, WordImportItem]
) -> str:
    """提交请求指纹：房间 + 修订号 + 勾选项 + 各自成稿文本；同键异请求据此拒绝。"""
    h = hashlib.sha256()
    h.update(str(room_id).encode())
    h.update(b"|")
    h.update(str(revision).encode())
    h.update(b"|")
    for iid in sorted(item_ids):
        h.update(iid.encode())
        h.update(b"|")
        it = by_id.get(iid)
        h.update(((it.draft_text or "") if it else "").strip().encode("utf-8"))
    return h.hexdigest()


def _commit_rejections(
    by_id: dict[str, WordImportItem],
    requested: list[str],
    facts_by_id: dict[str, WordImportFact],
    sources_by_id: dict[str, WordImportSource],
) -> list[tuple[str, list[str]]]:
    """事务内逐条重验：**按原文坐标 + 全量上下文重判用途**（不信任存量标签）+ 审核状态 + 出处 + 事实。

    返回 ``(条目, 拒绝原因)`` 列表；任一拒绝 → 整批不写。
    重判把该任务全部出处块传入（整表含表头行、同章节相邻问答、完整 section_path）。
    """
    rejected: list[tuple[str, list[str]]] = []
    # 全量块按 block_index 升序的文档顺序排列（字典 / 行序不保证文档顺序）
    all_sources = sorted(
        sources_by_id.values(), key=lambda s: (s.block_index or 0, s.source_id or "")
    )
    for iid in requested:
        item = by_id[iid]
        reasons: list[str] = []

        # 1) 用途：按出处坐标 + 全量上下文重判，不读存量 ``item.usage`` 标签
        #    （错标 FAQ 为脚本也要拦下；出处为空 / 坐标无法解析一律整批拒绝）
        src_rows = [
            sources_by_id[sid] for sid in (item.source_ids or []) if sid in sources_by_id
        ]
        rejudged_usage, rejudge_reason = rejudge_usage_for(src_rows, all_sources)
        if rejudged_usage != USAGE_SCRIPT:
            reasons.append(
                f"按原文坐标重判用途为 {rejudged_usage}：{rejudge_reason or '不可进入播报库'}"
            )
        elif getattr(item, "usage", USAGE_SCRIPT) != USAGE_SCRIPT:
            reasons.append(f"存量用途标签为 {item.usage}，与重判结果不一致，需重新核对")

        # 2) 审核状态
        if item.status != ITEM_COMMITTABLE:
            reasons.append("条目未通过审核，不可提交")

        # 3) 出处坐标：列表非空且每条都能在本任务出处表解析到
        source_ids = list(item.source_ids or [])
        if not source_ids:
            reasons.append("缺少出处坐标，不可放行")
        elif any(sid not in sources_by_id for sid in source_ids):
            reasons.append("部分出处坐标无法解析，不可放行")

        # 4) 挂接事实：缺失的事实 ID 一律拒绝；冲突 / 驳回同样拒绝
        missing_facts = [fid for fid in (item.fact_ids or []) if fid not in facts_by_id]
        if missing_facts:
            reasons.append(f"挂接事实不存在或已被清理：{', '.join(missing_facts)}")
        unresolved = [
            fid for fid in (item.fact_ids or [])
            if (fact := facts_by_id.get(fid)) is not None
            and fact.status in (FACT_CONFLICT, FACT_REJECTED)
        ]
        if unresolved:
            reasons.append(f"挂接事实处于冲突/驳回：{', '.join(unresolved)}")

        if reasons:
            rejected.append((iid, reasons))
    return rejected


def commit_job(
    session: Session,
    job: WordImportJob,
    user_id: int,
    room_id: int | None,
    item_ids: list[str],
    revision: int,
    idempotency_key: str,
) -> dict[str, Any]:
    """把勾选项写入话术库；创建记录与回执同事务。不触发旧提交的预合成/热重载。

    数据库锁冲突有限次重试整次提交：每轮先 rollback 清掉失败事务并重读任务；
    已成功提交的请求重放会命中回执幂等分支，修订号条件更新保证不会重复写。
    """
    job_id = job.id

    def _attempt() -> dict[str, Any]:
        session.rollback()
        fresh = session.get(WordImportJob, job_id)
        if fresh is None:
            raise JobNotFound("任务不存在或不属于当前账号")
        return _commit_job_once(
            session, fresh, user_id, room_id, item_ids, revision, idempotency_key
        )

    return _with_sqlite_lock_retry(_attempt)


def _commit_job_once(
    session: Session,
    job: WordImportJob,
    user_id: int,
    room_id: int | None,
    item_ids: list[str],
    revision: int,
    idempotency_key: str,
) -> dict[str, Any]:
    requested = list(dict.fromkeys(item_ids))

    # 幂等重放：同一提交键 + 同一请求指纹 → 返回已存回执；同键异请求 → 拒绝
    pre_items = session.exec(
        select(WordImportItem).where(WordImportItem.job_id == job.id)
    ).all()
    pre_by_id = {i.item_id: i for i in pre_items}
    receipt = dict(job.receipt or {})
    if receipt.get("idempotency_key"):
        fingerprint = _request_fingerprint(room_id, revision, requested, pre_by_id)
        if receipt["idempotency_key"] == idempotency_key:
            if receipt.get("request_fingerprint") == fingerprint:
                return receipt
            raise JobConflict("提交键已被不同请求使用，拒绝重复提交")
        raise JobConflict("提交键冲突，请更换幂等键")

    # 房间重验：归属、非全局池（只读，先做）
    if room_id is None:
        raise JobError("禁止写入 room_id=NULL 的全局池")
    if job.room_id is not None and room_id != job.room_id:
        raise JobConflict("提交房间与任务绑定房间不一致")
    room = session.get(LiveRoom, room_id)
    if room is None or room.user_id != user_id:
        raise JobNotFound("直播间不存在或不属于当前账号")

    # 房间级串行边界：与开播启动调度共享同一道占用判定 + 进程内互斥锁。
    # **临界区内先拿锁、再做条件更新等写操作**：修订号条件更新若放在锁外，会在
    # 持有 SQLite 写锁的同时等房间锁，与锁内写库的开播侧互相等待，busy 超时后放大
    # 成 500（并发回归实测复现）。只读校验（幂等重放、房间归属）留在锁外即可。
    # 进锁前先结束锁外只读事务：共享缓存库里未结束的读事务会持有表读锁，与另一
    # 线程锁内写入冲突抛 SQLITE_LOCKED（不受 busy timeout 管）；锁内再 refresh 重读。
    # 锁 key 必须先取成普通 int——rollback 后访问 ``job.room_id`` / ``room.id`` 会
    # 触发延迟 SELECT 重新开启读事务，等锁期间持表读锁正是 SQLITE_LOCKED 的根因。
    room_pk = room.id
    session.rollback()
    with room_serial(room_pk):
        _assert_mutable(job)
        # 事务内条件更新校验修订号（原子边界；条件含活跃状态与未过期）
        _assert_revision_atomic(session, job, revision)

        # 试点隔离在提交侧再验一次
        denial = pilot_denial(user_id, room_id)
        if denial is not None:
            raise JobConflict(denial, status_code=403)

        try:
            assert_room_free(session, user_id, room.id)
        except RoomOccupied as exc:
            raise JobConflict(exc.detail, status_code=409) from None

        # 临界区内事务重读：任务状态、条目、出处、最新事实（不依赖进入临界区前的快照）
        session.refresh(job)
        if job.status != STATUS_ACTIVE:
            _assert_mutable(job)
        items = session.exec(
            select(WordImportItem).where(WordImportItem.job_id == job.id)
        ).all()
        by_id = {i.item_id: i for i in items}
        facts = session.exec(
            select(WordImportFact).where(WordImportFact.job_id == job.id)
        ).all()
        facts_by_id = {f.fact_id: f for f in facts}
        sources = session.exec(
            select(WordImportSource).where(WordImportSource.job_id == job.id)
        ).all()
        sources_by_id = {s.source_id: s for s in sources}

        missing = [iid for iid in requested if iid not in by_id]
        if missing:
            raise JobError(f"条目不存在：{', '.join(missing)}")

        # 用途 + 审核状态 + 出处 + 事实门禁：任一拒绝 → 整批不写
        rejected = _commit_rejections(by_id, requested, facts_by_id, sources_by_id)
        if rejected:
            detail = "；".join(f"{iid}: {', '.join(reasons)}" for iid, reasons in rejected)
            raise JobConflict(f"整批拒绝，未写入：{detail}")

        existing = _existing_texts(session, user_id, room.id)
        created_ids: list[int] = []
        skipped: list[str] = []

        for iid in requested:
            item = by_id[iid]
            text = (item.draft_text or "").strip()
            if not text or text in existing:
                skipped.append(iid)
                continue
            script = Script(
                user_id=user_id,
                room_id=room.id,
                role=item.role if item.role in {r.value for r in Role} else Role.ANCHOR.value,
                trigger=item.trigger,
                keywords=list(item.keywords or []),
                text=text,
                variables=[],
                priority=0,
                enabled=True,
            )
            session.add(script)
            session.flush()
            existing.add(text)
            created_ids.append(script.id)
            item.status = ITEM_COMMITTED

        fingerprint = _request_fingerprint(room_id, revision, requested, by_id)
        receipt = {
            "created_ids": created_ids,
            "skipped": skipped,
            "blocked": [],
            "idempotency_key": idempotency_key,
            "request_fingerprint": fingerprint,
        }
        job.receipt = receipt
        # 提交成功：任务落 committed 终态，详情据此回真实回执；不可再改判 / 二次提交
        job.status = STATUS_COMMITTED
        session.commit()
    return receipt


# ------------------------------------------------------------------ 审核稿（ReviewDraft）挂载

def build_review_draft(session: Session, job: WordImportJob) -> dict[str, Any]:
    """把 ``faq.py`` 生成的 ReviewDraft 挂到任务详情；审核稿不落库、不进播报池。

    入参鸭子类型：持久化条目 / 事实行直接喂给 ``faq.build_review_draft``；
    审核稿只收录 ``usage=faq`` 的条目，脚本与内部条目不进审核栏。
    """
    try:
        from .faq import build_review_draft as _faq_draft
    except ImportError:
        return {"items": [], "counts": {}}

    items = session.exec(select(WordImportItem).where(WordImportItem.job_id == job.id)).all()
    facts = session.exec(select(WordImportFact).where(WordImportFact.job_id == job.id)).all()

    draft = _faq_draft(items=items, facts=facts, blocks=None)
    rows = draft.to_review_rows()
    return {
        "items": rows,
        "counts": {
            "total": len(rows),
            "approved": len(draft.approved()),
            "pending_review": len(draft.pending_review()),
            "blocked": len(draft.blocked()),
            "rejected": len(draft.rejected()),
        },
    }
