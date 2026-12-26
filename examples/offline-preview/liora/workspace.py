"""Offline, in-memory harness for Liora's explicit room scoping and factual-answer rules."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from threading import RLock
import unicodedata

from .grounded_claims import dated_claim_is_possible, parse_claim, understand
from .room_scope import script_rooms
from .sentence_split import split_sentences

ROOMS = {1: "示例房间 A", 2: "示例房间 B"}
ABSTAIN = "当前话术库里没有核实过这个答案。"


def short(value, limit=500):
    if not isinstance(value, str):
        raise ValueError("请输入文字。")
    value = value.strip()
    if not value or len(value) > limit or any(ord(c) < 32 and c not in "\n\r\t" for c in value):
        raise ValueError(f"请输入 1 到 {limit} 个字。")
    return value


def room_key(value):
    if type(value) is not int or value not in ROOMS:
        raise ValueError("请选择本地示例房间。")
    return value


def flag(value):
    if type(value) is not bool:
        raise ValueError("请选择是或否。")
    return value


def question_key(value):
    return re.sub(r"[\s？?。！!.,，]", "", unicodedata.normalize("NFKC", value)).casefold()


@dataclass(frozen=True)
class Selection:
    room_id: int
    schedule_config: dict


class Workspace:
    def __init__(self):
        self.lock = RLock()
        self.scripts = []
        self.faqs = []

    def _scope(self, room, shared):
        return script_rooms(Selection(room_key(room), {
            "_playback_library": {"room_id": room, "include_shared": flag(shared)}
        }))

    def add_script(self, room, shared, body):
        room_key(room)
        owner = None if flag(shared) else room
        value = short(body)
        with self.lock:
            if len(self.scripts) >= 100:
                raise ValueError("本次预演最多 100 条话术。")
            self.scripts.append((owner, value))
        return {"saved": True}

    def add_faq(self, room, shared, question, answer, reviewed):
        room_key(room)
        owner = None if flag(shared) else room
        if not flag(reviewed):
            raise ValueError("请先核实答案；草稿不会自动进入问答库。")
        q, a = short(question, 180), short(answer)
        if not question_key(q):
            raise ValueError("请填写完整的问题。")
        with self.lock:
            if len(self.faqs) >= 100:
                raise ValueError("本次预演最多 100 条问答。")
            self.faqs.append((owner, q, a))
        return {"saved": True}

    def state(self, room, shared):
        allowed = self._scope(room, shared)
        with self.lock:
            return {
                "scripts": [text for owner, text in self.scripts if owner in allowed],
                "faq_count": sum(1 for owner, _, _ in self.faqs if owner in allowed),
                "mode": "offline",
            }

    def ask(self, room, shared, question):
        allowed = self._scope(room, shared)
        question = short(question, 180)
        lookup = question_key(question)
        slots, safe = understand(question, "")
        supported = safe and len(slots) == 1 and slots[0].facet and not slots[0].negative
        with self.lock:
            rows = list(self.faqs)
        # Narrow room first. More than one different approved answer = conflict, not a guess.
        for owner in (room, None):
            if owner not in allowed:
                continue
            group = [(q, a) for k, q, a in rows if k == owner]
            exact = {a for q, a in group if question_key(q) == lookup}
            if exact:
                if len(exact) == 1:
                    return {"answered": True, "answer": exact.pop(), "route": "approved_exact"}
                return {"answered": False, "answer": "已核实记录之间有冲突，请先核对。", "route": "conflict"}
            if supported:
                candidates = set()
                ask = slots[0]
                for q, a in group:
                    verified_slots, privacy_ok = understand(q, "")
                    if not privacy_ok or len(verified_slots) != 1 or verified_slots[0] != ask:
                        continue
                    claim = parse_claim(ask.facet, a)
                    if claim is not None and claim.scope == ask.scope and dated_claim_is_possible(claim, date.today()):
                        candidates.add(a)
                if len(candidates) == 1:
                    return {"answered": True, "answer": candidates.pop(), "route": "approved_typed"}
                if candidates:
                    return {"answered": False, "answer": "已核实记录之间有冲突，请先核对。", "route": "conflict"}
        return {"answered": False, "answer": ABSTAIN, "route": "abstain"}

    @staticmethod
    def rehearsal(body):
        return {"sentences": list(split_sentences(short(body))), "sound": "none"}
