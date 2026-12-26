"""播报健康告警：把分散的指标收成「现在有哪几件事该有人看一眼」。

设计原则：
- 只做判定，不做通知。通知（邮件/企业微信）要外部凭据，这里不碰。
- 每条告警带 code/level/detail/threshold，让人能直接照着排查，而不是只看到一个红点。
- 数据不全时宁可报 insufficient 也不报 ok：把「没数据」当成「正常」是最常见的误判。
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from ..core.config import Settings
from ..models import BroadcastLog, ClientError, Script
from .metrics import broadcast_metrics

LEVEL_ORDER = {"ok": 0, "info": 1, "warn": 2, "critical": 3}


def _alert(code: str, level: str, title: str, detail: str, value=None, threshold=None) -> dict:
    return {
        "code": code,
        "level": level,
        "title": title,
        "detail": detail,
        "value": value,
        "threshold": threshold,
    }


def _disk_alert(settings: Settings, min_free_gb: float) -> dict | None:
    """数据目录所在磁盘余量。SQLite 写满会直接抛 OperationalError，播放端只看到 500。"""
    try:
        usage = shutil.disk_usage(str(settings.data_dir))
    except OSError:
        return None
    free_gb = round(usage.free / (1024 ** 3), 2)
    if free_gb >= min_free_gb:
        return None
    level = "critical" if free_gb < min_free_gb / 2 else "warn"
    return _alert(
        "disk_low",
        level,
        "数据目录所在磁盘余量不足",
        f"数据目录剩余 {free_gb} GB，低于阈值 {min_free_gb} GB。写满后新话术、音频与播报记录都会写失败。",
        free_gb,
        min_free_gb,
    )


def _client_error_alert(
    session: Session, user_id: int, task_id: int | None, window_minutes: int, max_errors: int
) -> dict | None:
    since = datetime.now(timezone.utc) - timedelta(minutes=max(1, window_minutes))
    q = select(ClientError).where(ClientError.user_id == user_id, ClientError.updated_at >= since)
    if task_id:
        q = q.where(ClientError.task_id == task_id)
    rows = list(session.exec(q).all())
    total = sum(r.count or 1 for r in rows)
    if total < max_errors:
        return None
    kinds: dict[str, int] = {}
    for r in rows:
        kinds[r.kind or "other"] = kinds.get(r.kind or "other", 0) + (r.count or 1)
    top = sorted(kinds.items(), key=lambda kv: -kv[1])[:3]
    desc = "、".join(f"{k} {v} 次" for k, v in top)
    return _alert(
        "client_errors_spike",
        "warn",
        "客户端异常集中出现",
        f"最近 {window_minutes} 分钟客户端上报 {total} 次异常（{desc}）。"
        "playback 多为自动播放被拦或音频取不到，synth 多为上游 TTS 不可用，ws 多为网络或页面切后台。",
        total,
        max_errors,
    )


def _prefetch_alert(session: Session, user_id: int, task_id: int | None, min_rate: float) -> dict | None:
    """预合成覆盖率过低时，每句话都要现场合成，播报节奏会被拖慢。"""
    from ..api.routes import _coverage  # 局部导入：routes 会反向导入本模块的告警评估

    room_id = None
    if task_id:
        from ..models import LiveTask

        t = session.exec(select(LiveTask).where(LiveTask.id == task_id)).first()
        room_id = t.room_id if t else None
    try:
        cov = _coverage(user_id, room_id)
    except Exception:  # 覆盖率算不出来不该把整个告警端点带崩
        return None
    total = cov.get("total") or 0
    if total < 5:
        return None
    rate = cov.get("coverage") or 0.0
    if rate >= min_rate:
        return None
    return _alert(
        "prefetch_low",
        "warn",
        "预合成覆盖率偏低",
        f"可预合成话术 {total} 条中仅 {cov.get('ready')} 条就绪（{round(rate * 100)}%），"
        f"低于阈值 {round(min_rate * 100)}%。未就绪的话术每句都要现场合成，播报会有 1–2 秒延迟。",
        rate,
        min_rate,
    )


def _no_subscriber_alert(engine_obj, task_id: int | None) -> dict | None:
    """任务在跑但没有播放端订阅：这时服务端认为「没人听」，主循环直接空转不发话。"""
    if not engine_obj or not task_id:
        return None
    try:
        if not engine_obj.is_running(task_id):
            return None
        engine_obj.hub.prune(task_id)
        subs = engine_obj.hub.speaker_count(task_id)
    except Exception:
        return None
    if subs > 0:
        return None
    return _alert(
        "no_subscriber",
        "critical",
        "任务在跑但没有任何播放端订阅",
        "服务端此刻不会下发任何播报——主循环在没有订阅者时直接跳过。"
        "请确认控制台页面开着、伴听页开着，或客户端 WebSocket 没有掉线。",
        subs,
        1,
    )


def _danmaku_alert(engine_obj, task_id: int | None, starved_max: int) -> dict | None:
    """弹幕采集是否还在真的收到东西。

    为什么单独立一条：采集器「在跑」和「在收弹幕」是两件事，以前看板上只有前者。
    实测断流后采集统计八小时不动、running 一直是 True，界面一片正常，
    直到有人发现「怎么没人说话」——所以必须有一条盯住收帧的告警。

    判定两档：
    - 连续若干个会话连首帧都等不到（starved_sessions）→ 多半是平台侧改了接入方式
      或风控拦了 wss，重连解决不了，要人去查采集实现 — critical。
    - 收到过帧但最近一直静默（alive 为假）→ 断流，重连循环会自己处理；
      连续多次仍不恢复也升到 critical，避免它在临界状态反复抖动却没人管。
    """
    if not engine_obj or not task_id:
        return None
    try:
        state = engine_obj.collector_source(task_id)
    except Exception:
        return None
    # 没在采集是配置选择（手动来源），不是故障
    if not state.get("running"):
        return None
    if state.get("live_ended"):
        # 已下播：wss 本来就不推帧，这时静默是正常状态，别制造噪音
        return None

    starved = int((state.get("stats") or {}).get("starved_sessions") or 0)
    if starved >= starved_max:
        return _alert(
            "danmaku_starved",
            "critical",
            "弹幕采集连不上数据流",
            f"连续 {starved} 次连接未收到可解析的首帧（提醒阈值 {starved_max} 次）。"
            + ((state.get("capture") or {}).get("detail") or "请核对本场房号和平台可见弹幕。尚不能据此认定下播、平台鉴权或协议变化。"),
            starved,
            starved_max,
        )

    if not state.get("alive"):
        ago = state.get("last_frame_ago")
        return _alert(
            "danmaku_stalled",
            "warn",
            "弹幕流已静默",
            (
                f"超过 {ago} 秒没有收到任何弹幕帧，采集器正在自动重连"
                if ago is not None
                else "采集器连上后还没有收到第一帧，正在等待"
            )
            + "。若长时间不恢复会升级为「连不上数据流」。",
            ago,
            None,
        )

    # 收着帧但解不出已知消息，且这种情况越来越多：协议字段可能变了
    stats = state.get("stats") or {}
    unparsed = int(stats.get("unparsed_methods") or 0)
    if unparsed >= 200 and unparsed > int(stats.get("chat") or 0):
        return _alert(
            "danmaku_unparsed",
            "warn",
            "弹幕帧能收到但解不出内容",
            f"有 {unparsed} 个采集消息未被识别，多于已交付的文字聊天。仅凭此值不能判断是否漏采了问句。",
            unparsed,
            None,
        )
    return None


def evaluate_alerts(
    session: Session,
    settings: Settings,
    user_id: int,
    task_id: int | None = None,
    *,
    window_minutes: int = 60,
    engine_obj=None,
) -> dict:
    """汇总当前该被注意的问题。level 取所有告警里最严重的一档。"""
    alerts: list[dict] = []
    ctx: dict = {"task_id": task_id, "window_minutes": window_minutes}

    m = broadcast_metrics(session, task_id, window_minutes) if task_id else None
    if m:
        ctx["dispatched"] = m["dispatched"]
        ctx["local_completed"] = m["local_completed"]
        ctx["local_completion_rate"] = m["local_completion_rate"]

        if m["outage_state"] == "suspect_outage":
            alerts.append(
                _alert("outage", "critical", "疑似播报中断", m["outage_hint"], m["local_completion_rate"])
            )

        rate = m["local_completion_rate"]
        if m["dispatched"] >= 10 and rate is not None and rate < settings.alert_completion_rate_min:
            alerts.append(
                _alert(
                    "completion_low",
                    "warn",
                    "本地播放完成率偏低",
                    f"最近 {window_minutes} 分钟下发 {m['dispatched']} 条，本地播完 {m['local_completed']} 条"
                    f"（{round(rate * 100)}%），低于阈值 {round(settings.alert_completion_rate_min * 100)}%。"
                    "注意这只看得到客户端播没播完，不代表观众听到。",
                    rate,
                    settings.alert_completion_rate_min,
                )
            )

        if m["stale_pending"] >= settings.alert_stale_pending_max:
            alerts.append(
                _alert(
                    "stale_pending",
                    "warn",
                    "多条播报长时间没有回报",
                    f"{m['stale_pending']} 条下发超过 {m['stale_pending_seconds']} 秒仍未回报，"
                    f"达到阈值 {settings.alert_stale_pending_max}。播放端可能已经掉线或页面被关闭。",
                    m["stale_pending"],
                    settings.alert_stale_pending_max,
                )
            )

        if m["latency_state"] == "missing":
            alerts.append(_alert("latency_missing", "info", "延迟数据缺失", m["latency_hint"]))

    subs = _no_subscriber_alert(engine_obj, task_id)
    if subs:
        alerts.append(subs)

    disk = _disk_alert(settings, settings.alert_disk_free_gb_min)
    if disk:
        alerts.append(disk)

    errs = _client_error_alert(session, user_id, task_id, window_minutes, settings.alert_client_error_max)
    if errs:
        alerts.append(errs)

    pref = _prefetch_alert(session, user_id, task_id, settings.alert_prefetch_rate_min)
    if pref:
        alerts.append(pref)

    # 弹幕采集：只在真的启用了采集器时才判，手动来源不产生噪音
    dm = _danmaku_alert(engine_obj, task_id, settings.alert_danmaku_starved_max)
    if dm:
        alerts.append(dm)
        try:
            sub = engine_obj.collector_source(task_id)
            ctx["danmaku"] = {
                "alive": sub.get("alive"),
                "last_frame_ago": sub.get("last_frame_ago"),
                "reconnects": sub.get("reconnects"),
                "starved_sessions": (sub.get("stats") or {}).get("starved_sessions"),
            }
        except Exception:
            pass

    # 只开播但窗口内一条都没下发，也是异常：要么没话术，要么主循环没跑起来
    if m and m["dispatched"] == 0 and engine_obj and task_id:
        try:
            running = engine_obj.is_running(task_id)
        except Exception:
            running = False
        if running:
            enabled = session.exec(
                select(Script).where(Script.user_id == user_id, Script.enabled == True)  # noqa: E712
            ).all()
            if not enabled:
                alerts.append(
                    _alert(
                        "no_scripts",
                        "critical",
                        "任务在跑但没有任何启用的话术",
                        "没有可用话术时主循环只会空转。请先导入或新增话术，再启动任务。",
                        0,
                        1,
                    )
                )

    level = "ok"
    for a in alerts:
        if LEVEL_ORDER.get(a["level"], 0) > LEVEL_ORDER.get(level, 0):
            level = a["level"]
    alerts.sort(key=lambda a: -LEVEL_ORDER.get(a["level"], 0))
    return {
        "level": level,
        "count": len(alerts),
        "alerts": alerts,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
        "context": ctx,
        "proves": "只说明服务端观测到的状态，不代表观众侧是否能听到",
    }
