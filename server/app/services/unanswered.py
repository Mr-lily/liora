"""未答问题汇总：把一场直播里「答不出来」的问题记下来，收场时出一份可补库的报告。

为什么要单独落库，而不是从 `broadcast_logs` 反推：
「答不出来」的判定散在 `SchedulerEngine._maybe_llm_reply` 的几条兜底出口里，
而 `broadcast_logs` 只记播出去的文本。兜底句（「这个我这儿没有准信儿」）与它原本
回答的那个问题之间没有任何可反推的联系；被频控拦掉的那几条甚至连播报记录都没有
（`_emit_speak` 返回 None，压根没占用麦）。所以在这里显式记一条：哪个问题、什么
时间、谁问的、为什么没答上。

为什么每次出现都落一行，而不是写入时合并计数：
报告要「出现次数 + 首次出现时间 + 原始问法」，看起来可以在写入时累加，但那样会
丢掉「第几次是什么时候、原文到底怎么问的」。append-only 之后再聚合，三个数都自然
得到，事后还能查具体某一条是谁问的。聚合只在出报告时做一次，代价可以忽略。

口径（与「宁可落空也不乱答」的既有规则一致）：
    未命中话术库、且最终只能用兜底话术收场的问题，算没回答出来。
反过来，命中话术库、用检索事实作答、或真实大模型真的生成了答案的，都不记。
被频控/节流拦住、一个字都没播的，同样记（`spoke=False`）——没回答是事实，
只是没占麦而已，补库时反而更要优先处理。

场次的界定时（这是产品口径，写在这里方便以后查）：
    开播（`POST /live/tasks/{tid}/collector/start` 成功）建立场次；
    下播（`collector/stop`）或停播（`tasks/{tid}/stop`，含连续跳过达上限的自动停止）
    收尾并落盘报告。服务重启导致的悬空场次，在下一次开播时标记为 interrupted 收尾，
    报告仍可由 `GET /live/sessions/{sid}/unanswered` 按库重算出来。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from sqlmodel import Session, select

from ..db.session import engine
from ..models import LiveSession, UnansweredQuestion

log = logging.getLogger("ailive.unanswered")

# 归一化时要剥掉的标点与空白。不能用 `\W`：Python 的 `\W` 把汉字也当非单词字符，
# 一句话会被清成空串，所有问题归并成同一条。
_PUNCT_RE = re.compile(
    r"[\s。，、！？.,!?~～…\-—:：;；'\"“”‘’()（）\[\]【】<>《》/\\|+*^&%$#@]+"
)

# 归一化时剥掉的称呼与语气词。只影响「归并成同一条」的判定，不影响报告里展示的原文。
_FILLERS = (
    "请问", "你好", "您好", "主播", "老师", "宝子", "家人们", "老铁",
    "啊", "呀", "呢", "吧", "吗", "哈", "哦", "嘛", "啦", "呗", "哇", "捏",
)

# 「要多少 / 要几个 / 要多大」里的「要」是口语垫字：剥离它不改变问的是哪个量，
# 但不去掉就会把「押金多少」和「押金要多少啊」算成两个问题，次数被摊薄。
# 只在紧挨数量疑问词时剥离——「要不要配送」这类里的「要」是有意义的，不能动。
_VERBAL_YAO_RE = re.compile(r"要(?=(多少|几|多大|多贵|多久|多远|多长|多重))")

# 未答原因。label 是给界面和报告看的中文说法，mode 落库。
MODE_LABELS: dict[str, str] = {
    "property_unknown": "本店参数无数据（只能说不确定）",
    "no_facts": "库外问题且查不到事实（只能说不确定）",
    "template": "模型不可用，只能如实兜底",
    "silent": "未能下发（例如频控或出声端不可用）",
    "unknown": "其他兜底",
}


# ------------------------------------------------------------------ 归一化

def normalize(text: str) -> str:
    """把一条弹幕压成「同一个问题」的键：去标点、去称呼、去语气尾巴、转小写。"""
    raw = (text or "").strip()
    if not raw:
        return ""
    t = _PUNCT_RE.sub("", raw.lower())
    t = _VERBAL_YAO_RE.sub("", t)
    for w in _FILLERS:
        t = t.replace(w, "")
    # 全是语气词的弹幕（「啊啊啊」）清完会变空串，退回原文本，别把不同的问题并成一条
    return t or raw.lower()


def _concept_of(question: str) -> str:
    """给补库用：这条问题落在话术库的哪个领域概念上。取不到就空串。"""
    try:
        from . import library

        cs = sorted(library.concepts(question))
        return cs[0] if cs else ""
    except Exception:  # noqa: BLE001
        return ""


def _local(dt: datetime | None) -> str:
    """库里存 UTC，报告按本机时区写，避免运营对着报告换算时间。"""
    if not dt:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


# ------------------------------------------------------------------ 场次

def start_session(task_id: int, user_id: int) -> int:
    """开一场。已存在未收尾的场次（服务重启留下的）先标 interrupted 收掉。"""
    with Session(engine) as s:
        stale = s.exec(
            select(LiveSession).where(
                LiveSession.task_id == task_id, LiveSession.ended_at.is_(None)  # type: ignore[union-attr]
            )
        ).all()
        for old in stale:
            old.ended_at = datetime.now(timezone.utc)
            old.end_reason = "interrupted"
            s.add(old)
        row = LiveSession(task_id=task_id, user_id=user_id)
        s.add(row)
        s.commit()
        s.refresh(row)
        return int(row.id or 0)


def end_session(session_id: int, reason: str) -> None:
    """收一场。已收过的不再改（重复下播不该把结束时间往后推）。"""
    if not session_id:
        return
    with Session(engine) as s:
        row = s.get(LiveSession, session_id)
        if not row or row.ended_at is not None:
            return
        row.ended_at = datetime.now(timezone.utc)
        row.end_reason = reason
        s.add(row)
        s.commit()


def open_session(task_id: int) -> int | None:
    """查这个任务当前还没收尾的场次 id（服务重启后重建内存映射用）。"""
    with Session(engine) as s:
        row = s.exec(
            select(LiveSession)
            .where(LiveSession.task_id == task_id, LiveSession.ended_at.is_(None))  # type: ignore[union-attr]
            .order_by(LiveSession.id.desc())  # type: ignore[union-attr]
        ).first()
        return int(row.id or 0) if row else None


# ------------------------------------------------------------------ 记账

def record(
    session_id: int,
    task_id: int,
    user_id: int,
    question: str,
    nickname: str = "",
    mode: str = "unknown",
    spoke: bool = False,
) -> None:
    """记一条没答出来的问题。调用方在播报热路径上，任何异常都不能往上抛。"""
    q = (question or "").strip()
    if not q or not session_id:
        return
    try:
        with Session(engine) as s:
            s.add(
                UnansweredQuestion(
                    session_id=session_id,
                    task_id=task_id,
                    user_id=user_id,
                    question=q[:500],
                    normalized=normalize(q)[:500],
                    nickname=(nickname or "")[:80],
                    mode=mode or "unknown",
                    spoke=bool(spoke),
                    concept=_concept_of(q),
                )
            )
            s.commit()
    except Exception:  # noqa: BLE001
        log.warning("未答问题落库失败 session=%s 弹幕=%s", session_id, q[:20], exc_info=True)


# ------------------------------------------------------------------ 聚合

def collect(session_id: int) -> dict:
    """把一场的原始记录聚合成报告。纯读，任何场次（含悬空的）都能算。"""
    with Session(engine) as s:
        sess = s.get(LiveSession, session_id)
        rows = s.exec(
            select(UnansweredQuestion)
            .where(UnansweredQuestion.session_id == session_id)
            .order_by(UnansweredQuestion.ts)  # type: ignore[union-attr]
        ).all()

    if sess is None:
        return {
            "session": {"id": session_id, "exists": False},
            "totals": {"occurrences": 0, "questions": 0, "spoke": 0, "silent": 0},
            "by_mode": [],
            "items": [],
        }

    groups: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        # 归并键按当前规则实时算，不直接用落库的 normalized：那个值是记账当时算的，
        # 归一化规则改进后旧记录会仍按老键分组，同一问题被拆成两条。落库值只作兜底。
        key = normalize(r.question) or r.normalized or f"id:{r.id}"
        g = groups.get(key)
        if g is None:
            g = {
                "key": key,
                "question": r.question,
                "count": 0,
                "first_at": r.ts,
                "last_at": r.ts,
                "variants": [],
                "nicknames": [],
                "modes": {},
                "concept": r.concept or "",
                "spoke": 0,
            }
            groups[key] = g
            order.append(key)
        g["count"] += 1
        if r.ts < g["first_at"]:
            g["first_at"] = r.ts
        if r.ts > g["last_at"]:
            g["last_at"] = r.ts
        if r.question and r.question not in g["variants"]:
            g["variants"].append(r.question)
        if r.nickname and r.nickname not in g["nicknames"]:
            g["nicknames"].append(r.nickname)
        g["modes"][r.mode] = g["modes"].get(r.mode, 0) + 1
        if r.spoke:
            g["spoke"] += 1
        if not g["concept"] and r.concept:
            g["concept"] = r.concept

    items = []
    for key in order:
        g = groups[key]
        # 代表问法取「出现最多的那个原始问法」，而不是第一条：
        # 首条往往是残缺的短句，报告要能直接拿去补库，用最完整的说法更有用。
        best = g["question"]
        if g["variants"]:
            best = max(g["variants"], key=lambda v: (g["variants"].count(v), len(v)))
        mode = max(g["modes"].items(), key=lambda kv: kv[1])[0] if g["modes"] else "unknown"
        items.append(
            {
                "question": best,
                "count": g["count"],
                "first_at": g["first_at"].isoformat() if g["first_at"] else "",
                "first_at_human": _local(g["first_at"]),
                "last_at_human": _local(g["last_at"]),
                "variants": g["variants"][:6],
                "nicknames": g["nicknames"][:6],
                "mode": mode,
                "mode_label": MODE_LABELS.get(mode, mode),
                "modes": g["modes"],
                "concept": g["concept"],
                "spoke": g["spoke"],
            }
        )
    # 出现次数多的排前面；同频次按首次出现时间，早的先看
    items.sort(key=lambda it: (-it["count"], it["first_at"]))

    by_mode: dict[str, int] = {}
    for r in rows:
        by_mode[r.mode] = by_mode.get(r.mode, 0) + 1

    return {
        "session": {
            "id": session_id,
            "exists": True,
            "task_id": sess.task_id,
            "started_at": sess.started_at.isoformat() if sess.started_at else "",
            "started_at_human": _local(sess.started_at),
            "ended_at_human": _local(sess.ended_at),
            "ended_at": sess.ended_at.isoformat() if sess.ended_at else "",
            "end_reason": sess.end_reason,
            "open": sess.ended_at is None,
            "report_path": sess.report_path,
        },
        "totals": {
            "occurrences": len(rows),
            "questions": len(items),
            "spoke": sum(1 for r in rows if r.spoke),
            "silent": sum(1 for r in rows if not r.spoke),
        },
        "by_mode": [
            {"mode": m, "label": MODE_LABELS.get(m, m), "occurrences": n}
            for m, n in sorted(by_mode.items(), key=lambda kv: -kv[1])
        ],
        "items": items,
    }


# ------------------------------------------------------------------ 报告

def render_markdown(report: dict) -> str:
    """把聚合结果写成一份能直接照着补话术库的 Markdown。"""
    sess = report.get("session") or {}
    totals = report.get("totals") or {}
    items = report.get("items") or []
    lines: list[str] = []
    lines.append(f"# 未答问题汇总 · 场次 {sess.get('id', '-')}")
    lines.append("")
    if not sess.get("exists", True):
        lines.append("> 场次记录不存在（可能已被删除）。")
        return "\n".join(lines) + "\n"
    lines.append(f"- 直播任务：#{sess.get('task_id', '-')}")
    lines.append(f"- 开始时间：{sess.get('started_at_human', '-')}")
    end = sess.get("ended_at_human", "-")
    lines.append(f"- 结束时间：{'进行中（本报告为实时快照）' if sess.get('open') else end}")
    if sess.get("end_reason"):
        lines.append(f"- 结束原因：{sess.get('end_reason')}")
    lines.append(
        f"- 未答问题：{totals.get('questions', 0)} 种 / 共 {totals.get('occurrences', 0)} 次"
        f"（其中 {totals.get('silent', 0)} 次被频控拦下、一个字没播）"
    )
    lines.append("")
    lines.append(
        "> 口径：未命中话术库、最终只能用兜底话术收场的问题，算没回答出来。"
        "命中话术库、用检索事实作答、真实大模型生成了答案的都不计入。"
    )
    lines.append("")

    by_mode = report.get("by_mode") or []
    if by_mode:
        lines.append("## 未答原因分布")
        lines.append("")
        lines.append("| 原因 | 次数 |")
        lines.append("| --- | --- |")
        for m in by_mode:
            lines.append(f"| {m.get('label', m.get('mode'))} | {m.get('occurrences', 0)} |")
        lines.append("")

    lines.append("## 待补库清单")
    lines.append("")
    if not items:
        lines.append("这场没有未答问题。")
        return "\n".join(lines) + "\n"
    lines.append("| # | 出现次数 | 首次出现 | 建议关键词 | 原始问法 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for i, it in enumerate(items, 1):
        q = str(it.get("question") or "").replace("|", "\\|")
        kw = str(it.get("concept") or "").replace("|", "\\|") or "—"
        lines.append(f"| {i} | {it.get('count', 0)} | {it.get('first_at_human', '-')} | {kw} | {q} |")
    lines.append("")

    lines.append("## 逐条明细")
    lines.append("")
    for i, it in enumerate(items, 1):
        lines.append(f"### {i}. {it.get('question', '')}")
        lines.append("")
        lines.append(f"- 出现次数：{it.get('count', 0)}")
        lines.append(f"- 首次出现：{it.get('first_at_human', '-')}")
        lines.append(f"- 最近一次：{it.get('last_at_human', '-')}")
        lines.append(f"- 未答原因：{it.get('mode_label', it.get('mode'))}")
        if it.get("concept"):
            lines.append(f"- 建议关键词：`{it['concept']}`")
        variants = [v for v in (it.get("variants") or []) if v != it.get("question")]
        if variants:
            lines.append("- 其他问法：" + " / ".join(f"「{v}」" for v in variants))
        nicks = it.get("nicknames") or []
        if nicks:
            lines.append("- 提问观众：" + "、".join(nicks))
        lines.append("")
    return "\n".join(lines) + "\n"


def report_dir() -> Path:
    """报告落盘位置：数据目录下的 reports/unanswered，随数据目录一起迁移与备份。"""
    from ..core.config import get_settings

    p = get_settings().data_dir / "reports" / "unanswered"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_report(report: dict, session_id: int | None = None) -> Path:
    """写一份报告并把它记到场次上，返回文件路径。"""
    sess = report.get("session") or {}
    sid = int(session_id or sess.get("id") or 0)
    started = str(sess.get("started_at") or "")[:19].replace(":", "").replace("-", "")
    task_id = sess.get("task_id", 0)
    name = f"{started or 'unknown'}-task{task_id}-s{sid}.md"
    path = report_dir() / name
    path.write_text(render_markdown(report), encoding="utf-8")
    if sid:
        try:
            with Session(engine) as s:
                row = s.get(LiveSession, sid)
                if row:
                    row.report_path = str(path)
                    s.add(row)
                    s.commit()
        except Exception:  # noqa: BLE001
            log.warning("回写报告路径失败 session=%s", sid, exc_info=True)
    return path


def list_sessions(task_id: int, limit: int = 30) -> list[dict]:
    """列出任务的场次，新的在前。界面按它选「看哪一场」。"""
    with Session(engine) as s:
        rows = s.exec(
            select(LiveSession)
            .where(LiveSession.task_id == task_id)
            .order_by(LiveSession.id.desc())  # type: ignore[union-attr]
            .limit(limit)
        ).all()
        counts: dict[int, int] = {}
        if rows:
            ids = [int(r.id or 0) for r in rows]
            qs = s.exec(
                select(UnansweredQuestion).where(UnansweredQuestion.session_id.in_(ids))  # type: ignore[union-attr]
            ).all()
            for q in qs:
                counts[q.session_id] = counts.get(q.session_id, 0) + 1
    out = []
    for r in rows:
        out.append(
            {
                "id": int(r.id or 0),
                "task_id": r.task_id,
                "started_at": r.started_at.isoformat() if r.started_at else "",
                "started_at_human": _local(r.started_at),
                "ended_at_human": _local(r.ended_at),
                "open": r.ended_at is None,
                "end_reason": r.end_reason,
                "unanswered_occurrences": counts.get(int(r.id or 0), 0),
                "report_path": r.report_path,
            }
        )
    return out


__all__ = [
    "MODE_LABELS",
    "normalize",
    "start_session",
    "end_session",
    "open_session",
    "record",
    "collect",
    "render_markdown",
    "save_report",
    "list_sessions",
    "report_dir",
]
