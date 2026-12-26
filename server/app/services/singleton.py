"""调度引擎的进程独占锁。

调度引擎（`services/scheduler.py`）把任务状态放在进程内存里：占麦计时、当前指令 ID、
暂停集合、订阅关系都不在数据库或 Redis 中。因此同一个数据目录只能由一个进程跑引擎，
否则两个进程各持一份状态，会出现「任务显示开播但没反应」「两条指令同时抢麦」这类问题。

`uvicorn --workers N`（N>1）会启动多个进程，每个进程都执行 lifespan；默认实现无法感知
其它 worker 的存在。这里用数据目录下的文件锁让第一个拿到锁的进程继续，其余进程直接
失败退出，而不是带着半残的调度能力对外服务。

同进程内重复获取（测试里的 TestClient、热重载前的再次 init）直接复用已有句柄。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("ailive.singleton")

_LOCK_NAME = ".engine.lock"
_held_fd: int | None = None
_held_path: str | None = None
_held_depth = 0


def _try_lock(fd: int) -> None:
    """非阻塞拿独占锁；拿不到抛 OSError。"""
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire_engine_lock(data_root: str | os.PathLike[str]) -> tuple[bool, str]:
    """尝试独占数据目录。返回 (是否拿到, 说明)。

    拿不到说明另一个进程正在跑引擎；调用方应当拒绝启动，而不是降级继续。
    """
    global _held_fd, _held_path, _held_depth

    path = Path(data_root) / _LOCK_NAME
    if _held_fd is not None and _held_path == str(path):
        _held_depth += 1
        return True, "already held by this process"

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        # 锁的单位是 1 字节，文件为空时 msvcrt 会报错，先补一个占位字节
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        _try_lock(fd)
    except OSError as exc:
        os.close(fd)
        return False, f"{path} 已被其它进程占用（{exc.__class__.__name__}）"

    # 写入持有者 pid，方便排障；这一字节不影响已拿到的锁范围
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        os.truncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
    except OSError:  # 写 pid 只是排障信息，失败不影响锁的有效性
        log.debug("写入锁持有者 pid 失败", exc_info=True)

    _held_fd, _held_path = fd, str(path)
    _held_depth = 1
    return True, f"acquired {path}"


def release_engine_lock() -> None:
    """释放锁（主要给测试用；进程退出时操作系统会自动释放）。"""
    global _held_fd, _held_path, _held_depth
    if _held_fd is None:
        return
    _held_depth -= 1
    if _held_depth > 0:
        return
    try:
        os.close(_held_fd)
    except OSError:
        pass
    _held_fd, _held_path, _held_depth = None, None, 0
