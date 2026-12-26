"""Positive, room-and-owner-specific permissions for the opt-in evidence route."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json


@dataclass(frozen=True)
class Access:
    user_id: int = 0
    room_id: int = 0
    active: bool = False
    model: bool = False
    public: bool = False
    intent: bool = False


CLOSED = Access()
_BJ = timezone(timedelta(hours=8))
_REQUIRED = {"user_id", "room_id", "mode", "until"}


def _unique(fields):
    row = dict(fields)
    if len(row) != len(fields):
        raise ValueError("duplicate key")
    return row


@lru_cache(maxsize=4)
def _roster(raw):
    """Invalid/ambiguous settings grant nobody; unexpired entries are paired, not two sets."""
    try:
        rows = json.loads(raw, object_pairs_hook=_unique)
        if not isinstance(rows, list) or len(rows) > 128:
            return {}
        out = {}
        for row in rows:
            if (not isinstance(row, dict) or not _REQUIRED <= row.keys() <= _REQUIRED | {"intent"}
                    or type(row["user_id"]) is not int or row["user_id"] <= 0
                    or type(row["room_id"]) is not int or row["room_id"] <= 0
                    or row["mode"] not in ("offline", "docs", "web")
                    or type(row.get("intent", False)) is not bool
                    or (row["mode"] == "offline" and row.get("intent"))
                    or not isinstance(row["until"], str)):
                return {}
            key = row["user_id"], row["room_id"]
            until = date.fromisoformat(row["until"])
            if key in out or until.isoformat() != row["until"]:
                return {}
            out[key] = until, row["mode"], row.get("intent", False)
        return out
    except (TypeError, ValueError, RecursionError):
        return {}


def room_access(settings, user_id, room_id, *, today=None):
    if (not settings.danmaku_grounded_answers or type(user_id) is not int or type(room_id) is not int
            or user_id <= 0 or room_id <= 0):
        return CLOSED
    raw = settings.danmaku_grounded_rollout
    if not isinstance(raw, str) or not raw or len(raw) > 32768:
        return CLOSED
    row = _roster(raw).get((user_id, room_id))
    if row is None or row[0] < (today or datetime.now(_BJ).date()):
        return CLOSED
    _, mode, intent = row
    return Access(user_id, room_id, True, mode in ("docs", "web"),
                  mode == "web" and settings.danmaku_grounded_public,
                  intent and settings.danmaku_grounded_intent)
