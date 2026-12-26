"""Bounded, runtime-local work for the opt-in assistant. Workers never own the microphone."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from .grounded_answer import Result
from .grounded_rollout import Access


@dataclass
class Turn:
    trace: str
    nick: str
    text: str
    deadline: float
    session: int
    grant: Access
    worker: asyncio.Task | None = None
    result: Result | None = None
    approval: tuple | None = None
    audio_url: str | None = None
    audio_revision: str = ""
    voice: int = 0
    attempts: int = 0


class CohostLane:
    """One result per admitted event. Ready turns retain admission order."""
    CAPACITY = 32
    WORKERS = 2

    def __init__(self):
        self.turns: dict[str, Turn] = {}
        self.previous_grant = None
        self.reply_streak = 0
        self.last_sales_at = 0.0

    def sales_due(self, now, interval):
        return self.reply_streak >= 2 and now >= self.last_sales_at + interval

    def remove(self, key):
        turn = self.turns.pop(key, None)
        if turn and turn.worker and not turn.worker.done() and turn.worker is not asyncio.current_task():
            turn.worker.cancel()

    def stop(self):
        for key in list(self.turns):
            self.remove(key)

    def invalidate_preparation(self):
        for turn in self.turns.values():
            if turn.worker and not turn.worker.done():
                turn.worker.cancel()
            turn.worker = turn.approval = turn.result = turn.audio_url = None

    def ready(self):
        return next((t for t in self.turns.values() if t.result is not None), None)
