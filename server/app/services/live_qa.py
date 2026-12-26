"""按场次隔离的直播答疑。商品资料只取自本房间已启用的关键词话术。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..models import Script


def viewer(event: dict) -> str:
    meta = event.get("meta") or {}
    uid = str(meta.get("uid") or "").strip()
    if not uid or uid == "0":
        return ""
    return f"{meta.get('source') or 'manual'}:{uid}"


def product(sc: Script) -> str:
    return next((k[3:].strip() for k in getattr(sc, "keywords", None) or [] if k.startswith("商品=")), "")


def _plain(text: str) -> str:
    text = re.sub(r"[\s？?，,。！!]", "", text)
    return re.sub(r"^(?:请问|想问一下|问下|那)?(?:这个|这款|它)?", "", text).rstrip("啊呀呢")


@dataclass
class Conversation:
    session: int = -1
    # 只留最近一次成功答疑的时刻、商品名，不存原始用户问题。
    recent: dict[str, tuple[float, str]] = field(default_factory=dict)
    merged: int = 0
    product_hits: int = 0

    def enter(self, session: int) -> None:
        if self.session != session:
            self.recent.clear()
            self.session = session
            self.merged = self.product_hits = 0

    def remember(self, uid: str, now: float, name: str = "") -> None:
        if not uid:
            return
        self.recent.pop(uid, None)
        if len(self.recent) >= 256:
            self.recent.pop(next(iter(self.recent)))
        self.recent[uid] = (now, name)

    def priority(self, uid: str, text: str, now: float, age: float = 0) -> int:
        # 冷却只调序，不吞掉追问。等待 12 秒后优先，队列内同分仍按到达顺序。
        if age >= 12:
            return -10
        last = self.recent.get(uid)
        cooling = last and now - last[0] < 8
        buying = any(k in text for k in ("怎么订", "怎么买", "怎么拍", "怎么下单", "在哪买", "怎么预约"))
        return (3 if cooling else 0) - int(buying) - int(age // 4)

    def lookup(self, scripts: list[Script], text: str, uid: str, now: float) -> tuple[str, Script | None]:
        names = {product(sc) for sc in scripts} - {""}
        hits = {name for name in names if name in text}
        # “大床房”和“豪华大床房”有重叠时，去掉已被更长名称包含的部分。
        hits = {n for n in hits if not any(n != other and n in other for other in hits)}
        if len(hits) > 1:
            return "", None
        if hits:
            name = next(iter(hits))
            question = _plain(text.replace(name, "", 1))
        else:
            last = self.recent.get(uid)
            if not last or now - last[0] >= 60 or last[1] not in names:
                return "", None
            name = last[1]
            question = _plain(text)
        for sc in scripts:
            if product(sc) == name and question and any(
                question == _plain(k) for k in sc.keywords if not k.startswith("商品=")
            ):
                return name, sc
        return "", None


# 仅让模型在无显式限定的短问里判同义。日期、地区、数量、否定及复合条件不宜合并。
_SPECIFIC = re.compile(
    r"[\d零一二三四五六七八九十两百千万年月日号周天晚省市区县镇村路街店房款色码斤元折]"
    r"|今天|明天|昨天|不|没|和|或者|还是|[，,；;@{}<>]"
)


def merge_candidate(text: str) -> bool:
    return 3 <= len(text) <= 24 and not _SPECIFIC.search(text)


def duplicate_indices(questions: list[str], representatives: object) -> set[int]:
    """只接受指回自身或更早原句的完整映射。歧义或越界时全批保留。"""
    if not isinstance(representatives, list) or len(representatives) != len(questions):
        return set()
    duplicates = set()
    for i, j in enumerate(representatives):
        if type(j) is not int or not 0 <= j <= i or representatives[j] != j:
            return set()
        if j != i:
            duplicates.add(i)
    return duplicates
