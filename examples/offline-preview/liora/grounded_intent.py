"""Constrained semantic confirmation for colloquial hotel questions.

Do not redact with a denylist then send the residue. Consume the entire question
locally and expose only closed concept IDs. A model vote is not evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import secrets

from . import grounded_claims as gc


@dataclass(frozen=True)
class Frame:
    topic: str
    request: str
    scope: str

    @property
    def witnessed_facet(self):
        return {
            ("start_trading", "historical_date"): "opening",
            ("property_refit", "historical_date"): "renovation",
            ("vehicle_parking", "fee_policy"): "parking",
            ("morning_meal", "fee_policy"): "breakfast",
            ("admission_ticket", "fee_policy"): "ticket",
            ("accompanying_pet", "stay_permission"): "pets",
        }[self.topic, self.request]


# A property opening is not today's shop hours, reopening, trial opening, an
# anniversary/duration or a guess about a different branch. Generic "接客" alone
# is deliberately not an alias for the first formal opening.
_TOPICS = {
    "start_trading": ("开业", "开张", "正式开业", "正式开张", "头一次正式营业", "首次正式营业", "正式开门营业", "首次开门营业", "第一次正式开门营业"),
    "property_refit": ("装修", "翻新", "装潢", "重新装潢", "重新装饰装修", "重新翻修", "重新做装修"),
    "vehicle_parking": ("停车", "停个车", "停放车辆", "停放私家车", "把车停在店里"),
    "morning_meal": ("早餐", "吃早饭", "吃早餐", "吃顿早饭", "吃一顿早饭"),
    "admission_ticket": ("门票", "入园门票", "景区门票", "进园的门票"),
    "accompanying_pet": ("带着宠物入住", "带宠物来住", "带宠物住店"),
}
_REQUESTS = {
    "historical_date": ("哪年", "哪一年", "几几年", "啥年份", "啥时候", "哪个年份", "什么时候"),
    "fee_policy": ("得花钱", "得付钱", "咋收费", "怎么计费", "要掏钱", "要另收费", "要另外收费", "怎么收钱", "收多少", "要花多少钱", "要付多少钱"),
    "stay_permission": ("行不行", "行吗", "可以吗", "行么"),
}
_SCOPES = {"guest": ("作为住客", "住店的话", "住店的人", "住酒店的客人"),
           "weekend": ("周末", "周六周日"), "weekday": ("工作日",)}
_SCOPE = {p: k for k, v in _SCOPES.items() for p in v}
def _alts(phrases):
    return "(?:" + "|".join(re.escape(x) for x in sorted(phrases, key=len, reverse=True)) + ")"


def _forms():
    forms = []
    for topic, request in (("start_trading", "historical_date"), ("property_refit", "historical_date"),
                           ("vehicle_parking", "fee_policy"), ("morning_meal", "fee_policy"),
                           ("admission_ticket", "fee_policy"), ("accompanying_pet", "stay_permission")):
        t, q = _alts(_TOPICS[topic]), _alts(_REQUESTS[request])
        if request == "historical_date":
            forms.append((topic, request, re.compile(rf"(?:是)?{q}(?:才)?{t}(?:的)?|{t}(?:的时间)?(?:是|在)?{q}")))
        elif request == "fee_policy":
            forms.append((topic, request, re.compile(rf"{t}(?:的话)?{q}")))
        else:
            forms.append((topic, request, re.compile(rf"{t}{q}")))
    return tuple(forms)


_FORMS = _forms()
_SCOPED = re.compile(r"^(" + _alts(_SCOPE) + r")")
_HOTEL = re.compile(r"^(?:你们这家酒店|这家酒店|你们酒店|咱们酒店|这家民宿|本店|酒店|这个景区)")
_INTRO = re.compile(r"^(?:麻烦问一下|请问一下|想问一下|我想问一下|想打听一下|想了解一下|想知道|请问|问一下)")
_END = re.compile(r"(?:的吗|的嘛|吗|呀|呢|啊|嘛|么)?[?？]?$")


def frame_for(raw, entity):
    """Match one complete independent speech act, otherwise abstain on all of it."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 100 or gc._PRIVACY.search(raw):
        return None
    s = _INTRO.sub("", gc.clean(raw), count=1)
    # A room name is consumed ONLY as an exact leading subject, never as a
    # replacement inside a foreign entity, private detail or second question.
    if entity and s.startswith(entity):
        s = s[len(entity):]
    else:
        s = _HOTEL.sub("", s, count=1)
    m = _SCOPED.match(s)
    scope = _SCOPE[m[1]] if m else ""
    if m:
        s = s[m.end():].removeprefix(",")
    # Keep the original particle too (e.g. "可以吗" is a permission request).
    bodies = {s.removesuffix("?"), _END.sub("", s, count=1)}
    for topic, request, matcher in _FORMS:
        if any(matcher.fullmatch(body) for body in bodies):
            if topic == "start_trading" and "正式开门营业" in s and not any(
                    mark in s for mark in ("年", "首次", "第一次", "头一次")):
                return None  # "啥时候开门营业" may mean today's hours, not historic opening.
            if scope and request == "historical_date":
                return None
            return Frame(topic, request, scope)
    return None


def peers(frame):
    return {
        "historical_date": ("opening", "renovation"),
        "fee_policy": ("breakfast", "parking", "ticket"),
        "stay_permission": ("pets",),
    }[frame.request]


def packet(frame, eligible):
    return {"id": secrets.token_hex(8), "topic": frame.topic, "request": frame.request,
            "stated_scope": frame.scope, "allowed_facets": list(eligible)}


def accept(proposal, sent, frame):
    """Exact request correlation, one attested slot, no inference of qualifiers."""
    if (not isinstance(proposal, dict) or set(proposal) != {"id", "facet", "scope"}
            or proposal["id"] != sent["id"] or proposal["scope"] != frame.scope
            or proposal["facet"] not in sent["allowed_facets"] or proposal["facet"] != frame.witnessed_facet):
        return None
    return gc.Ask(frame.witnessed_facet, frame.scope)
