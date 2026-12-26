"""播报指令中枢：按任务维护 WebSocket 订阅者，服务端决策后下发 ServerCommand。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import OrderedDict, defaultdict, deque

from fastapi import WebSocket

from ..schemas import ServerCommand

log = logging.getLogger("ailive.commands")


class CommandHub:
    def __init__(self) -> None:
        # ws -> role。role 决定「这一路要不要出声」：
        # console = PC 控制台（勾了「PC 本地播音」才播），monitor = 手机伴听页（一定播）。
        # viewer = 远程监看端，只收广播，永不占用出声权。
        # 2026-12-05 之前这里是 set，不分角色，SPEAK 广播给全部订阅者——
        # 于是「控制台开着 + 手机伴听页也开着」时两边同时播同一句话，
        # 手机延迟一点、喇叭不同，人听到的就是「左右声道不同步、有回音」。
        # 现在 SPEAK 只下发给一个出声端，其余连接只收 DANMAKU/REPORT 这类展示指令。
        self._subs: dict[int, dict[WebSocket, str]] = defaultdict(dict)
        self._lock = asyncio.Lock()
        # 每个任务的播报历史，用于同文案频控
        self._last_spoken: dict[int, dict[str, float]] = defaultdict(dict)
        self._paused: set[int] = set()
        # 最近下发的指令（新连接的客户端可补拉）
        self._recent: dict[int, deque] = defaultdict(lambda: deque(maxlen=50))
        # 当前持有出声权的连接。出声权必须互斥：切换时必须先把旧持有者停掉，
        # 否则两端会在一段时间里各放各的——现场听到的就是回声。
        self._speech_owner: dict[int, WebSocket] = {}

    async def subscribe(self, task_id: int, ws: WebSocket, role: str = "console") -> None:
        await ws.accept()
        async with self._lock:
            self._subs[task_id][ws] = role if role in {"console", "monitor", "viewer"} else "console"

    async def unsubscribe(self, task_id: int, ws: WebSocket) -> None:
        async with self._lock:
            self._subs[task_id].pop(ws, None)
            if not self._subs[task_id]:
                self._subs.pop(task_id, None)
            if self._speech_owner.get(task_id) is ws:
                self._speech_owner.pop(task_id, None)

    def speech_role(self, task_id: int) -> str | None:
        """这一任务的播报该发给谁：有手机伴听页就给它，否则给控制台。

        手机伴听页是专门用来对着直播间外放的（HANDOFF 版本 A），它的音频链路
        只做一件事；PC 控制台还兼着界面交互，声音容易和别的标签页/提示音混在一起。
        所以只要有 monitor 在线，就只让它出声，控制台退回「只看不播」。
        """
        roles = self._subs.get(task_id) or {}
        if not roles:
            return None
        if any(r == "monitor" for r in roles.values()):
            return "monitor"
        if any(r == "console" for r in roles.values()):
            return "console"
        return None  # viewer 在线不代表有出声端

    def speaker_count(self, task_id: int) -> int:
        """当前角色下连了几路。

        emit 只投一路，但「开了两个伴听页」「刷新后旧连接没断」这类情况仍然
        值得让人看见——现场判断回声是不是自己多开造成的，就靠这个数。
        """
        want = self.speech_role(task_id)
        if want is None:
            return 0
        roles = self._subs.get(task_id) or {}
        return sum(1 for r in roles.values() if r == want)

    def is_paused(self, task_id: int) -> bool:
        return task_id in self._paused

    def set_paused(self, task_id: int, paused: bool) -> None:
        if paused:
            self._paused.add(task_id)
        else:
            self._paused.discard(task_id)

    def allow_speak(self, task_id: int, text: str, min_interval: int) -> bool:
        """同文案频控：间隔内重复文案直接拒绝。"""
        return self.reserve_speak(task_id, text, min_interval) is not None

    def reserve_speak(self, task_id: int, text: str, min_interval: int) -> tuple[float, float | None] | None:
        now = time.time()
        spoken = self._last_spoken[task_id]
        last = spoken.get(text)
        if last is not None and now - last < min_interval:
            return None
        spoken[text] = now
        if len(spoken) > 200:
            for k in list(spoken)[:50]:
                spoken.pop(k, None)
        return now, last

    def release_unsent_speak(self, task_id: int, text: str, reservation: tuple[float, float | None]) -> None:
        """确认未下发时撤回这一次预约，不能清除更新的成功记录。"""
        timestamp, previous = reservation
        spoken = self._last_spoken.get(task_id)
        if spoken is None or spoken.get(text) != timestamp:
            return
        if previous is None:
            spoken.pop(text, None)
        else:
            spoken[text] = previous

    async def _evict_previous_speaker(self, task_id: int, target: WebSocket) -> None:
        """出声权移交：先让旧持有者立刻停播。

        回声的机制是「交接时没人喊停」：旧连接手里已经下发的音频会继续播完
        自己的队列，新连接同时开始播同一句，两路声音差几十毫秒叠在一起。
        所以换人前补一条 STOP_AUDIO，让旧连接清空队列并停掉正在播的那一条，
        之后新的 SPEAK 才发出去。

        同一路连续播报（prev 就是 target）不动：那是正常的「下一句」，不是交接。

        注意这里**只负责停旧的，不登记新的**：新持有者必须等 send_text 真的成功
        才算数（见 emit）。之前在这里同步写 owner，遇到「首选那一路刚好断了、
        实际发给了次新那一路」时，owner 会指到一个没出声的连接上——下次交接就
        去停那个死的，真正在播的那一路没人管，回声原样复现。
        """
        prev = self._speech_owner.get(task_id)
        if prev is None or prev is target:
            return
        stop = ServerCommand(cmd_id=uuid.uuid4().hex, task_id=task_id, type="STOP_AUDIO",
                             payload={"reason": "speaker_handover"}, ts=time.time())
        try:
            await prev.send_text(stop.model_dump_json())
        except Exception:  # noqa: BLE001
            # 旧连接已经死了：它就是回声的另一半来源，停不掉也无所谓，别影响本次下发
            pass

    async def emit(self, task_id: int, cmd_type: str, payload: dict, *, before_send=None,
                   speech: bool = False, after_handoff: bool = False, before_retry=None) -> ServerCommand | None:
        """准备指令后先执行审计回调，再发送；没有订阅或全部发送失败不计下发。

        speech=True 表示这条指令会出声：只发给 `speech_role()` 选中的那一路，
        并由该路决定播不播（控制台还可能因为「PC 本地播音」没勾而不播）。
        其余指令（DANMAKU/REPORT/SWITCH_VOICE）照旧广播，纯展示、不发声音。
        """
        self.prune(task_id)
        async with self._lock:
            subs = dict(self._subs.get(task_id, ()))
        if not subs:
            return None
        if speech:
            want = self.speech_role(task_id)
            same = [ws for ws, r in subs.items() if r == want]
            if not same:
                return None
            # 同一角色也可能连着多路：手机开了两个伴听页、控制台开了两个标签页、
            # 或者断线重连时旧连接还没被 prune 掉。全部发出去就是两台设备同时播
            # 同一句——延迟差几十毫秒，人听到的就是错位回声。
            # 只发最近接入的那一路，发送失败再退到次新的，保证总有一路出声。
            targets = same[::-1]
        else:
            targets = list(subs)
        cmd = ServerCommand(cmd_id=uuid.uuid4().hex, task_id=task_id, type=cmd_type, payload=payload, ts=time.time())
        late_prepare = bool(speech and after_handoff and before_send is not None)
        if before_send is not None and not late_prepare:
            await before_send(cmd)
        data = None if late_prepare else cmd.model_dump_json()
        dead: list[WebSocket] = []
        sent = 0
        evicted = False
        for ws in targets:
            if speech and not evicted:
                # 停旧的必须在真正投递之前：先停后播，中间不留重叠窗口。
                # 只做一次——首选那一路发送失败时循环会退到下一路，但旧持有者
                # 已经停过了，不必重复发 STOP_AUDIO。
                await self._evict_previous_speaker(task_id, ws)
                evicted = True
            if late_prepare:
                # Ownership transfer may await the previous device. Validate the scoped reply
                # afterwards, serialize the rechecked audio, then send with no intervening await.
                await before_send(cmd)
                data = cmd.model_dump_json()
                late_prepare = False
            elif dead and before_retry is not None:
                try:
                    await before_retry(cmd)
                except Exception:
                    for failed_ws in dead:
                        await self.unsubscribe(task_id, failed_ws)
                    raise
                data = cmd.model_dump_json()
            try:
                await ws.send_text(data)
            except Exception:  # noqa: BLE001
                dead.append(ws)
                continue
            sent += 1
            if speech:
                # 只有真的发出去的那一路才算持有出声权，后续交接停的才是对的人
                self._speech_owner[task_id] = ws
                break   # 出声指令只投一路，其余连接留作监看
        for ws in dead:
            await self.unsubscribe(task_id, ws)
        if sent == 0:
            return None
        self._recent[task_id].append(cmd)
        return cmd

    def recent(self, task_id: int, n: int = 50) -> list[ServerCommand]:
        return list(self._recent[task_id])[-n:]

    def subscriber_count(self, task_id: int) -> int:
        # 顺带清掉已断开但未触发 unsubscribe 的僵尸连接（浏览器刷新/切任务时常见）
        self.prune(task_id)
        return len(self._subs.get(task_id, ()))

    def prune(self, task_id: int | None = None) -> int:
        """移除底层已关闭的连接，返回清理数量。"""
        from starlette.websockets import WebSocketState

        ids = [task_id] if task_id is not None else list(self._subs.keys())
        removed = 0
        for tid in ids:
            live: dict = {}
            for ws, role in (self._subs.get(tid) or {}).items():
                if getattr(ws, "client_state", WebSocketState.CONNECTED) == WebSocketState.CONNECTED:
                    live[ws] = role
                else:
                    removed += 1
            if live:
                self._subs[tid] = live
            else:
                self._subs.pop(tid, None)
        return removed


hub = CommandHub()


class DanmakuBuffer:
    """进程内有界弹幕缓冲（Redis 未配置时的退化实现）：
    - 独立高优先级咨询队列（`chat`）与噪声队列（`member/like/follow/gift`），
      点赞/进场洪峰绝不会挤掉真实咨询；
    - 按平台事件 ID（msg_id）使用 OrderedDict FIFO 去重，避免随机淘汰近期 ID；
    - 所有超载/去重均记录明确计数与日志，禁止静默丢弃；
    - `asyncio.Event` 唤醒主循环，有弹幕立刻醒。
    """

    def __init__(self, max_size: int = 500, max_chat_size: int | None = None) -> None:
        self._max_size = max(1, int(max_size))
        self._max_chat_size = max(self._max_size, int(max_chat_size)) if max_chat_size is not None else max(200, self._max_size)
        self._chat_buf: dict[int, deque] = defaultdict(deque)
        self._noise_buf: dict[int, deque] = defaultdict(deque)
        self._seen: dict[int, OrderedDict[str, float]] = defaultdict(OrderedDict)
        self._drops: dict[int, dict[str, int]] = defaultdict(dict)
        self._wake: dict[int, asyncio.Event] = {}

    def _event(self, task_id: int) -> asyncio.Event:
        ev = self._wake.get(task_id)
        if ev is None:
            ev = asyncio.Event()
            self._wake[task_id] = ev
        return ev

    def _record_drop(self, task_id: int, reason: str) -> None:
        bucket = self._drops[task_id]
        bucket[reason] = bucket.get(reason, 0) + 1

    def push(self, task_id: int, msg_id: str, item: dict) -> bool:
        seen = self._seen[task_id]
        if msg_id in seen:
            self._record_drop(task_id, "duplicate_event_id")
            return False
        seen[msg_id] = time.time()
        seen.move_to_end(msg_id)
        while len(seen) > 4000:
            seen.popitem(last=False)

        if item.get("msg_type") == "chat":
            dq = self._chat_buf[task_id]
            if len(dq) >= self._max_chat_size:
                dq.popleft()
                self._record_drop(task_id, "chat_overflow")
                log.warning("弹幕咨询队列已满，淘汰最早一条 task=%s max=%d", task_id, self._max_chat_size)
            # Use our receipt clock, never a platform/user-provided timestamp, for the reply TTL.
            dq.append({**item, "_received_mono": time.monotonic()})
        else:
            dq = self._noise_buf[task_id]
            if len(dq) >= self._max_size:
                dq.popleft()
                self._record_drop(task_id, "noise_overflow")
            dq.append(item)

        # 唤醒主循环：这条弹幕不必等下一个轮询周期
        self._event(task_id).set()
        return True

    async def wait(self, task_id: int, timeout: float) -> bool:
        """等到有新弹幕或超时；返回 True 表示被唤醒（有新内容可处理）。"""
        ev = self._event(task_id)
        try:
            await asyncio.wait_for(ev.wait(), max(0.001, timeout))
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            # 必须在等待结束后清标志：先清再等会丢掉「等待期间正好 push」的信号
            ev.clear()

    def discard(self, task_id: int) -> None:
        """任务停止时清掉唤醒器，避免 runtimes 清了 event 还挂着。"""
        self._wake.pop(task_id, None)
        self._chat_buf.pop(task_id, None)
        self._noise_buf.pop(task_id, None)
        self._seen.pop(task_id, None)
        self._drops.pop(task_id, None)

    def wake(self, task_id: int) -> None:
        """主动叫醒主循环（不是靠弹幕，而是状态变了：占麦结束、暂停解除等）。"""
        self._event(task_id).set()

    def recent(self, task_id: int, n: int = 10) -> list[dict]:
        combined = list(self._chat_buf[task_id]) + list(self._noise_buf[task_id])
        return combined[-n:]

    def pending(self, task_id: int) -> int:
        """缓冲里还压着多少条没处理。"""
        return len(self._chat_buf[task_id]) + len(self._noise_buf[task_id])

    def pending_chat(self, task_id: int) -> int:
        """缓冲里还压着多少条**没回答的提问**。"""
        return len(self._chat_buf[task_id])

    def stats(self, task_id: int) -> dict:
        return {
            "chat_pending": len(self._chat_buf[task_id]),
            "noise_pending": len(self._noise_buf[task_id]),
            "drops": dict(self._drops.get(task_id, {})),
        }

    def peek_chat(self, task_id: int, limit: int = 8) -> list[dict]:
        """不移出队列，只看队头咨询条目（供后台并行预准备使用）。"""
        return list(self._chat_buf[task_id])[:limit]

    def requeue(self, task_id: int, items: list[dict]) -> None:
        """把已经取出、但还没处理就放下的条目塞回各自队列头，保持相对顺序。"""
        if not items:
            return
        chat_items = [it for it in items if it.get("msg_type") == "chat"]
        noise_items = [it for it in items if it.get("msg_type") != "chat"]
        if chat_items:
            dq = self._chat_buf[task_id]
            for it in reversed(chat_items):
                dq.appendleft(it)
            while len(dq) > self._max_chat_size:
                dq.pop()
                self._record_drop(task_id, "chat_overflow")
        if noise_items:
            dq = self._noise_buf[task_id]
            for it in reversed(noise_items):
                dq.appendleft(it)
            while len(dq) > self._max_size:
                dq.pop()
                self._record_drop(task_id, "noise_overflow")

    def has_priority_control(self, task_id: int, order) -> bool:
        """Do not let a ready-answer burst hide follow/order events behind ordinary room activity."""
        return (any(order(str(ev.get("content") or "")) or (ev.get("meta") or {}).get("action") == "follow"
                    for ev in self._chat_buf[task_id])
                or any(ev.get("msg_type") == "follow" or (ev.get("meta") or {}).get("action") == "follow"
                       for ev in self._noise_buf[task_id]))

    def take_chat_where(self, task_id: int, accept) -> list[dict]:
        """Transfer only selected chats; other chats keep their order and noise stays untouched."""
        queue = self._chat_buf[task_id]
        selected = []
        for _ in range(len(queue)):
            item = queue.popleft()
            if accept(item):
                selected.append(item)
            else:
                queue.append(item)
        return selected

    def snapshot_and_clear(self, task_id: int) -> list[dict]:
        chat_items = list(self._chat_buf[task_id])
        noise_items = list(self._noise_buf[task_id])
        self._chat_buf[task_id].clear()
        self._noise_buf[task_id].clear()
        return chat_items + noise_items
