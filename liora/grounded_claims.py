"""Auditable slice of hotel Q&A. A sentence must round-trip to ONE typed claim.

This deliberately does not try to fact-check arbitrary sales prose. An unfamiliar
question, clause or condition is never simplified into a known unconditional one.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date


LABELS = {"opening": "开业时间", "renovation": "装修时间", "parking": "停车收费",
          "breakfast": "早餐收费", "pets": "携带宠物", "ticket": "门票价格",
          "checkin": "最早入住时间", "checkout": "退房截止时间"}
PUBLIC = {"opening", "renovation"}  # a booking, inventory or price is never a public lookup
_HEAD = r"(?:这家酒店|这家店|这家|本酒店|本店|我们酒店|咱们酒店|酒店|这里|民宿|景区)?"
_OPEN = r"(?:正式)?(?:开业|开张)"
_RENO = r"(?:重新|完成)?(?:装修|翻新)"
_DISTANCE = r"(?:(?:是)?(?:什么时候|何时|哪一年|哪年|几几年)|(?:是)?哪天)"
_ASK_TIME = lambda noun: rf"(?:{_DISTANCE}{noun}(?:的)?|{noun}(?:的)?(?:时间|日期)(?:(?:是)?(?:什么时候|哪年|哪天))?)"
_ASK_FEE = r"(?:是不是免费(?:的)?|不是免费(?:的)?|免不免费|免费不免费|是否免费|免费|收费不收费|收不收费|要不要钱|收费|多少钱|怎么收费|价格是多少|价格)"
QUESTIONS = {
    "opening": _ASK_TIME(_OPEN), "renovation": _ASK_TIME(_RENO),
    # Local policies only. In particular these are NOT permission for a specific arrival/late stay.
    "checkin": r"(?:(?:最早)?(?:几点|什么时候)(?:可以|能|开始)?(?:办理)?入住|(?:办理)?入住时间(?:是)?(?:几点)?)",
    "checkout": r"(?:(?:最晚|最迟)?(?:几点|什么时候)(?:必须|要|需)?(?:办理)?退房|(?:办理)?退房时间(?:是)?(?:几点)?)",
    "parking": r"(?:停车场?|车位)" + _ASK_FEE, "breakfast": r"(?:早餐|早饭)" + _ASK_FEE,
    "ticket": r"门票" + _ASK_FEE,
    "pets": r"(?:(?:能不能|可不可以|可以|能否|能|不能|是不是不能)(?:带|携带)宠物(?:入住|入内)?|宠物(?:能带|可带|可以入住|能入住))",
}
_SCOPES = (
    ("only_guest", r"仅限住店客人|仅限住客|只有住店客人|只有住客"),
    ("guest", r"住店客人|入住客人|住客|住店的话"), ("weekend", r"周末|周六日"),
    ("weekday", r"工作日"), ("weekday_only", r"仅限工作日|只限工作日"),
)
_POS = {name: re.compile(pattern) for name, pattern in _SCOPES}
_DATE = r"(?P<date>(?:19|20)\d{2}年(?:\d{1,2}月(?:\d{1,2}[日号])?)?)"
_UNIT = r"(?P<unit>每晚|每次|每天|每人|每位|每小时|每份|每张|/晚|/次|/天|/人|/小时|/份|/张)?"
_FEE = r"(?:(?P<free>免费|不收费|不用付费|不要钱|不用付钱)|(?P<charged>不免费|需收费|需要付费|要收费|收费)|(?:收费是|收费为|收费|是|要|收|为|是按)?(?P<money>(?:0|[1-9]\d{0,5})(?:\.\d{1,2})?)(?:元|块钱|块)" + _UNIT + ")"
_NOUN = {"parking": "停车", "breakfast": "(?:早餐|早饭)", "ticket": "门票"}
_PRIVACY = re.compile(r"\d{6,}|订单|手机号|微信|身份证|电话|编号|@|https?://|住址|合同|库存|订房号|邮箱")
_CROSS = re.compile(r"隔壁|其他店|别家|对面|另一个|另一家|(?:[\u4e00-\u9fff]{2,16})(?:酒店|民宿|宾馆|景区|客栈)")


def clean(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


@dataclass(frozen=True)
class Ask:
    facet: str
    scope: str = ""
    negative: bool = False


def _take_scope(s):
    for code, pattern in _POS.items():
        if m := pattern.match(s):
            return code, s[m.end():].lstrip("，,")
    return "", s


def understand(raw, entity):
    """Return ordered slots; missing clauses remain visible. No raw text leaves here."""
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 180:
        return [Ask("")], False
    text = clean(raw)
    # Remove only the *exact* approved entity for the active room (not arbitrary names).
    if entity:
        # Only the room as a leading subject; an exact name embedded in a
        # distractor, another place or a condition cannot be erased into a match.
        text = re.sub(r"^((?:请问一下|请问|想问一下|问一下|我想知道)?)" + re.escape(entity), r"\1", text, count=1)
    check = re.sub(r"(?:请问一下|请问|想问一下|问一下|我想知道)", "", text)
    check = re.sub(r"这家酒店|本酒店|你们酒店|咱们酒店|这个景区", "", check)
    if _CROSS.search(check):
        return [Ask("")], False
    public_ok = not _PRIVACY.search(raw)
    out = []
    for part in filter(None, re.split(r"[，,、。;；!?！？]+|另外|以及", text)):
        part = re.sub(r"^(?:请问一下|请问|问一下|想问一下|我想知道)", "", part)
        part = re.sub(r"(?:吗|呢|呀|啊)$", "", part)
        part = re.sub("^" + _HEAD, "", part)
        scope, part = _take_scope(part)
        part = re.sub("^" + _HEAD, "", part)
        matches = [facet for facet, rule in QUESTIONS.items() if re.fullmatch(rule, part)]
        if not matches and (scope or re.search(r"如果|假如|除非|除了|仅限|除外|不是住客|非住客|这个套餐|这个房型|这个情况",part)):
            # The other clause may depend on this condition; do not answer it as
            # an independent unconditional question after splitting on punctuation.
            return [Ask("")], False
        ask = Ask(matches[0] if len(matches) == 1 else "", scope, "不" in part)
        if ask not in out:
            out.append(ask)
    return out[:4] if 0 < len(out) <= 4 else [Ask("")], public_ok


@dataclass(frozen=True)
class Claim:
    facet: str
    value: str
    unit: str = ""
    scope: str = ""


def parse_claim(facet, text, entity=""):
    """A closed grammar: no trailing perks, modifiers, second claims or unknown nouns."""
    t = clean(text).strip("。.!！")
    if entity and t.startswith(entity):
        t = t[len(entity):]
    t = re.sub("^" + _HEAD, "", t)
    scope, t = _take_scope(t)
    if facet in PUBLIC:
        pred = _OPEN if facet == "opening" else _RENO
        m = re.fullmatch(rf"(?:是|于|在|是在)?{_DATE}{pred}(?:的|了)?", t)
        if not m:
            m = re.fullmatch(rf"{pred}(?:的)?(?:时间|日期|那年)?(?:是|在|为){_DATE}", t)
        if m:
            v = m["date"].replace("号", "日")
            nums = list(map(int, re.findall(r"\d+", v)))
            try:
                date(*(nums + [1, 1])[:3])
            except ValueError:
                return None
            return Claim(facet, v, scope=scope)
    if facet in ("checkin", "checkout"):
        # Preserve the clock AND its original boundary ("起" is not "之后";
        # "前" is not an inclusive deadline). Do not parse bare times, dates,
        # relative promises, earliest-departure or late/early exceptions.
        clock = r"(?P<clock>(?:[01]?[0-9]|2[0-3]):[0-5][0-9])"
        noun = "入住" if facet == "checkin" else "退房"
        bounds = ("起|之后|后") if facet == "checkin" else ("之前|前")
        first = re.fullmatch(rf"(?:办理)?{noun}(?:时间)?(?:为|是|自)?{clock}(?P<bound>{bounds})", t)
        second = (re.fullmatch(rf"(?:从|自)?{clock}(?P<bound>{bounds})(?:即可|可以|可)(?:办理)?入住", t)
                  if facet == "checkin" else
                  re.fullmatch(rf"(?:请在|必须在|需在|须在){clock}(?P<bound>{bounds})(?:办理)?退房", t))
        # Also accept a strictly equivalent starting/latest clock, never translate
        # 12:00前 into 最晚12:00. No clause with a new condition is consumed.
        direction = "最早" if facet == "checkin" else "(?:最迟|最晚)"
        modal = r"(?:可在|可|在)?" if facet == "checkin" else r"(?:须在|在)?"
        third = re.fullmatch(rf"(?P<bound>{direction}){modal}{clock}(?:办理)?{noun}", t)
        m = first or second or third
        if m:
            hr, minute = m["clock"].split(":")
            unit = {"之后":"后", "之前":"前", "最早":"起", "最晚":"最迟"}.get(m["bound"], m["bound"])
            return Claim(facet, f"{int(hr):02d}:{minute}", unit, scope)
        return None
    if facet in _NOUN:
        m = re.fullmatch(_NOUN[facet] + r"(?:的话|是)?"+_FEE, t)
        if not m:
            if re.fullmatch(r"(?:可|可以)?免费(?:享用|提供|使用)?" + _NOUN[facet], t):
                return Claim(facet, "免费", scope=scope)
            return None
        if m["free"] or m["charged"]:
            return Claim(facet, "免费" if m["free"] else "收费", scope=scope)
        unit = (m["unit"] or "").replace("/", "每").replace("每位", "每人")
        return Claim(facet, m["money"], "元"+unit, scope)
    if facet == "pets":
        m = re.fullmatch(r"(?P<pol>不能|禁止|不允许|不可以|不可|可以|允许|可)(?:携带|带)宠物(?:入住|入内)?", t)
        if m:
            return Claim(facet, "允许" if m["pol"] in {"可以","允许","可"} else "禁止", scope=scope)
    return None


def equivalent_rewrite(answer, raw, want):
    if not isinstance(answer, str) or not 2 <= len(answer) <= 70:
        return False
    # Do not allow a source with “only”, negation, or an extra clause to be
    # rebranded as a scoped unconditional claim: parse every output word.
    normal = lambda s: re.sub(r"[\s，,。.!！]", "", clean(s))
    a, b = normal(answer), normal(raw)
    if not b or b in a or a in b:
        return False
    return parse_claim(want.facet, answer) == want


def dated_claim_is_possible(claim, today):
    if claim.facet not in PUBLIC:
        return True
    nums = list(map(int, re.findall(r"\d+", claim.value)))
    return date(*(nums + [1, 1])[:3]) <= today
