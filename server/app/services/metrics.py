"""播报质量聚合：把 BroadcastLog 算成可直接看板展示的指标。

口径说明（写进返回值里，避免被当成「观众听到」）：
- dispatched      服务端已下发指令条数
- local_completed 客户端回报「本地播完」的条数
- 两者之差就是丢在链路上的量，可能卡在合成、传输、播放任一段
- 全部指标只覆盖到「本地播放完成」，不覆盖推流采集与观众接收
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from ..models import BroadcastLog, utcnow

# 单次聚合最多看这么多条，内部使用足够，也避免日志很大时把内存打满
MAX_ROWS = 20000

# 下发超过这么久还没回报「本地播完」，基本可以认定那一端已经掉线（不是还在播）
STALE_PENDING_SECONDS = 45

# 没有延迟样本、且完成率很差时，优先怀疑是「客户端时间/origin 类问题」而不是网络慢
_OUTAGE_SUSPECT_RATE = 0.2


def _as_aware(dt: datetime | None) -> datetime | None:
    """SQLite 读回来的 datetime 可能是 naive，统一按 UTC 处理。"""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _percentile(sorted_values: list[int], pct: float) -> int | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    idx = int(round((len(sorted_values) - 1) * pct))
    return sorted_values[max(0, min(idx, len(sorted_values) - 1))]


def _detect_outage(pending: list, latencies: list[int], total: int) -> tuple[str, str]:
    """区分「慢」和「坏」：延迟样本全缺 + 完成率极低 + 大量超时未完成 = 回报链路断了。

    这一条来自真实数据：库里 1040 条日志、延迟样本一直是 0，但完成率看上去正常，
    只看分位数会把「压根没上报」误读成「延迟很低」。
    """
    if total < 5:
        return "insufficient", ""
    if latencies:
        return "healthy", ""
    completed = total - len(pending)
    rate = completed / total if total else 0.0
    if rate <= _OUTAGE_SUSPECT_RATE:
        return "suspect_outage", (
            "下发多条但几乎没有本地完成回报，且没有任何延迟样本：先查客户端是否还在页面里"
            "（后台标签被节流、页面已关、令牌过期都会这样），再查网络。"
        )
    return "latency_missing", ""


def broadcast_metrics(session: Session, task_id: int, minutes: int = 60) -> dict:
    """按时间窗聚合某个任务的播报质量。minutes<=0 表示不限时间。"""
    rows = session.exec(
        select(BroadcastLog).where(BroadcastLog.task_id == task_id).order_by(BroadcastLog.id.desc()).limit(MAX_ROWS)
    ).all()

    since: datetime | None = None
    if minutes and minutes > 0:
        since = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        rows = [r for r in rows if (_as_aware(r.created_at) or since) >= since]

    total = len(rows)
    completed = [r for r in rows if r.played]
    pending = [r for r in rows if not r.played]
    latencies = sorted(r.latency_ms for r in completed if r.latency_ms and r.latency_ms > 0)

    by_trigger: dict[str, dict[str, int]] = defaultdict(lambda: {"dispatched": 0, "completed": 0})
    by_role: dict[str, dict[str, int]] = defaultdict(lambda: {"dispatched": 0, "completed": 0})
    # 按小时分桶，用来发现「某个时间段集中失败」
    by_hour: dict[str, dict[str, int]] = defaultdict(lambda: {"dispatched": 0, "completed": 0})

    for r in rows:
        ok = 1 if r.played else 0
        for bucket, key in (
            (by_trigger, r.trigger or "unknown"),
            (by_role, r.role or "unknown"),
        ):
            bucket[key]["dispatched"] += 1
            bucket[key]["completed"] += ok
        created = _as_aware(r.created_at)
        if created is not None:
            hour_key = created.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:00Z")
            by_hour[hour_key]["dispatched"] += 1
            by_hour[hour_key]["completed"] += ok

    def _rate(dispatched: int, done: int) -> float | None:
        return round(done / dispatched, 4) if dispatched else None

    # 延迟样本为 0 有两种原因，看板必须区分，否则会把「没人上报」读成「零延迟」。
    stale_cutoff = utcnow() - timedelta(seconds=STALE_PENDING_SECONDS)
    stale_pending = sum(
        1 for r in pending
        if (_as_aware(r.created_at) or stale_cutoff) < stale_cutoff
    )
    outage_state, outage_hint = _detect_outage(pending, latencies, total)

    if latencies:
        latency_state = "reported"
        latency_hint = ""
    elif completed:
        latency_state = "missing"
        latency_hint = ("已有本地完成记录但没有延迟样本：这些客户端回报时未带 latency_ms"
                        "（旧版控制台/伴听页）。重新加载页面后的新播报才会带上延迟。")
    else:
        latency_state = "no_data"
        latency_hint = "窗口内没有本地完成记录，延迟无从统计。"

    return {
        "task_id": task_id,
        "scope": "local_playback_completion",
        "description": "仅统计到客户端本地播完，不证明推流采集或观众收到。",
        "window_minutes": minutes,
        "truncated": total >= MAX_ROWS,
        "dispatched": total,
        "local_completed": len(completed),
        "incomplete": len(pending),
        "local_completion_rate": _rate(total, len(completed)),
        "latency_state": latency_state,
        "latency_hint": latency_hint,
        "stale_pending": stale_pending,
        "stale_pending_seconds": STALE_PENDING_SECONDS,
        "outage_state": outage_state,
        "outage_hint": outage_hint,
        "latency_ms": {
            "samples": len(latencies),
            "min": latencies[0] if latencies else None,
            "p50": _percentile(latencies, 0.50),
            "p90": _percentile(latencies, 0.90),
            "p99": _percentile(latencies, 0.99),
            "max": latencies[-1] if latencies else None,
            "mean": round(sum(latencies) / len(latencies), 2) if latencies else None,
        },
        "by_trigger": {
            k: {**v, "rate": _rate(v["dispatched"], v["completed"])}
            for k, v in sorted(by_trigger.items())
        },
        "by_role": {
            k: {**v, "rate": _rate(v["dispatched"], v["completed"])}
            for k, v in sorted(by_role.items())
        },
        "by_hour": {k: {**v, "rate": _rate(v["dispatched"], v["completed"])} for k, v in sorted(by_hour.items())},
    }
