"""Inbound-only event receiver. No browser, platform cookies or platform requests.

The historical module name remains a packaging detail. This object represents a
single explicit connection generation, NOT evidence that any platform is live.
"""
from __future__ import annotations

import hashlib
import secrets
import time

class AuthorizedEventReceiver:
    def __init__(self, *, user_id: int, room_pk: int, room_id: str, task_id: int):
        self.identity = (user_id, room_pk, task_id)
        self.room_id = room_id
        self.active = True
        self.last_received_at: float | None = None
        self.accepted = self.duplicates = 0
        self._digest = b""
        self._until = 0.0
        self._budget = 120.0
        self._refilled = time.monotonic()

    def issue(self, seconds: int) -> tuple[str, int]:
        if not self.active or not 60 <= seconds <= 86400:
            raise ValueError("receiver closed or invalid lifetime")
        token = secrets.token_urlsafe(32)
        self._digest = hashlib.sha256(token.encode("ascii")).digest()
        self._until = time.monotonic() + seconds
        return token, int(time.time()) + seconds

    def permits(self, token: str) -> bool:
        if not self.active or not self._digest or time.monotonic() >= self._until:
            return False
        if not 32 <= len(token) <= 96 or not token.isascii():
            return False
        return secrets.compare_digest(hashlib.sha256(token.encode("ascii")).digest(), self._digest)

    def allow_batch(self, count: int) -> bool:
        # One serving process; token rotation does not reset the task's budget.
        now = time.monotonic()
        self._budget = min(120.0, self._budget + max(0, now-self._refilled)*20)
        self._refilled = now
        if count > self._budget:
            return False
        self._budget -= count
        return True

    def revoke(self):
        self._digest = b""
        self._until = 0.0

    async def stop(self):
        self.revoke()
        self.active = False

    def snapshot(self) -> dict:
        return {"kind": "authorized_push", "running": self.active,
                "room_id": self.room_id, "key_configured": self.active and bool(self._digest) and time.monotonic() < self._until,
                "accepted": self.accepted, "duplicates": self.duplicates,
                "received_event": self.last_received_at is not None,
                "last_received_at": self.last_received_at}
