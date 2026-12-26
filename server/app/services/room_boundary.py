"""房间级串行边界：开播调度与话术写库共用同一套占用判定与进程内互斥。

返修 P1-1：原先提交侧只在写库前查一次 ``LiveTask``，开播侧「先启动调度、后写
running」，两端不共享同一道边界，并发窗口内话术可能在播报中途被改写。第二轮又把
进程内互斥换成了 ``threading.RLock``，但它是**线程级且可重入**：同一事件循环里
两个协程在同一线程重复获取都能成功，且临界区跨 ``await`` 持有线程锁会阻塞事件
循环。本轮拆成两道互斥：

- DB 边界：同一账号同一房间存在 ``running`` / ``paused`` 的 ``LiveTask`` 即视为
  房间占用；Word V2 提交写库与开播启动调度都必须先过这条边界。跨进程 / 跨协程族的
  互斥最终由这条 DB 占用判定 + SQLite  busy 等待兜底。
- 进程内互斥：开播 / 提交 / 取消统一走 :func:`room_serial`（不可重入
  ``threading.Lock``），同一把锁形成共享互斥边界。``start_task`` 临界区只做同步的
  占用检查 + 状态写入 + commit，**不跨 await 持锁**；锁释放后再 ``await engine.start``。
  :func:`async_room_serial` 保留给仍在引用它的测试 / 其它路径，业务写路径不再使用。

锁序原则保持不变：写操作必须在锁内；只读校验留在锁外。新锁均**不可重入**，
已确认调用路径上没有嵌套获取（start / commit / cancel 各取一次）。

一期单机部署用进程内锁即可；多机部署前需替换为 DB 锁 / advisory lock。

本模块不依赖 word_v2，避免循环导入；调度器（``scheduler.py``）不在本模块改动范围内。
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager
from typing import AsyncIterator, Iterator

from sqlmodel import Session, select

from ..models import LiveTask, TaskStatus

# 房间占用状态：运行中 / 暂停播报（与提交侧门禁口径一致）
ACTIVE_TASK_STATUSES = (TaskStatus.RUNNING.value, TaskStatus.PAUSED.value)


def begin_room_write(session: Session) -> None:
    """SQLite 在检查房间和引用前就取得写锁，避免先读后写期间被并发删除。

    仅在写请求的同步事务中调用，调用方在下一次 await 前提交或回滚。
    """
    conn = session.connection()
    if conn.dialect.name == "sqlite" and not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")


_async_locks: dict[int, asyncio.Lock] = {}
_async_guard = threading.Lock()
_thread_locks: dict[int, threading.Lock] = {}
_thread_guard = threading.Lock()


class RoomOccupied(Exception):
    """房间被在跑 / 暂停任务占用；HTTP 层映射为 409。"""

    status_code = 409

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _get_async_lock(room_id: int) -> asyncio.Lock:
    with _async_guard:
        lock = _async_locks.get(room_id)
        if lock is None:
            lock = asyncio.Lock()
            _async_locks[room_id] = lock
        return lock


def _get_thread_lock(room_id: int) -> threading.Lock:
    with _thread_guard:
        lock = _thread_locks.get(room_id)
        if lock is None:
            # 不可重入：同一线程嵌套获取会死锁——调用方必须保证不嵌套进临界区
            lock = threading.Lock()
            _thread_locks[room_id] = lock
        return lock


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


def active_task(session: Session, user_id: int, room_id: int, *, include_library: bool = True) -> LiveTask | None:
    """返回该账号该房间当前占用中的任务（running / paused）；无占用返回 None。"""
    tasks = session.exec(select(LiveTask).where(
        LiveTask.user_id == user_id, LiveTask.status.in_(ACTIVE_TASK_STATUSES),
    ))
    return next((t for t in tasks if t.room_id == room_id or (include_library and room_id in script_rooms(t))), None)


def assert_room_free(
    session: Session,
    user_id: int,
    room_id: int,
    *,
    exclude_task_id: int | None = None,
) -> None:
    """房间边界校验：存在其他占用任务时抛 :class:`RoomOccupied`。"""
    # 开播仅互斥同一真实房间。写库还须排除借用本库的其他房间。
    task = active_task(session, user_id, room_id, include_library=exclude_task_id is None)
    if task is not None and task.id != exclude_task_id:
        raise RoomOccupied(
            f"房间 {room_id} 有运行中或暂停的任务（任务 {task.id}），禁止写入或启动"
        )


@asynccontextmanager
async def async_room_serial(room_id: int | None) -> AsyncIterator[None]:
    """async 侧按房间串行化临界区；``room_id`` 为 NULL（全局池）不持锁。

    协程可等待：第二个同房间协程在 ``await lock.acquire()`` 处挂起排队，
    不会像 ``threading.RLock`` 那样同线程重入穿透。
    """
    if room_id is None:
        yield
        return
    lock = _get_async_lock(room_id)
    await lock.acquire()
    try:
        yield
    finally:
        lock.release()


@contextmanager
def room_serial(room_id: int | None) -> Iterator[None]:
    """sync 侧按房间串行化临界区；``room_id`` 为 NULL（全局池）不持锁——全局池本就禁写。"""
    if room_id is None:
        yield
        return
    with _get_thread_lock(room_id):
        yield
