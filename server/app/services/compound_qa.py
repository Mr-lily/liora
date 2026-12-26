"""Bounded local hotel FAQ composition: never guess a missing second answer."""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import live_qa


@dataclass(frozen=True)
class Slot:
    label: str
    ask: re.Pattern
    subject: re.Pattern
    claim: re.Pattern
    answer: re.Pattern


def _slot(label, ask, subject, claim, answer):
    return Slot(label, *(re.compile(s) for s in (ask, subject, claim, answer)))


_PARK = r"停车(?:场|位)?"
_FEE = r"(?:免费(?:吗|不免费)?|(?:是|要|是否|是不是|需要|需不需要)?收费(?:吗)?|收费吗|要钱吗|多少钱|是不是免费的?|是否免费)"
_GUEST = r"(?:(?:本店|酒店|本酒店)?(?:住店客人|住店旅客|入住客人|住客|客人)|本店|酒店|本酒店)?"
_MONEY = r"(?:免费|不收费|收费|不免费|收费(?:为|是)?[0-9一二三四五六七八九十百两]+元(?:每(?:天|小时|次))?)"
_N = r"[1-9一二三四五六七八九十两][0-9十]?"
_END = r"(?:的|呢|啊|呀|的呢)?"
_SLOTS = (
    _slot("停车收费", _PARK + _FEE, _PARK, r"免费|收费|要钱|元|块|价格|金额",
          _GUEST + r"(?:(?:可|可以)?免费停车|停车" + _MONEY + r")"),
    _slot("早餐收费", r"早餐" + _FEE, r"早餐|早饭", r"免费|收费|要钱|元|块|价格|金额",
          _GUEST + r"(?:早餐" + _MONEY + r"|(?:可|可以)?免费(?:享用|提供)早餐)"),
    _slot("早餐人数", r"早餐(?:可以|可供|有|能供|供|是|最多)?(?:几|多少)(?:个|位)?人(?:用|吃|享用|使用|份)?",
          r"早餐|早饭", r"人|位|份|双早|单早",
          _GUEST + r"(?:早餐(?:可供|供|限|包含|最多供)" + _N + r"(?:位|个)?人(?:享用|用餐|使用)?|"
          + _N + r"(?:位|个)?人(?:可|可以)享用早餐)"),
    _slot("携带宠物", r"(?:宠物(?:能|能不能|可以|可不可以|允许)(?:带入|携带|带|入住)(?:吗)?|"
          r"(?:能否|能不能|可不可以|可以|能)(?:带|携带)宠物(?:入住)?(?:吗)?)",
          r"宠物", r"带|允许|接待|入[住内]|进入|谢绝",
          r"(?:本店|本酒店|酒店|本民宿)?(?:(?:允许|不允许|可以|不能|禁止|不可)(?:携带|带)宠物(?:入住|入内)?|"
          r"宠物(?:可以|不能|不可|允许|不允许)(?:入住|入内)|谢绝(?:携带)?宠物(?:入住|入内)?)"),
    _slot("酒店开业时间", r"(?:这家)?(?:酒店|本店)?(?:是)?(?:什么时候|哪年|哪一年|何时)开业(?:的)?|(?:酒店)?开业(?:时间|日期)",
          r"开业", r"年|月|开业时间", r"(?:本店|酒店|本酒店)?(?:于|在)?(?:19|20)[0-9]{2}年(?:[0-9]{1,2}月)?(?:正式)?开业"),
    _slot("酒店装修时间", r"(?:这家)?(?:酒店|本店)?(?:是)?(?:什么时候|哪年|哪一年|何时)装修(?:的)?|(?:酒店)?装修(?:时间|日期)",
          r"装修", r"年|月|装修时间", r"(?:本店|酒店|本酒店)?(?:于|在)?(?:19|20)[0-9]{2}年(?:[0-9]{1,2}月)?(?:重新)?装修"),
    _slot("地铁站距离", r"(?:酒店)?离(?:最近的?)?地铁(?:站)?(?:有)?多远",
          r"地铁", r"米|公里|分钟|距离", r"(?:酒店|本店)?(?:距|距离|离)(?:最近的?)?地铁站(?:约|大约)?[0-9]+(?:米|公里)"),
)

_SPLIT = re.compile(r"[，,、。；;？?！!]+|(?:另外|还有个问题)")
_LEAD = re.compile(r"^(?:(?:请问|想问一下|我想知道|再问一下|还有|另外|以及|还有就是)(?:一下)?)+")
_AMBIGUOUS_SCOPE = re.compile(r"套餐|年卡|房型|周末|平日|周[一二三四五六日天]|节假日|如果|仅限|只有|除非|还是|另一家|隔壁|[0-9０-９]|儿童|带娃")


@dataclass(frozen=True)
class Request:
    parts: tuple[tuple[Slot, str], ...]
    unresolved: bool = False
    other_asks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Reply:
    text: str
    status: str
    missing: tuple[str, ...]


def request(text: str) -> Request | None:
    # Only intercept clean, independently phrased questions. Never cut a condition
    # away from its claim, nor treat two phrasings of the same question as two facts.
    raw = (text or "").strip()
    if len(raw) > 240:
        return None
    clauses = [s.strip() for s in _SPLIT.split(raw) if s.strip()]
    if len(clauses) < 2:
        return None
    parts = []
    unclear = False
    other_asks = False
    active = set()
    any_distinct_subject = set()
    for clause in clauses:
        clause = _LEAD.sub("", clause).strip()
        if not clause:
            continue
        matched = [s for s in _SLOTS if re.fullmatch(s.ask.pattern + _END, clause)]
        any_distinct_subject.update(s.subject.pattern for s in _SLOTS if s.subject.search(clause))
        if len(matched) != 1:
            # An explicitly independent extra question should not disappear just
            # because its subject (e.g. charging piles) is outside our catalog.
            if re.search(r"吗|多少钱|多少|几人|几点|哪[里年天]|能不能|何时|怎么样|在哪", clause):
                other_asks = True
            unclear = True
            continue
        slot = matched[0]
        if slot.label not in active:
            active.add(slot.label)
            parts.append((slot, clause))
    if len(parts) < 2 and not (parts and unclear and (len(any_distinct_subject) > 1 or other_asks)):
        return None
    unresolved = (unclear and not other_asks) or len(clauses) > 4 or bool(_AMBIGUOUS_SCOPE.search(raw))
    return Request(tuple(parts), unresolved, ("另一项",) if other_asks else ())


def resolve(req: Request, scripts, room_id, user_id) -> Reply:
    # Only a static enabled room-specific FAQ for the same account may supply a
    # clause. No templates, narrator copy, global pool, web or free generation.
    if req.unresolved:
        return Reply("这几个问题的适用条件还没有核实，我先不报未经确认的信息。", "unknown", ("适用条件",))
    pool = [s for s in scripts if room_id is not None and getattr(s, "room_id", None) == room_id
            and getattr(s, "user_id", None) == user_id and getattr(s, "enabled", True)
            and s.trigger == "keyword" and not live_qa.product(s)]
    answers, missing = [], []
    for slot, clause in req.parts:
        candidates = set()
        ambiguous = False
        for sc in pool:
            body = (sc.text or "").strip()
            literal = body.rstrip("。.!！").strip()
            if not slot.subject.search(body) or not slot.claim.search(body):
                continue
            if not any(k and (k in clause or slot.subject.fullmatch(k)) for k in (sc.keywords or [])):
                continue
            if not slot.answer.fullmatch(literal):
                # Related but qualified, unclear, conflicting or dynamic material
                # cannot substantiate an unconditional answer. Do not shorten it.
                ambiguous = True
            else:
                candidates.add(literal)
        if len(candidates) == 1 and not ambiguous:
            answers.append(next(iter(candidates)) + "。")
        else:
            missing.append(slot.label)
    has_fact = bool(answers)
    missing.extend(req.other_asks)
    if missing:
        answers.append("、".join(missing) + "我还没有核实。")
    status = "unknown" if not has_fact else ("partial" if missing else "complete")
    return Reply("".join(answers), status, tuple(missing))
