"""前端异常上报：把「浏览器里发生了什么」变成服务端可查的记录。

为什么需要它：控制台与伴听页合成失败、播放报错、WS 断开、本地完成回报失败，
原先一律只进浏览器控制台（`console.warn` / `toast`），服务端完全看不到。于是
「为什么这一路没播出来」只能靠现场盯屏幕，事后无法复盘。

合并策略：同一来源、同一类型、同一任务、同一指令、同一消息的错误，在
`MERGE_WINDOW_SECONDS` 内只累加 `count`，不无限膨胀表。计数比重复行有用得多，
既保留了「发生了多少次」，又不至于把磁盘写满。
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from ..models import ClientError, utcnow

log = logging.getLogger("ailive.client_errors")

MERGE_WINDOW_SECONDS = 600
MAX_LIST_LIMIT = 200
VALID_KINDS = {"playback", "synth", "ws", "report", "other"}


def _fingerprint(kind: str, source: str, task_id: int | None, cmd_id: str, message: str, detail: str) -> str:
    raw = "|".join([kind, source, str(task_id or ""), cmd_id, message, detail])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _normalize_kind(kind: str) -> str:
    k = (kind or "").strip().lower()
    return k if k in VALID_KINDS else "other"


def record_client_error(
    session: Session,
    user_id: int,
    *,
    kind: str = "other",
    message: str = "",
    detail: str = "",
    source: str = "console",
    cmd_id: str = "",
    task_id: int | None = None,
    ua: str = "",
) -> dict:
    """记录一次前端异常；同指纹在窗口期内合并计数。"""
    kind = _normalize_kind(kind)
    message = (message or "").strip()[:500]
    detail = (detail or "").strip()[:2000]
    source = (source or "console").strip()[:32] or "console"
    cmd_id = (cmd_id or "").strip()[:64]
    ua = (ua or "").strip()[:300]

    fp = _fingerprint(kind, source, task_id, cmd_id, message, detail)
    cutoff = utcnow() - timedelta(seconds=MERGE_WINDOW_SECONDS)

    # 用指纹列做匹配会更好，但加列要走迁移；这里用「窗口内最近一条同内容」判断，
    # 表里也不会有太多同内容行，成本可接受。
    stmt = (
        select(ClientError)
        .where(ClientError.user_id == user_id)
        .where(ClientError.kind == kind)
        .where(ClientError.source == source)
        .where(ClientError.task_id == task_id)
        .where(ClientError.cmd_id == cmd_id)
        .where(ClientError.message == message)
        .where(ClientError.detail == detail)
        .where(ClientError.updated_at >= cutoff)
        .order_by(ClientError.id.desc())
        .limit(1)
    )
    row = session.exec(stmt).first()
    now = utcnow()
    if row is not None:
        row.count += 1
        row.updated_at = now
        session.add(row)
        session.commit()
        session.refresh(row)
        return {
            "id": row.id,
            "merged": True,
            "count": row.count,
            "fingerprint": fp,
        }

    row = ClientError(
        user_id=user_id,
        task_id=task_id,
        kind=kind,
        message=message,
        detail=detail,
        source=source,
        cmd_id=cmd_id,
        ua=ua,
        count=1,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    log.info("客户端异常 user=%s task=%s kind=%s source=%s: %s", user_id, task_id, kind, source, message[:120])
    return {"id": row.id, "merged": False, "count": 1, "fingerprint": fp}


def list_client_errors(
    session: Session,
    user_id: int,
    *,
    task_id: int | None = None,
    kind: str = "",
    limit: int = 50,
) -> list[dict]:
    limit = max(1, min(int(limit or 50), MAX_LIST_LIMIT))
    stmt = select(ClientError).where(ClientError.user_id == user_id)
    if task_id is not None:
        stmt = stmt.where(ClientError.task_id == task_id)
    if kind:
        stmt = stmt.where(ClientError.kind == _normalize_kind(kind))
    rows = session.exec(stmt.order_by(ClientError.id.desc()).limit(limit)).all()
    return [
        {
            "id": r.id,
            "task_id": r.task_id,
            "kind": r.kind,
            "message": r.message,
            "detail": r.detail,
            "source": r.source,
            "cmd_id": r.cmd_id,
            "count": r.count,
            "created_at": _iso(r.created_at),
            "updated_at": _iso(r.updated_at),
        }
        for r in rows
    ]


def error_summary(session: Session, user_id: int, task_id: int | None = None, hours: int = 24) -> dict:
    """给看板用：窗口内按类型与按来源的小计。"""
    cutoff = utcnow() - timedelta(hours=max(1, int(hours or 24)))
    stmt = select(ClientError).where(ClientError.user_id == user_id).where(ClientError.updated_at >= cutoff)
    if task_id is not None:
        stmt = stmt.where(ClientError.task_id == task_id)
    rows = session.exec(stmt).all()
    by_kind: dict[str, int] = {}
    by_source: dict[str, int] = {}
    total = 0
    for r in rows:
        n = max(1, int(r.count or 1))
        total += n
        by_kind[r.kind] = by_kind.get(r.kind, 0) + n
        by_source[r.source or "console"] = by_source.get(r.source or "console", 0) + n
    return {"window_hours": int(hours or 24), "total": total, "by_kind": by_kind, "by_source": by_source, "rows": len(rows)}


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()
