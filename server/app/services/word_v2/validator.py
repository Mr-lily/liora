"""硬校验（V2 核心库，零模型）。

逐条把成稿里的数字、单位、限制、范围与事实对照：
- 数字必须能在出处事实或原文块里找到；找不到 → 阻断，不放宽。
- 条件/例外短语必须随主事实保留；被切掉 → 阻断。
- 事实处于冲突状态 → 阻断，待人工裁定。
- 规则无法判断语义等价（数字相等但属性/口径不同）→ 转人工，**不把数字相等当语义通过**。
- 校验不通过时不得为了变绿而放宽规则。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable

from .docx_reader import Block
from .facts import (ATTR_DATE, ATTR_LIMIT, ATTR_PRICE, ATTR_RIGHTS,
                    STATUS_CONFIRMED, Fact, extract_date_phrases)
from .rules import (STATUS_BLOCKED, STATUS_COMMITTABLE, STATUS_PENDING,
                    USAGE_FAQ, USAGE_INTERNAL, missing_conditions)

if TYPE_CHECKING:
    from .draft import DraftItem

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_PRIVACY_RE = re.compile(r"1[3-9]\d{9}|\d{17}[\dXx]")
# 价格口径：货币符号 + 数字（单位可省）、阿拉伯数字 + 中文货币单位、中文数字报价；
# 不把「3 天 2 晚」「两人」算价格
_MONEY_SYMBOL_RE = re.compile(r"[¥￥]\s*\d+(?:\.\d+)?")
_MONEY_UNIT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:元|块钱|块|圆)"
    r"|[零一二三四五六七八九十百千两]+\s*(?:元|块钱|块|圆)"
)
_MONEY_RE = re.compile(_MONEY_SYMBOL_RE.pattern + "|" + _MONEY_UNIT_RE.pattern)
# 价格上下文词：到手价 / 门市价 / 套餐价 / 售价 / 原价 / 优惠价 / 团购价 / 到手 / 只要 / 立减
_PRICE_CONTEXT_RE = re.compile(
    r"门市价|到手价|套餐价|售价|报价|原价|优惠价|团购价|到手|只要|立减|满减|优惠"
)
# 折扣主张：X 折 / 打 X 折 / 半价（阿拉伯或中文数字；一期不抽折扣事实，命中即需人工核对）
_DISCOUNT_RE = re.compile(r"半价|(?:打\s*)?(?:\d+(?:\.\d+)?|[零一二三四五六七八九十])\s*折")
# 中文数字报价（无货币单位）：价格上下文里的连续中文数字串，如「二九九」
_CN_NUMERAL_RE = re.compile(r"[零一二三四五六七八九十百千两]{2,4}")
# 价格语境下的裸数字（立减 50 / 满减 30，无货币单位）
_CONTEXT_BARE_NUMBER_RE = re.compile(r"(?:立减|满减|优惠|只要|到手)\s*\d+(?:\.\d+)?")
# 权益：赠送/免费/免单/门票/餐食/权益/携童/升级/收费等明确承诺；不把裸「餐」（餐厅/餐位）当成权益口径
_RIGHTS_RE = re.compile(
    r"赠送|免费|免单|免收|不收费|收费|包含|含|享|赠|门票|早餐|午餐|晚餐|宵夜|餐食|"
    r"自助餐|早中晚|权益|升级|可携|可带|能带|一名儿童|携童"
)
# 限制/例外：明确排除/加价/预约/至少/限购/准入年龄/陪同/人数/名额/不退不换；
# 不把裸「部分/无需」当成限制口径
_LIMIT_RE = re.compile(
    r"不含|除外|不可用|不可入住|不能入住|不能用|未满|禁止|谢绝|补差|预约|"
    r"至少|限购|每人限|仅限|不得|不许|须|需|陪同|人数|名额|不退不换|不退|不换|提前"
)
# 高风险日期：完整年份日期 / 月日 / 星期 / 节假日（含五一/十一等节日名）；旺季淡季平日周末等模糊时段不单独触发
_CONCRETE_DATE_RE = re.compile(
    r"\d{4}\s*年\s*\d{1,2}\s*月|\d{4}[.-/]\d{1,2}[.-/]\d{1,2}"
    r"|\d{1,2}月\d{1,2}日|周[一二三四五六日天]|"
    r"五一|十一|国庆|春节|端午|中秋|元旦|情人节|节假日(?:除外|不适用|不可用)"
)
# 时段限制主张：逢/每 + 时段；只能/仅限/只在 + 时段；时段 + 才可/才能/仅限/只能/不可/不能/可入住/可用；
# 或入住/退房时间、期间；裸「周末」修辞铺垫句不加后缀不命中，避免误伤口播。
_TIME_RESTRICT_RE = re.compile(
    r"(?:逢|每逢|每)\s*(?:周末|平日|节假日|旺季|淡季|周[一二三四五六日天]|周一到周?[一二三四五六日天])"
    r"|(?:只能|仅限|只在)\s*(?:在)?\s*(?:周末|平日|节假日|旺季|淡季|周[一二三四五六日天]|周一到周?[一二三四五六日天])"
    r"|(?:周末|平日|节假日|旺季|淡季|周[一二三四五六日天]|周一到周?[一二三四五六日天]).{0,6}"
    r"(?:才可|才能|仅限|只能|不可|不能|可入住|可用|入住)"
    r"|(?:入住|退房)\s*(?:时间|时段)|期间"
)
# 附加费主张：押金 / 清洁费 / 加收 / 另收 / 超时费 / 服务费 / 手续费（B4：纳入同一逐项绑定闸门）
_SURCHARGE_CLAIM_RE = re.compile(
    r"押金|清洁费|加收|另收|超时费|服务费|手续费"
)
# 分句：按标点拆分主张，逐项核对绑定事实
_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!？?\n]")

# 附加费属性（库内本地属性，不进抽取器）
ATTR_SURCHARGE = "surcharge"

_HIGH_RISK_LABEL = {
    ATTR_PRICE: "价格",
    ATTR_DATE: "日期/时段",
    ATTR_RIGHTS: "权益",
    ATTR_LIMIT: "限制/例外",
    ATTR_SURCHARGE: "附加费",
}


@dataclass
class ItemReport:
    item_id: str
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    needs_manual: list[str] = field(default_factory=list)


def _block_map(blocks: list[Block]) -> dict[str, Block]:
    return {f"b{b.block_index}": b for b in blocks}


def _fact_map(facts: list[Fact]) -> dict[str, Fact]:
    return {f.fact_id: f for f in facts if f.fact_id}


def _confirmed_id_set(confirmed_facts: Iterable[Fact | str] | None) -> set[str]:
    """人工已确认事实集合：可传 Fact 列表或 fact_id 字符串集合。"""
    ids: set[str] = set()
    for item in confirmed_facts or []:
        if isinstance(item, Fact):
            if item.fact_id:
                ids.add(item.fact_id)
        elif item:
            ids.add(str(item))
    return ids


# 主张里可识别的房型/产品词（用于价格主张按产品对应）
_ROOM_IN_CLAIM_RE = re.compile(
    r"海景房|湖景房|山景房|园景房|大床房|双床房|标间|标准间|套房|亲子房|"
    r"家庭房|单间|大床|双床"
)

_CN_DIGIT = {
    "零": "0", "一": "1", "二": "2", "两": "2", "三": "3", "四": "4",
    "五": "5", "六": "6", "七": "7", "八": "8", "九": "9",
}


def _cn_to_arabic(text: str) -> str:
    """中文数字归一为阿拉伯数字串（二九九→299；二百九十八→298）；无法解析返回空串。"""
    s = (text or "").strip()
    if not s:
        return ""
    if "百" in s or "千" in s:
        # 一期主张以个位串为主；这里只做粗略归一，解析不出就留空走待核
        return ""
    if "十" in s:
        parts = s.split("十")
        tens = _CN_DIGIT.get(parts[0], "1") if parts[0] else "1"
        ones = _CN_DIGIT.get(parts[1], "0") if len(parts) > 1 and parts[1] else "0"
        return tens + ones
    return "".join(_CN_DIGIT.get(c, "") for c in s)


def _price_claims_in_clause(clause: str) -> list[tuple[str, str, list[str]]]:
    """拆出分句内的价格/折扣主张：返回 ``(claim, kind, nums)``。

    kind ∈ money / discount / cn_numeral / bare_number。
    """
    claims: list[tuple[str, str, list[str]]] = []
    for m in _MONEY_RE.finditer(clause):
        claims.append((m.group(0), "money", _NUMBER_RE.findall(m.group(0))))
    for m in _DISCOUNT_RE.finditer(clause):
        claims.append((m.group(0), "discount", []))
    if _PRICE_CONTEXT_RE.search(clause):
        for m in _CN_NUMERAL_RE.finditer(clause):
            claims.append((m.group(0), "cn_numeral", [_cn_to_arabic(m.group(0))]))
        for m in _CONTEXT_BARE_NUMBER_RE.finditer(clause):
            claims.append((m.group(0), "bare_number", _NUMBER_RE.findall(m.group(0))))
    return claims


def _fact_claim_text(fact: Fact) -> str:
    return " ".join([
        fact.product or "", fact.raw_value or "", fact.normalized_value or "",
        fact.unit or "", fact.time_cond or "", " ".join(fact.conditions or []),
    ])


def _fact_numbers(fact: Fact) -> set[str]:
    """事实数值：``normalized_value`` 存在时只认有效值，不用 raw_value 兜底放行（B5）。"""
    if fact.normalized_value:
        return set(_NUMBER_RE.findall(fact.normalized_value))
    return set(_NUMBER_RE.findall(fact.raw_value or ""))


def _price_fact_matches(
    claim: str, kind: str, nums: list[str], fact: Fact, clause: str
) -> bool:
    """单条价格主张是否在**同一条**已确认价格事实中精确核到产品 / 数值 / 单位 / 日期。"""
    room = _ROOM_IN_CLAIM_RE.search(clause)
    if room:
        room_word = room.group(0)
        if room_word not in (fact.product or "") and room_word not in (fact.raw_value or ""):
            return False

    fact_nums = _fact_numbers(fact)
    fact_cn = _cn_to_arabic(fact.normalized_value or fact.raw_value or "")
    if kind in ("money", "cn_numeral", "bare_number"):
        if not nums:
            return False
        for n in nums:
            if n in fact_nums:
                continue
            if fact.normalized_value:
                # 有效值存在：不得再用原值兜底放行
                return False
            if n != fact_cn:
                return False

    # 单位：主张带货币单位时必须与事实单位一致
    clause_units = set(re.findall(r"元|块|块钱|圆", clause))
    if clause_units and fact.unit and not (clause_units & {fact.unit}):
        return False

    # 日期/时段：主张含具体日期时，事实的 time_cond / conditions / 原值必须核到同一日期
    clause_dates = extract_date_phrases(clause)
    if clause_dates:
        fact_date_text = " ".join([
            fact.time_cond or "", " ".join(fact.conditions or []), fact.raw_value or "",
        ])
        if not all(d in fact_date_text for d in clause_dates):
            return False
    return True


_RIGHTS_NOUNS = (
    "早餐", "晚餐", "午餐", "宵夜", "门票", "自助餐", "餐食", "景区",
    "权益", "升级", "儿童", "犬", "宠物", "接送",
)


def _claim_key_tokens(clause: str) -> set[str]:
    """抽非价格主张的要点 token：数量+品名、品名、日期、房型/产品；供同一条事实全量核对。"""
    tokens: set[str] = set()
    for m in re.finditer(
        r"[零一二三四五六七八九十两\d]+\s*(?:份|人|晚|间|次|张|套|条|位|餐)", clause
    ):
        tokens.add(m.group(0))
    for noun in _RIGHTS_NOUNS:
        if noun in clause:
            tokens.add(noun)
    tokens.update(extract_date_phrases(clause))
    for room in _ROOM_IN_CLAIM_RE.findall(clause):
        tokens.add(room)
    return tokens


def _fact_covers_tokens(tokens: set[str], fact: Fact) -> bool:
    """同一条事实是否覆盖主张的**全部**要点 token（不接受任一关键词跨事实拼接）。"""
    if not tokens:
        return False
    fact_text = _fact_claim_text(fact)
    return tokens <= set(re.findall(r"[一-龥A-Za-z0-9]+", fact_text)) or all(
        t in fact_text for t in tokens
    )


def _high_risk_categories(text: str) -> set[str]:
    """成稿里出现的高风险表达类别（价格 / 日期 / 权益 / 限制 / 附加费），独立于抽取结果判定。"""
    cats: set[str] = set()
    if (
        _MONEY_RE.search(text)
        or _DISCOUNT_RE.search(text)
        or (_PRICE_CONTEXT_RE.search(text) and (
            _CN_NUMERAL_RE.search(text) or _NUMBER_RE.search(text)
        ))
    ):
        cats.add(ATTR_PRICE)
    if _CONCRETE_DATE_RE.search(text) or _TIME_RESTRICT_RE.search(text):
        cats.add(ATTR_DATE)
    if _RIGHTS_RE.search(text):
        cats.add(ATTR_RIGHTS)
    if _LIMIT_RE.search(text):
        cats.add(ATTR_LIMIT)
    if _SURCHARGE_CLAIM_RE.search(text):
        cats.add(ATTR_SURCHARGE)
    return cats


def validate_item(
    item: DraftItem,
    facts: list[Fact],
    blocks: list[Block],
    confirmed_facts: Iterable[Fact | str] | None = None,
) -> ItemReport:
    report = ItemReport(item_id=item.item_id)
    block_map = _block_map(blocks)
    fact_map = _fact_map(facts)
    confirmed_ids = _confirmed_id_set(confirmed_facts)

    # P5 溯源：每条可播稿必须能定位到原文坐标
    if not item.source_ids:
        report.errors.append("缺少出处坐标，不可放行")
    resolved = [block_map[sid] for sid in item.source_ids if sid in block_map]
    if item.source_ids and len(resolved) != len(item.source_ids):
        report.errors.append("部分出处坐标无法定位")
    source_union = "".join(b.text for b in resolved)

    attached = [fact_map[fid] for fid in item.fact_ids if fid in fact_map]

    def _is_confirmed(fact: Fact) -> bool:
        return fact.status == STATUS_CONFIRMED or (
            fact.fact_id is not None and fact.fact_id in confirmed_ids
        )

    # 隐私内容不得出现在成稿
    if _PRIVACY_RE.search(item.draft_text):
        report.errors.append("成稿含隐私/联系方式，阻断")

    # 数字逐条对照事实与原文
    fact_numbers: set[str] = set()
    for fact in attached:
        fact_numbers.update(_NUMBER_RE.findall(fact.raw_value))
        fact_numbers.update(_NUMBER_RE.findall(fact.normalized_value))
    source_numbers = set(_NUMBER_RE.findall(source_union))

    for number in _NUMBER_RE.findall(item.draft_text):
        if number in fact_numbers or number in source_numbers:
            continue
        report.errors.append(f"数字 {number} 在事实与原文中均无法溯源")

    # 日期逐条溯源：完整日期（含年份）必须能在出处原文或绑定事实中核到
    fact_date_text = " ".join(
        f"{f.raw_value} {f.time_cond} {' '.join(f.conditions)}" for f in attached
    )
    for phrase in extract_date_phrases(item.draft_text):
        if phrase in source_union or phrase in fact_date_text:
            continue
        report.errors.append(f"日期 {phrase} 在出处原文与绑定事实中均无法溯源")

    # 价格单位绑定：成稿货币单位必须与价格事实一致
    price_facts = [f for f in attached if f.attribute == ATTR_PRICE]
    if price_facts:
        draft_units = set(re.findall(r"元|块|块钱|圆", item.draft_text))
        fact_units = {f.unit for f in price_facts if f.unit}
        if draft_units and fact_units and not draft_units & fact_units:
            report.errors.append("计价单位与价格事实不一致")

    # P3 条件保留：主事实绑定的条件短语不得被切掉
    for fact in attached:
        for phrase in missing_conditions(fact, item.draft_text):
            report.errors.append(f"条件/例外被切掉：{phrase}")

    # P4 冲突事实不得放行
    for fact in attached:
        if fact.status == "conflict":
            report.errors.append(f"事实 {fact.fact_id} 处于冲突状态，待人工裁定")

    # 独立于抽取结果的高风险放行闸门：成稿含报价/折扣/权益/限制/时段/附加费表达，
    # 必须按产品、数值/单位、条件、出处**逐项**绑定已确认事实；任一主张对不上
    # 就待核（pending），不自动放行。新增检测只用于收紧，不用于放行。
    bound_by_attr: dict[str, list[Fact]] = {}
    for fact in attached:
        bound_by_attr.setdefault(fact.attribute, []).append(fact)

    high_risk = _high_risk_categories(item.draft_text)

    def _confirmed_of(attr: str) -> list[Fact]:
        return [f for f in bound_by_attr.get(attr, []) if _is_confirmed(f)]

    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(item.draft_text) if c.strip()]

    # 价格 / 折扣按**分句内每一项主张**核对：同一条里第二个金额不能被同类一条已确认
    # 事实盖过；数值按完整 token 精确相等（不做子串），有效值存在时不用原值兜底；
    # 房型/产品、单位、日期必须在同一条事实内核到。
    if ATTR_PRICE in high_risk:
        confirmed_price = _confirmed_of(ATTR_PRICE)
        if not confirmed_price:
            report.needs_manual.append(
                "成稿含价格/折扣口径，但尚无已确认绑定的价格事实，待人工核准后放行"
            )
        else:
            confirmed_products = {f.product for f in confirmed_price if f.product}
            for clause in clauses:
                for claim, kind, nums in _price_claims_in_clause(clause):
                    if kind == "discount":
                        report.needs_manual.append(
                            f"折扣主张「{claim}」未对应到已确认价格事实，"
                            "需逐项核对出处与商品卡后再放行"
                        )
                        continue
                    room = _ROOM_IN_CLAIM_RE.search(clause)
                    if not room and len(confirmed_products) > 1:
                        report.needs_manual.append(
                            f"价格主张「{claim}」未写明产品且存在多条不同产品的已确认"
                            "价格事实，无法唯一对应，待人工核对"
                        )
                        continue
                    covered = any(
                        _price_fact_matches(claim, kind, nums, fact, clause)
                        for fact in confirmed_price
                    )
                    if not covered:
                        report.needs_manual.append(
                            f"价格主张「{claim}」未对应到已确认价格事实，"
                            "需逐项核对出处与商品卡后再放行"
                        )

    # 非价格类别（权益 / 限制 / 日期 / 附加费）：不得用「同类任一已确认」放行；
    # 每个命中分句的要点 token（数量+品名 / 品名 / 日期 / 产品）必须被**同一条**
    # 已确认事实全量覆盖，不跨事实拼接。
    _DATE_CLAUSE_RE = re.compile(
        _CONCRETE_DATE_RE.pattern + "|" + _TIME_RESTRICT_RE.pattern
    )
    _CLAIM_RE_BY_ATTR = {
        ATTR_RIGHTS: _RIGHTS_RE,
        ATTR_LIMIT: _LIMIT_RE,
        ATTR_DATE: _DATE_CLAUSE_RE,
        ATTR_SURCHARGE: _SURCHARGE_CLAIM_RE,
    }
    for cat in sorted(high_risk - {ATTR_PRICE}):
        confirmed = _confirmed_of(cat)
        if cat == ATTR_SURCHARGE:
            # 附加费主张也可由已确认的限制类事实绑定覆盖
            confirmed = confirmed + _confirmed_of(ATTR_LIMIT)
        label = _HIGH_RISK_LABEL.get(cat, cat)
        claim_re = _CLAIM_RE_BY_ATTR[cat]
        if not confirmed:
            report.needs_manual.append(
                f"成稿含{label}口径，但尚无已确认绑定事实，待人工核准后放行"
            )
            continue
        for clause in clauses:
            if not claim_re.search(clause):
                continue
            tokens = _claim_key_tokens(clause)
            covered = bool(tokens) and any(
                _fact_covers_tokens(tokens, fact) for fact in confirmed
            )
            if not covered:
                report.needs_manual.append(
                    f"{label}主张「{clause[:24]}」未对应到已确认的{label}事实，"
                    "需逐项核对出处与商品卡后再放行"
                )

    # 语义等价存疑：同一纯数值落在不同属性事实上，口径可能不一致，转人工复核。
    # 只比对「规范化值就是该数字」的事实；整句照搬的 statement/limit 事实不参与。
    numeric_facts = [
        f for f in attached
        if re.fullmatch(r"\d+(?:\.\d+)?", f.normalized_value or "")
    ]
    for number in _NUMBER_RE.findall(item.draft_text):
        same = [f for f in numeric_facts if f.normalized_value == number]
        attributes = {f.attribute for f in same}
        if len(attributes) > 1:
            report.needs_manual.append(
                f"数字 {number} 同时对应不同属性（{'/'.join(sorted(attributes))}），"
                "语义等价需人工确认"
            )

    if report.errors:
        report.ok = False
    return report


def validate_items(
    items: list[DraftItem],
    facts: list[Fact],
    blocks: list[Block],
    confirmed_facts: Iterable[Fact | str] | None = None,
) -> list[ItemReport]:
    """校验全部 Items，并把结论回写到 Item.status。

    - 无错误且无需人工：``committable``
    - 有错误：``blocked``
    - 仅需人工复核：``pending``（不擅自放行）
    - ``usage=faq/internal`` 条目永远不可提交：分轨到审核栏/内部台账，不进播报池
    - ``confirmed_facts``：人工最新已确认事实集合；重做后用它重新校验，
      已确认绑定的条目才允许明确人工放行。
    """
    reports: list[ItemReport] = []
    for item in items:
        report = validate_item(item, facts, blocks, confirmed_facts=confirmed_facts)
        reports.append(report)

        if report.errors:
            item.status = STATUS_BLOCKED
            for err in report.errors:
                if err not in item.blocking_reason:
                    item.blocking_reason.append(err)
        elif item.usage in (USAGE_FAQ, USAGE_INTERNAL):
            # 问答审核稿 / 内部条目：库层产物带用途分类，永不可提交主循环；
            # 规则阶段已阻断（搭档不播/占位/隐私）的保留 blocked，不洗白成 pending。
            if item.status != STATUS_BLOCKED:
                item.status = STATUS_PENDING
            if item.usage == USAGE_FAQ and not any(
                "FAQ 需人工核准" in r for r in item.blocking_reason
            ):
                item.blocking_reason.append("FAQ 需人工核准后走独立审核栏")
        elif item.status == STATUS_BLOCKED:
            # 规则阶段已阻断（冲突等）：校验通过也不洗白，保留原因
            pass
        elif report.needs_manual or item.blocking_reason:
            # 规则阶段已转待核（归属不明/未确认事实）：数字层面通过也不洗白成 committable
            item.status = STATUS_PENDING
            if report.needs_manual:
                item.blocking_reason = list(dict.fromkeys(item.blocking_reason + report.needs_manual))
        else:
            item.status = STATUS_COMMITTABLE
            item.blocking_reason = []
    return reports


# validate_item 产出的事实绑定类原因片段（人工确认后必须重跑同一校验，不得静默清空）
_FACT_BINDING_REASON_PATTERNS = (
    r"在事实与原文中均无法溯源",
    r"在出处原文与绑定事实中均无法溯源",
    r"计价单位与价格事实不一致",
    r"条件/例外被切掉",
    r"处于冲突状态",
    r"未对应到已确认",
    r"尚无已确认绑定",
    r"同时对应不同属性",
    r"成稿含隐私",
    r"缺少出处坐标",
    r"部分出处坐标无法定位",
    r"附加费",
    r"无法唯一对应",
)


def is_fact_binding_reason(text: str) -> bool:
    """文案是否属于 :func:`validate_item` 产出的事实绑定类原因。

    - ``True``：价格 / 权益 / 限制 / 日期 / 附加费绑定、数值与日期溯源、单位一致、
      条件保留、冲突、隐私、出处坐标等事实核验类文案；人工确认后须重跑同一校验。
    - ``False``：规则 / 成稿阶段的非事实类原因（口径待核、推算算账、步骤归属、
      FAQ 分轨、表头识别不出、问答缺搭档等），不由事实闸门兜底。
    """
    t = text or ""
    return any(re.search(p, t) for p in _FACT_BINDING_REASON_PATTERNS)
