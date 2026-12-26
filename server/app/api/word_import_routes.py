"""Word 话术导入 V2 HTTP 路由（C4，返修 B）。

前缀：``/api/v1/scripts/import/word``。鉴权沿用 Bearer + ``get_current_user``；
房间用内部 ``live_rooms.id``。八条接口严格对齐冻结契约第 3 节。

提交硬规则在 ``services/word_v2/jobs.py`` 内重验：账号、房间归属、开关、试点名单、
任务活跃状态、用途与审核状态、出处与事实状态；只写任务绑定、当前账号拥有、且无
running/paused 任务的房间；``room_id=NULL`` 全局池禁写；创建记录与回执同事务；
不接客户端替换已审正文；不触发旧提交的 ``_prefetch_in_background`` /
``_reload_running_tasks``。

返修边界：
- ``POST /jobs`` 只持久化入队并回任务号，管线由后台工作者认领执行，不在回 202 前同步跑。
- 开关关闭后：只允许安全查询回执 / 取消；提交、改判、重生成等写接口一律 403，不触发解析。
- ``paid_enabled`` 恒为 false：预算目前只是台账，没有生效付费链路。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlmodel import Session, select

from ..core.config import Settings, get_settings
from ..core.security import get_current_user
from ..db.session import get_session
from ..models import (
    User,
    WordImportFact,
    WordImportItem,
    WordImportJob,
    WordImportSource,
)
from ..models.word_import import USAGE_SCRIPT
from ..services.word_v2 import list_templates
from ..services.word_v2.jobs import (
    JobError,
    build_review_draft,
    cancel_job,
    commit_job,
    confirm_item,
    create_job,
    find_job_by_key,
    get_job,
    patch_fact,
    regenerate_item,
    start_background_worker,
    stop_background_worker,
)

log = logging.getLogger("ailive.word_v2.api")

router = APIRouter(prefix="/api/v1/scripts/import/word", tags=["word-import-v2"])

MAX_UPLOAD_BYTES = 8 * 1024 * 1024


# ------------------------------------------------------------------ 请求体

class FactPatchBody(BaseModel):
    revision: int
    status: str
    normalized_value: str | None = None
    note: str | None = None


class RegenerateBody(BaseModel):
    revision: int


class CommitBody(BaseModel):
    revision: int
    room_id: int | None = None
    item_ids: list[str]
    idempotency_key: str


# ------------------------------------------------------------------ 序列化辅助

def _fact_out(f: WordImportFact) -> dict:
    return {
        "fact_id": f.fact_id,
        "product": f.product,
        "attribute": f.attribute,
        "raw_value": f.raw_value,
        "normalized_value": f.normalized_value,
        "unit": f.unit,
        "time_cond": f.time_cond,
        "conditions": list(f.conditions or []),
        "source_ids": list(f.source_ids or []),
        "status": f.status,
        "origin": f.origin,
        "note": f.note,
    }


def _item_out(i: WordImportItem) -> dict:
    return {
        "item_id": i.item_id,
        "step": i.step,
        "role": i.role,
        "trigger": i.trigger,
        "usage": getattr(i, "usage", USAGE_SCRIPT) or USAGE_SCRIPT,
        "keywords": list(i.keywords or []),
        "source_text": i.source_text,
        "facts_text": i.facts_text,
        "draft_text": i.draft_text,
        "source_ids": list(i.source_ids or []),
        "fact_ids": list(i.fact_ids or []),
        "status": i.status,
        "blocking_reason": list(i.blocking_reason or []),
    }


def _cost_out(job: WordImportJob) -> dict:
    cost = job.cost or {}
    return {
        "requests": int(cost.get("requests", 0)),
        "input_tokens": int(cost.get("input_tokens", 0)),
        "output_tokens": int(cost.get("output_tokens", 0)),
        "amount_cny": float(cost.get("amount_cny", 0.0)),
        "budget_exhausted": bool(cost.get("budget_exhausted", False)),
    }


# 终态任务：只回最小元数据与回执，不再暴露条目 / 事实 / 原文出处
TERMINAL_JOB_STATUSES = {
    "canceled", "expired", "failed", "budget_exhausted", "committed",
}


def _minimal_job_out(job: WordImportJob) -> dict:
    """终态 / 已擦除 / 开关关闭后的最小视图：只留元数据 + 真实回执。"""
    return {
        "job_id": job.id,
        "status": job.status,
        "stage": job.stage,
        "revision": job.revision,
        "room_id": job.room_id,
        "template_id": job.template_id,
        "scrubbed": bool(job.scrubbed),
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
        "receipt": job.receipt,
        "items": [],
        "facts": [],
        "committable_ids": [],
        "reasons": {},
        "review_draft": {
            "items": [],
            "counts": {"total": 0, "approved": 0, "pending_review": 0, "blocked": 0, "rejected": 0},
        },
    }


def _load(session: Session, job_id: int, user_id: int) -> WordImportJob:
    try:
        return get_job(session, job_id, user_id)
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None


def _require_enabled(settings: Settings) -> None:
    if not settings.word_import_v2_enabled:
        raise HTTPException(403, "Word 导入向导未开启")


# ------------------------------------------------------------------ 后台工作者生命周期

# ------------------------------------------------------------------ 接口

@router.get("/config")
def word_config(settings: Settings = Depends(get_settings)) -> dict:
    """向导开关与模板清单。开关关闭时前端不应展示入口；服务端写接口另行 403。"""
    templates = []
    for tpl in list_templates():
        templates.append({
            "template_id": tpl.template_id,
            "version": tpl.version,
            "product_type": tpl.product_type,
            "steps": [
                {
                    "order": s.order,
                    "name": s.name,
                    "allowed_fact_types": list(s.allowed_fact_types),
                    "required_conditions": list(s.required_conditions),
                    "transition": s.transition,
                    "style": s.style,
                    "examples": list(s.examples),
                    "max_chars": s.max_chars,
                }
                for s in tpl.steps
            ],
        })
    return {
        "enabled": settings.word_import_v2_enabled,
        # 付费链路未接齐前恒为 false：预算目前只是台账，没有生效的计费/模型链路。
        "paid_enabled": False,
        "paid_reason": "预算目前只是台账，尚未接通生效的付费/模型链路，付费入口保持关闭",
        "faq_export_enabled": settings.word_import_v2_faq_export_enabled,
        "templates": templates,
    }


@router.post("/jobs", status_code=202)
async def create_word_job(
    file: UploadFile = File(...),
    room_id: int = Form(...),
    template_id: str = Form(...),
    idempotency_key: str = Form(...),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """上传 DOCX 建任务（不落话术库）；先持久化入队回任务号，管线由后台认领执行。"""
    _require_enabled(settings)
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if not raw:
        raise HTTPException(400, "文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"文件过大（上限 {MAX_UPLOAD_BYTES // 1024 // 1024} MB）")

    try:
        job, _created = create_job(
            session, user.id, room_id, template_id, idempotency_key, raw
        )
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return {"job_id": job.id, "status": job.status, "stage": job.stage}


def _job_detail(
    session: Session,
    job: WordImportJob,
    settings: Settings,
    offset: int = 0,
    limit: int = 50,
) -> dict:
    """装配任务详情；终态 / 已擦除 / 开关关闭后只给最小元数据与回执。"""
    if (
        not settings.word_import_v2_enabled
        or job.scrubbed
        or job.status in TERMINAL_JOB_STATUSES
    ):
        return _minimal_job_out(job)

    items = session.exec(
        select(WordImportItem).where(WordImportItem.job_id == job.id).order_by(WordImportItem.item_id)
    ).all()
    facts = session.exec(
        select(WordImportFact).where(WordImportFact.job_id == job.id).order_by(WordImportFact.fact_id)
    ).all()

    paged = items[offset:offset + limit]
    review_draft = build_review_draft(session, job)
    return {
        "job_id": job.id,
        "status": job.status,
        "stage": job.stage,
        "revision": job.revision,
        "room_id": job.room_id,
        "template_id": job.template_id,
        "template_version": job.template_version,
        "doc_sha256": job.doc_sha256,
        "scrubbed": bool(job.scrubbed),
        "items": [_item_out(i) for i in paged],
        "facts": [_fact_out(f) for f in facts],
        "committable_ids": [
            i.item_id for i in items
            if i.status == "committable" and getattr(i, "usage", USAGE_SCRIPT) == USAGE_SCRIPT
        ],
        "reasons": {i.item_id: list(i.blocking_reason or []) for i in items if i.blocking_reason},
        "cost": _cost_out(job),
        "expires_at": job.expires_at.isoformat(),
        "review_draft": review_draft,
        # 真实回执（服务端持久化的 created_ids / skipped / 幂等键 / 指纹）；
        # 客户端不从第一页条目自行拼 ID。
        "receipt": job.receipt,
    }


@router.get("/jobs/by-key")
def find_word_job_by_key(
    key: str = Query(..., description="建单幂等键或提交回执键"),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """按键找单：回包丢失 / 杀进程后凭建单键或提交键恢复任务与回执，不换键重传。"""
    job = find_job_by_key(session, user.id, key)
    if job is None:
        raise HTTPException(404, "任务不存在或不属于当前账号")
    return _job_detail(session, job, settings)


@router.get("/jobs/{job_id}")
def get_word_job(
    job_id: int,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """任务详情：只读已持久化阶段，不触发解析 / 重跑检查点。"""
    job = _load(session, job_id, user.id)
    return _job_detail(session, job, settings, offset=offset, limit=limit)


@router.get("/jobs/{job_id}/sources/{source_id}")
def get_word_source(
    job_id: int,
    source_id: str,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """只返回该任务获准显示的原文坐标块；终态 / 已清理 / 开关关闭后明确拒绝取原文。"""
    job = _load(session, job_id, user.id)
    if (
        not settings.word_import_v2_enabled
        or job.scrubbed
        or job.status in TERMINAL_JOB_STATUSES
    ):
        raise HTTPException(410, "原文已过期清理，不可再取")
    source = session.exec(
        select(WordImportSource).where(
            WordImportSource.job_id == job.id, WordImportSource.source_id == source_id
        )
    ).first()
    if source is None:
        raise HTTPException(404, "原文出处不存在")
    return {
        "source_id": source.source_id,
        "kind": source.kind,
        "section_path": list(source.section_path or []),
        "block_index": source.block_index,
        "table_index": source.table_index,
        "row": source.row,
        "col": source.col,
        "char_start": source.char_start,
        "char_end": source.char_end,
        "text": source.text,
    }


@router.patch("/jobs/{job_id}/facts/{fact_id}")
def patch_word_fact(
    job_id: int,
    fact_id: str,
    body: FactPatchBody,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """人工改判事实；相关条目转待核；人工补证与 Word 原文分开标注 origin。"""
    _require_enabled(settings)
    job = _load(session, job_id, user.id)
    try:
        affected = patch_fact(
            session, job, fact_id, body.revision, body.status,
            body.normalized_value, body.note,
        )
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return {"revision": job.revision, "affected_item_ids": affected}


@router.post("/jobs/{job_id}/items/{item_id}/regenerate")
def regenerate_word_item(
    job_id: int,
    item_id: str,
    body: RegenerateBody,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """单条重生成：新修订号，条目回待核，旧稿可比但需重新核对。"""
    _require_enabled(settings)
    job = _load(session, job_id, user.id)
    try:
        item = regenerate_item(session, job, item_id, body.revision)
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return {"item": _item_out(item), "revision": job.revision}


@router.post("/jobs/{job_id}/items/{item_id}/confirm")
def confirm_word_item(
    job_id: int,
    item_id: str,
    body: RegenerateBody,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """人审放行确认（带修订号）：用最新已确认事实 + 完整出处对照原文逐项重验，
    通过才允许放行；FAQ / 幕后条目永久禁入，本动作不能解除。"""
    _require_enabled(settings)
    job = _load(session, job_id, user.id)
    try:
        item = confirm_item(session, job, item_id, body.revision)
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return {"item": _item_out(item), "revision": job.revision}


@router.post("/jobs/{job_id}/commit")
def commit_word_job(
    job_id: int,
    body: CommitBody,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict:
    """勾选提交入库；创建记录与回执同事务；不接客户端替换已审正文。"""
    _require_enabled(settings)
    job = _load(session, job_id, user.id)
    try:
        receipt = commit_job(
            session, job, user.id, body.room_id, body.item_ids,
            body.revision, body.idempotency_key,
        )
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return {"receipt": receipt, "revision": job.revision}


@router.post("/jobs/{job_id}/cancel")
def cancel_word_job(
    job_id: int,
    user: User = Depends(get_current_user),
    session: Session = Depends(get_session),
) -> dict:
    """取消任务；禁止后续提交与调用，迟到结果不可重新启用。关闭开关后仍可安全取消。"""
    job = _load(session, job_id, user.id)
    try:
        cancel_job(session, job)
    except JobError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    return {"status": job.status}
