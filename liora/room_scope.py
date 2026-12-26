"""Playback library selection. Only call with validated local choices."""
from __future__ import annotations
from typing import Protocol

class LiveTask(Protocol):
    room_id: int
    schedule_config: dict


def script_rooms(task: LiveTask) -> set[int | None]:
    """网页明确选库后只使用选中的范围。未选过库的旧客户端保留原协议。"""
    choice = (task.schedule_config or {}).get("_playback_library")
    if choice is None:
        return {task.room_id, None}
    rooms = {choice["room_id"]}
    if choice.get("include_shared"):
        rooms.add(None)
    return rooms


def uses_room(task: LiveTask, room_id: int) -> bool:
    return task.room_id == room_id or room_id in script_rooms(task)
