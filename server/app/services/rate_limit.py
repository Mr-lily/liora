"""进程内滑动窗口限流。

为什么需要：`rate_limit_per_minute` 之前只有配置没有消费点，等于没限流。
内部部署也在局域网可达，一个脚本刷 `/live/tasks/{id}/messages` 就能把调度队列撑满。
这里按「客户端 IP + 读/写分组」计数，超限直接 429 并给 `Retry-After`。

单进程约束：计数器放进程内存，和调度引擎一样只对单 worker 成立。
多 worker 时每个进程各有一份计数，实际阈值翻倍 —— 这是可接受的降级（限流偏松），
但状态分裂的调度引擎已被 `services/singleton.py` 挡在启动阶段，所以不会真出现多 worker。
"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.requests import Request

# 每 1000 个 key 检查一次，及时清掉过期的空桶，避免 IP 轮换把内存撑大
_PRUNE_EVERY = 1000
_MAX_KEYS = 20000


class SlidingWindowLimiter:
    """按 key 的滑动窗口计数器。

    只记录「被拒绝」与「被放行」的次数，不做精确的令牌桶补偿：
    内部使用场景下，宁可限得略松也不要误伤正常操作。
    """

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._hits = 0          # 累计拒绝次数，供 /health 观察
        self._allowed = 0       # 累计放行次数
        self._ops = 0

    # ------------------------------------------------------------ 内部

    def _prune(self, key: str, now: float, window: float) -> deque[float]:
        q = self._events.get(key)
        if q is None:
            q = deque()
            self._events[key] = q
        while q and now - q[0] >= window:
            q.popleft()
        return q

    def _maybe_gc(self) -> None:
        self._ops += 1
        if self._ops % _PRUNE_EVERY:
            return
        for k in [k for k, q in self._events.items() if not q]:
            self._events.pop(k, None)
        # 极端情况下（大量不同 IP）直接整体清空，宁可少限一次也不要吃满内存
        if len(self._events) > _MAX_KEYS:
            self._events.clear()

    # ------------------------------------------------------------ 对外

    def allow(self, key: str, limit: int, window_seconds: float = 60.0) -> tuple[bool, int]:
        """返回 (是否放行, 建议等待秒数)。

        `limit <= 0` 或 `window_seconds <= 0` 表示限流关闭，永远放行。
        """
        if limit <= 0 or window_seconds <= 0:
            return True, 0
        now = time.monotonic()
        with self._lock:
            self._maybe_gc()
            q = self._prune(key, now, window_seconds)
            if len(q) < limit:
                q.append(now)
                self._allowed += 1
                return True, 0
            self._hits += 1
            # 最早的一次请求滑出窗口时才会腾出名额
            wait = int(window_seconds - (now - q[0])) + 1
            return False, max(1, min(wait, int(window_seconds)))

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "hits": self._hits,
                "allowed": self._allowed,
                "keys": len(self._events),
            }

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._hits = 0
            self._allowed = 0
            self._ops = 0


limiter = SlidingWindowLimiter()


# ---------------------------------------------------------------- 中间件辅助

_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# 这些路径不计数：健康检查要能被监控高频轮询，静态资源只是页面加载
_EXEMPT_PREFIXES = ("/health", "/static/", "/docs", "/openapi.json", "/redoc")


def should_limit(path: str, method: str) -> str | None:
    """返回限流分组名；`None` 表示这条路不参与限流。"""
    if method == "OPTIONS":
        return None
    if any(path.startswith(p) for p in _EXEMPT_PREFIXES):
        return None
    if not path.startswith("/api/"):
        return None
    # 控制台自身的 HTML/JS/CSS 是页面加载，按页面资源对待
    if path.startswith("/api/v1/console"):
        return None
    return "write" if method in _WRITE_METHODS else "read"


def _literal_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """只接受裸 IPv4/IPv6 地址，不接受主机名、端口、CIDR 或 zone ID。"""
    if "%" in value:
        return None
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def request_client_ip(request: Request, trusted_proxies: str) -> str | None:
    """共用的客户端 IP：仅实际连接来自受信 IP 时读取最左合法 XFF 地址。

    上游必须清洗/覆盖客户端提供的 X-Forwarded-For，且 ASGI client 必须保留
    原始连接 peer；已经由 uvicorn 代理头中间件改写的 client 不能用作白名单依据。
    空配置、非受信 peer、无合法 XFF 时保留原 host（包括非 IP host）。
    """
    client = request.client
    if client is None:
        return None
    host = client.host
    if not trusted_proxies.strip():
        return host
    peer = _literal_ip(host)
    if peer is None:
        return host
    trusted = {
        address
        for value in trusted_proxies.split(",")
        if (address := _literal_ip(value.strip())) is not None
    }
    if peer not in trusted:
        return host
    # 多个同名头按收到的顺序处理，与逗号拼接的 XFF 链行为一致。
    for header in request.headers.getlist("x-forwarded-for"):
        for value in header.split(","):
            address = _literal_ip(value.strip())
            if address is not None:
                return str(address)
    return host


def client_group_key(client_host: str | None, group: str) -> str:
    return f"{client_host or 'unknown'}|{group}"
