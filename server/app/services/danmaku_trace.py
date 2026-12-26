"""弹幕全链路匿名追踪：记录抓取→解析→过滤/入队→准备→下发→客户端本地播放位置推进→播完。

设计约束：
- 只用匿名 `trace_id`（基于 task_id + msg_id 的 sha256 短前缀），默认不存完整昵称或弹幕原文；
- 明确区分 `dispatched`（服务端已下发）、`client_first_frame`（客户端本地播放位置推进）与
  `client_played`（客户端播完），绝不用「已下发」冒充「观众已听到」；
- 有界内存环形缓冲，零额外数据库迁移，零阻塞热路径。
"""

from __future__ import annotations

import hashlib
import math
import time
from collections import deque
from dataclasses import dataclass, field


def make_trace_id(task_id: int, msg_id: str) -> str:
    raw = f"{task_id}|{msg_id}".encode("utf-8", "replace")
    return "tr-" + hashlib.sha256(raw).hexdigest()[:12]


@dataclass
class TraceRecord:
    trace_id: str
    task_id: int
    msg_type: str = "chat"
    content_len: int = 0
    captured_at: float | None = None
    parsed_at: float | None = None
    filtered_at: float | None = None
    filter_reason: str = ""
    enqueued_at: float | None = None
    queue_kind: str = ""
    prepare_started_at: float | None = None
    prepare_done_at: float | None = None
    grounded: dict | None = None  # safe codes and evidence fingerprints; never source/viewer text
    answer_source: str = ""  # faq_cache|faq|product_card|main_short|llm|web|unknown|timeout|cancelled
    answer_kind: str = ""    # faq | complex | fallback
    dispatched_at: float | None = None
    cmd_id: str = ""
    audio_cached: bool = False
    client_first_frame_at: float | None = None
    client_first_frame_ms: int | None = None
    local_starts: dict[str, tuple[float, int | None]] = field(default_factory=dict)
    client_played_at: float | None = None
    client_played_ms: int | None = None
    play_failed_at: float | None = None
    play_error: str = ""
    meta: dict[str, str | int | float | bool] = field(default_factory=dict)

    def to_dict(self) -> dict:
        def _ms(start: float | None, end: float | None) -> int | None:
            if start is None or end is None:
                return None
            return max(0, int(round((end - start) * 1000)))

        return {
            "trace_id": self.trace_id,
            "msg_type": self.msg_type,
            "content_len": self.content_len,
            "filter_reason": self.filter_reason,
            "queue_kind": self.queue_kind,
            "answer_source": self.answer_source,
            **({"grounded": self.grounded} if self.grounded else {}),
            "answer_kind": self.answer_kind,
            "audio_cached": self.audio_cached,
            "cmd_id": self.cmd_id,
            "captured_to_enqueue_ms": _ms(self.captured_at, self.enqueued_at),
            "enqueue_to_prepare_ms": _ms(self.enqueued_at, self.prepare_started_at),
            "prepare_duration_ms": _ms(self.prepare_started_at, self.prepare_done_at),
            "captured_to_dispatch_ms": _ms(self.captured_at, self.dispatched_at),
            "dispatch_to_first_frame_ms": _ms(self.dispatched_at, self.client_first_frame_at),
            "captured_to_first_frame_ms": _ms(self.captured_at, self.client_first_frame_at),
            "captured_to_played_ms": _ms(self.captured_at, self.client_played_at),
            "client_first_frame_ms": self.client_first_frame_ms,
            "local_starts": {source: {"captured_to_local_start_ms": _ms(self.captured_at, start),
                                     "playback_queue_to_local_start_ms": latency}
                             for source, (start, latency) in self.local_starts.items()},
            "client_played_ms": self.client_played_ms,
            "play_error": self.play_error,
        }


def _percentile(values: list[int], pct: float) -> int | None:
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil(pct * len(s)) - 1))
    return s[idx]


def _stats_of(values: list[int]) -> dict:
    return {
        "samples": len(values),
        "p50": _percentile(values, 0.50),
        "p90": _percentile(values, 0.90),
        "max": max(values) if values else None,
    }


class DanmakuTracer:
    """按任务保存最近 N 条匿名事件追踪记录，并提供分阶段/分类型延迟汇总。"""

    def __init__(self, maxlen: int = 500) -> None:
        self._maxlen = maxlen
        self._order: dict[int, deque[str]] = {}
        self._records: dict[tuple[int, str], TraceRecord] = {}
        self._by_cmd: dict[tuple[int, str], str] = {}
        self._filter_counts: dict[int, dict[str, int]] = {}

    def _get_or_create(
        self, task_id: int, trace_id: str, *, msg_type: str = "chat", content_len: int = 0
    ) -> TraceRecord:
        key = (task_id, trace_id)
        rec = self._records.get(key)
        if rec is not None:
            return rec
        order = self._order.setdefault(task_id, deque(maxlen=self._maxlen))
        if len(order) >= self._maxlen:
            evicted = order.popleft()
            old = self._records.pop((task_id, evicted), None)
            if old and old.cmd_id:
                self._by_cmd.pop((task_id, old.cmd_id), None)
        rec = TraceRecord(trace_id=trace_id, task_id=task_id, msg_type=msg_type, content_len=content_len)
        order.append(trace_id)
        self._records[key] = rec
        return rec

    def capture(
        self,
        task_id: int,
        msg_id: str,
        *,
        msg_type: str = "chat",
        content_len: int = 0,
        captured_at: float | None = None,
        parsed_at: float | None = None,
    ) -> str:
        tid = make_trace_id(task_id, msg_id)
        now = time.time()
        rec = self._get_or_create(task_id, tid, msg_type=msg_type, content_len=content_len)
        if rec.captured_at is None:
            rec.captured_at = float(captured_at) if captured_at else now
        if rec.parsed_at is None:
            rec.parsed_at = float(parsed_at) if parsed_at else now
        return tid

    def filtered(self, task_id: int, trace_id: str, reason: str, *, ts: float | None = None) -> None:
        if not trace_id:
            return
        rec = self._get_or_create(task_id, trace_id)
        rec.filtered_at = ts if ts is not None else time.time()
        rec.filter_reason = reason
        fc = self._filter_counts.setdefault(task_id, {})
        fc[reason] = fc.get(reason, 0) + 1

    def enqueued(self, task_id: int, trace_id: str, queue_kind: str, *, ts: float | None = None) -> None:
        if not trace_id:
            return
        rec = self._get_or_create(task_id, trace_id)
        rec.enqueued_at = ts if ts is not None else time.time()
        rec.queue_kind = queue_kind

    def prepare_started(self, task_id: int, trace_id: str, *, ts: float | None = None) -> None:
        if not trace_id:
            return
        rec = self._get_or_create(task_id, trace_id)
        rec.prepare_started_at = ts if ts is not None else time.time()

    def prepare_done(
        self,
        task_id: int,
        trace_id: str,
        *,
        source: str,
        kind: str = "",
        ts: float | None = None,
    ) -> None:
        if not trace_id:
            return
        rec = self._get_or_create(task_id, trace_id)
        rec.prepare_done_at = ts if ts is not None else time.time()
        rec.answer_source = source
        rec.answer_kind = kind or (
            "faq" if source in {"faq_cache", "faq", "product_card", "main_short"} else
            "complex" if source in {"llm", "web"} else
            "fallback"
        )

    def dispatched(
        self,
        task_id: int,
        trace_id: str,
        cmd_id: str,
        *,
        audio_cached: bool = False,
        source: str = "",
        ts: float | None = None,
    ) -> None:
        if not trace_id:
            return
        rec = self._get_or_create(task_id, trace_id)
        rec.dispatched_at = ts if ts is not None else time.time()
        rec.cmd_id = cmd_id
        rec.audio_cached = audio_cached
        if source and not rec.answer_source:
            rec.answer_source = source
            rec.answer_kind = (
                "faq" if source in {"faq_cache", "faq", "product_card", "main_short"} else
                "complex" if source in {"llm", "web"} else
                "fallback"
            )
        if cmd_id:
            self._by_cmd[(task_id, cmd_id)] = trace_id

    def first_frame(
        self, task_id: int, cmd_id: str, *, latency_ms: int | None = None,
        client_source: str = "android", ts: float | None = None,
    ) -> bool:
        if client_source not in {"android", "web_console", "web_monitor"}:
            return False
        trace_id = self._by_cmd.get((task_id, cmd_id))
        rec = self._records.get((task_id, trace_id)) if trace_id else None
        if rec is None or client_source in rec.local_starts:
            return False
        start = ts if ts is not None else time.time()
        rec.local_starts[client_source] = (start, latency_ms)
        if rec.client_first_frame_at is None:  # legacy fields = first local receipt from any client
            rec.client_first_frame_at, rec.client_first_frame_ms = start, latency_ms
        return True

    def played(
        self,
        task_id: int,
        cmd_id: str,
        *,
        latency_ms: int | None = None,
        ts: float | None = None,
    ) -> bool:
        trace_id = self._by_cmd.get((task_id, cmd_id))
        if not trace_id:
            return False
        rec = self._records.get((task_id, trace_id))
        if rec is None or rec.client_played_at is not None:
            return False
        rec.client_played_at = ts if ts is not None else time.time()
        rec.client_played_ms = latency_ms
        return True

    def play_failed(self, task_id: int, cmd_id: str, error: str = "", *, ts: float | None = None) -> bool:
        trace_id = self._by_cmd.get((task_id, cmd_id))
        if not trace_id:
            return False
        rec = self._records.get((task_id, trace_id))
        if rec is None or rec.play_failed_at is not None or rec.client_played_at is not None:
            return False
        rec.play_failed_at = ts if ts is not None else time.time()
        rec.play_error = error if error in {"synth_failed", "decoder_error", "playback_failed"} else "playback_failed"
        return True

    def get(self, task_id: int, trace_id: str) -> TraceRecord | None:
        return self._records.get((task_id, trace_id))

    def recent(self, task_id: int, limit: int = 50) -> list[dict]:
        order = list(self._order.get(task_id, ()))[-limit:]
        out = []
        for tid in order:
            rec = self._records.get((task_id, tid))
            if rec is not None:
                out.append(rec.to_dict())
        return out

    def summary(self, task_id: int) -> dict:
        order = list(self._order.get(task_id, ()))
        recs = [self._records[(task_id, tid)] for tid in order if (task_id, tid) in self._records]
        buckets: dict[str, dict[str, list[int]]] = {
            "all": {"capture_to_dispatch": [], "prepare": [], "capture_to_first_frame": [], "capture_to_played": [], "dispatch_to_first_frame": []},
            "faq": {"capture_to_dispatch": [], "prepare": [], "capture_to_first_frame": [], "capture_to_played": [], "dispatch_to_first_frame": []},
            "complex": {"capture_to_dispatch": [], "prepare": [], "capture_to_first_frame": [], "capture_to_played": [], "dispatch_to_first_frame": []},
            "partial": {"capture_to_dispatch": [], "prepare": [], "capture_to_first_frame": [], "capture_to_played": [], "dispatch_to_first_frame": []},
            "fallback": {"capture_to_dispatch": [], "prepare": [], "capture_to_first_frame": [], "capture_to_played": [], "dispatch_to_first_frame": []},
        }
        for r in recs:
            d = r.to_dict()
            kinds = ["all"]
            if r.answer_kind in buckets:
                kinds.append(r.answer_kind)
            for k in kinds:
                b = buckets[k]
                if d["captured_to_dispatch_ms"] is not None:
                    b["capture_to_dispatch"].append(d["captured_to_dispatch_ms"])
                if d["prepare_duration_ms"] is not None:
                    b["prepare"].append(d["prepare_duration_ms"])
                if d["captured_to_first_frame_ms"] is not None:
                    b["capture_to_first_frame"].append(d["captured_to_first_frame_ms"])
                if d["captured_to_played_ms"] is not None:
                    b["capture_to_played"].append(d["captured_to_played_ms"])
                if d["dispatch_to_first_frame_ms"] is not None:
                    b["dispatch_to_first_frame"].append(d["dispatch_to_first_frame_ms"])

        return {
            "scope": "server_and_client_local",
            "note": "已下发不代表观众已听到；client_first_frame 仅代表某客户端本地播放位置开始推进（服务端收到回执）；local_starts 区分 Android 及网页，各端不相互代替，audience_heard 需观众端回放另验。",
            "tracked": len(recs),
            "dispatched": sum(1 for r in recs if r.dispatched_at is not None),
            "client_first_frame": sum(1 for r in recs if r.client_first_frame_at is not None),
            "client_played": sum(1 for r in recs if r.client_played_at is not None),
            "play_failed": sum(1 for r in recs if r.play_failed_at is not None),
            "filter_counts": dict(self._filter_counts.get(task_id, {})),
            "latency_ms": {
                kind: {stage: _stats_of(vals) for stage, vals in stages.items()}
                for kind, stages in buckets.items()
            },
        }
