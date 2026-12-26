"""登录失败节流。

内部部署也暴露在局域网里，`/auth/login` 若无限次尝试，弱密码（内部常见）会被离线爆破。
这里按「客户端 IP + 手机号」做滑动窗口计数：窗口内失败达到阈值后短暂锁定，
成功登录清零。纯进程内实现，与调度引擎的单进程约束一致（见 `services/singleton.py`）。
"""

from __future__ import annotations

import time
from collections import defaultdict, deque

from ..core.config import get_settings


class LoginThrottle:
    """按 key 记录失败时间戳，超过阈值则拒绝一段时间。"""

    def __init__(self, max_failures: int | None = None, window_seconds: int | None = None) -> None:
        settings = get_settings()
        self.max_failures = settings.login_max_failures if max_failures is None else max_failures
        self.window_seconds = settings.login_lockout_seconds if window_seconds is None else window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._failures[key]
        while q and now - q[0] > self.window_seconds:
            q.popleft()
        return q

    def is_locked(self, key: str) -> tuple[bool, int]:
        """返回 (是否锁定, 剩余秒数)。"""
        now = time.time()
        q = self._prune(key, now)
        if self.max_failures <= 0 or len(q) < self.max_failures:
            return False, 0
        if self.window_seconds <= 0:
            return False, 0
        remain = int(self.window_seconds - (now - q[0])) + 1
        return True, max(remain, 1)

    def record_failure(self, key: str) -> None:
        now = time.time()
        q = self._prune(key, now)
        q.append(now)
        # 防御性上限，避免大量不同 IP 撑爆内存
        if len(self._failures) > 5000:
            for k in [k for k, v in self._failures.items() if not v][:1000]:
                self._failures.pop(k, None)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


throttle = LoginThrottle()
