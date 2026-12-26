"""HTTP/WS 共用本地播放完成回报；历史 audio_url 列仍保存 cmd_id，不迁移旧库。"""
from __future__ import annotations

from sqlalchemy import update
from sqlmodel import Session, select

from ..models import BroadcastLog, utcnow


def record_played(session: Session, task_id: int, cmd_id: str, latency_ms: int = 0) -> dict:
    if not isinstance(cmd_id, str) or not cmd_id.strip():
        return {"ok": False, "reason": "invalid_receipt"}
    if isinstance(latency_ms, bool) or not isinstance(latency_ms, int) or latency_ms < 0:
        return {"ok": False, "reason": "invalid_receipt"}
    row = session.exec(select(BroadcastLog).where(BroadcastLog.task_id == task_id,
                                                  BroadcastLog.audio_url == cmd_id)).first()
    if row is None:
        return {"ok": False, "reason": "not_found"}
    # 原子条件更新：并发 HTTP/WS 也只有第一个事务可写首次时间和延迟。
    result = session.execute(update(BroadcastLog).where(BroadcastLog.id == row.id,
                                                       BroadcastLog.played == False)  # noqa: E712
                             .values(played=True, played_at=utcnow(), latency_ms=latency_ms)
                             .execution_options(synchronize_session=False))
    session.commit()
    return {"ok": True, "first_completion": result.rowcount == 1}


def playback_summary(session: Session, task_id: int, runtime, subscribers: int) -> dict:
    rows = session.exec(select(BroadcastLog).where(BroadcastLog.task_id == task_id)).all()
    completed = [r for r in rows if r.played]
    pending = [r for r in rows if not r.played]
    current_id = runtime.current_cmd_id if runtime else None
    active = sum(r.audio_url == current_id for r in pending) if current_id else 0
    latencies = [r.latency_ms for r in completed]
    return {
        "task_id": task_id,
        "scope": "local_playback_completion",
        "description": "下发指令与客户端本地完成回报；不证明观众收到音频。当前占麦为服务端关联，不是客户端播放状态探测。历史日志按既有下发口径统计。",
        "dispatched": len(rows),
        "local_completed": len(completed),
        "incomplete": len(pending),
        "incomplete_current": active,
        "incomplete_other": len(pending) - active,
        "current_cmd_id": current_id,
        "subscribers": subscribers,
        "local_completion_rate": len(completed) / len(rows) if rows else None,
        "latency_ms": {"samples": len(latencies), "min": min(latencies) if latencies else None,
                       "max": max(latencies) if latencies else None,
                       "mean": round(sum(latencies) / len(latencies), 2) if latencies else None},
    }
