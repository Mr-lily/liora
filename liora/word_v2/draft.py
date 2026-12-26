"""零模型成稿：三栏 Item（原文 / 事实与出处 / 成稿）。

- 现成话术**优先保原文**，不强制缩字、不改写语义；成稿仅剥内联步骤标签与动作提示。
- 表格话术按单元格 / 成对问答建条目；价格表只产事实，不整表口播。
- 每条 Item 带 ``source_ids``、``fact_ids``、``status``、``blocking_reason``。
- 本模块不调用任何模型；模型相关开关关闭与否都能跑通完整通路。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .docx_reader import Block, ReadResult, read_docx
from .facts import (ATTR_DATE, ATTR_LIMIT, ATTR_PRICE, ATTR_RIGHTS, Fact,
                    extract_facts)
from .rules import (
    R_DO_NOT_READ, R_PLACEHOLDER, R_PLACEHOLDER_MANUAL, R_PRIVACY,
    R_INTERNAL_TABLE, RulesResult, STATUS_BLOCKED, STATUS_COMMITTABLE,
    STATUS_PENDING, TABLE_UNKNOWN, USAGE_FAQ, USAGE_INTERNAL, USAGE_PENDING_REVIEW, USAGE_SCRIPT,
    FAQ_TRIGGER, FAQ_BLOCK_REASON,
    apply_rules, assign_step, categorize_tables, judge_usage_with_context, parse_inline_label,
    _has_q_marker, _has_a_marker, _is_natural_question, strip_q_prefix, strip_a_prefix,
)
from .templates import TemplateSpec, get_template
from .validator import validate_items

_TERMINAL = ("。", "！", "？", "!", "?", "；", ";")

# 模板必填条件标签 → 事实属性口径
_REQUIRED_CONDITION_ATTR = {
    "价格": ATTR_PRICE,
    "适用日期": ATTR_DATE,
    "日期": ATTR_DATE,
    "包含项目": ATTR_RIGHTS,
    "权益": ATTR_RIGHTS,
    "限制条件": ATTR_LIMIT,
    "预约方式": ATTR_LIMIT,
    "核销方式": ATTR_LIMIT,
}


# 动作提示：[展示…] / 【展示…】 / 【并排…】 等，不出现在口播成稿里
_ACTION_RE = re.compile(
    r"\[(?:展示|并排|特写|镜头|切到|指向|手指)[^\]]*\]"
    r"|【(?:展示|并排|特写|镜头|切到|指向|手指)[^】]*】"
)
# 开头场控指令子句：「场控，挂示例版。」剥离，保留其后正文
_STAGE_CLAUSE_RE = re.compile(r"^\s*场控[，,][^。]*。")


@dataclass
class DraftItem:
    item_id: str
    step: str | None = None
    role: str = "anchor"
    trigger: str = "always"
    usage: str = USAGE_SCRIPT
    keywords: list[str] = field(default_factory=list)
    source_text: str = ""
    facts_text: str = ""
    draft_text: str = ""
    source_ids: list[str] = field(default_factory=list)
    fact_ids: list[str] = field(default_factory=list)
    status: str = STATUS_PENDING
    blocking_reason: list[str] = field(default_factory=list)


def _source_id(block: Block) -> str:
    return f"b{block.block_index}"


def _facts_for(blocks: list[Block], facts: list[Fact]) -> list[Fact]:
    ids = {_source_id(b) for b in blocks}
    return [f for f in facts if any(sid in ids for sid in f.source_ids)]


def _format_fact(fact: Fact) -> str:
    parts = [f"{fact.attribute}: {fact.raw_value}"]
    if fact.unit:
        parts.append(f"单位 {fact.unit}")
    if fact.time_cond:
        parts.append(f"时段 {fact.time_cond}")
    if fact.conditions:
        parts.append("条件 " + "、".join(fact.conditions))
    parts.append("出处 " + ",".join(fact.source_ids))
    if fact.note:
        parts.append(f"备注 {fact.note}")
    return "｜".join(parts)


def _clean_draft(text: str) -> str:
    """成稿剥离：内联步骤标签、动作提示、开头场控子句；正文措辞不改写。"""
    inline_step, rest = parse_inline_label(text)
    if inline_step is not None:
        text = rest
    text = _ACTION_RE.sub("", text)
    text = _STAGE_CLAUSE_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _merge_continuation(blocks: list[Block]) -> list[list[Block]]:
    """把同章节同步骤、上一句未完的跨行段落合并为一组，避免切碎原文。"""
    groups: list[list[Block]] = []
    current: list[Block] = []
    for block in blocks:
        if not current:
            current = [block]
            continue
        prev = current[-1]
        same_scope = prev.section_path == block.section_path
        unfinished = not prev.text.endswith(_TERMINAL)
        if same_scope and unfinished:
            current.append(block)
        else:
            groups.append(current)
            current = [block]
    if current:
        groups.append(current)
    return groups


def _build_header_map(blocks: list[Block]) -> dict[int, dict]:
    """**过滤之前**按整张表保存列映射：问列 / 答列 / 表头文本 / 备注列。

    ``recognized=True`` 时列号已按表头文本定位（含「标准回答｜观众问题」倒序列）；
    ``False`` 表示问 / 答列识别不出，整表待核，不猜列后冒充正确审核稿。
    """
    by_table: dict[int, list[Block]] = {}
    for block in blocks:
        if block.kind == "table_cell":
            key = block.table_index if block.table_index is not None else -1
            by_table.setdefault(key, []).append(block)

    out: dict[int, dict] = {}
    for tkey, cells in by_table.items():
        headers = [c for c in cells if c.is_table_header]
        cols = {c.col for c in cells}
        qcols = [c.col for c in headers if "问" in c.text]
        acols = [c.col for c in headers if "答" in c.text]
        recognized = (
            len(qcols) == 1 and len(acols) == 1 and qcols[0] != acols[0]
        )
        out[tkey] = {
            "qcol": qcols[0] if recognized else None,
            "acol": acols[0] if recognized else None,
            "header": " ".join(c.text for c in headers),
            "cols": cols,
            "recognized": recognized,
            "remark_cols": sorted(c for c in cols - {qcols[0] if recognized else None,
                                                    acols[0] if recognized else None}),
        }
    return out


def _group_cell_blocks(
    playable: list[Block],
    all_blocks: list[Block],
    categories: dict[int, str],
    suppressed_ids: set[int],
    blocked_ids: set[int],
    structural_ids: set[int],
    header_map: dict[int, dict],
) -> list[tuple[list[Block], str]]:
    """表格单元格分组。

    - 问答表：**在过滤之前**按 ``(table_index, row)`` 把问/答两列成对；被阻断、
      被抑制或缺列的搭档仍保留在同一组，不吐出可播孤句。表头/目录等结构块不参与分组。
    - 问答表头识别不出（缺问列/答列/多列歧义）：整表落 ``unclear_table`` 待核。
    - 单列问答表：问 / 答前缀标记相邻成对；其余单格一条。
    - 价格表只产事实，不建口播条目。

    返回 ``(group, kind)``，``kind`` 为 ``"qa"`` / ``"unclear_table"`` / ``"single"``。
    """
    qa_rows: dict[tuple[int, int], list[Block]] = {}
    unclear_groups: list[list[Block]] = []
    single_cols: dict[int, list[Block]] = {}
    singles: list[list[Block]] = []

    for block in all_blocks:
        if block.kind != "table_cell":
            continue
        if block.block_index in structural_ids:
            continue
        tkey = block.table_index if block.table_index is not None else -1
        category = categories.get(tkey, "")
        if category == "price":
            continue
        hmap = header_map.get(tkey, {})

        if category == "qa":
            if hmap.get("recognized"):
                if block.col in hmap.get("remark_cols", []):
                    continue  # 多余备注列：不入口播成稿，也不冒充问答搭档
                qa_rows.setdefault((tkey, block.row or -1), []).append(block)
            else:
                unclear_groups.append([block])
            continue
        if block.block_index in suppressed_ids or block.block_index in blocked_ids:
            continue
        if len(hmap.get("cols", set())) <= 1:
            single_cols.setdefault(tkey, []).append(block)
        else:
            singles.append([block])

    groups: list[tuple[list[Block], str]] = []
    for cells in qa_rows.values():
        cells.sort(key=lambda c: c.col if c.col is not None else 0)
        groups.append((cells, "qa"))
    for group in unclear_groups:
        groups.append((group, "unclear_table"))

    # 单列问答表：相邻的「问：…」「答：…」成对；不成对的单格另列
    for cells in single_cols.values():
        cells.sort(key=lambda c: (c.row or 0, c.col or 0))
        i = 0
        while i < len(cells):
            cur = cells[i]
            nxt = cells[i + 1] if i + 1 < len(cells) else None
            cur_is_q = _has_q_marker(cur.text) or _is_natural_question(cur.text)
            nxt_is_a = nxt is not None and (
                _has_a_marker(nxt.text) or not _is_natural_question(nxt.text)
            )
            if cur_is_q and nxt is not None and nxt_is_a:
                groups.append(([cur, nxt], "qa"))
                i += 2
            else:
                singles.append([cur])
                i += 1

    for single in singles:
        groups.append((single, "single"))
    return groups


def _template_checks(
    template: TemplateSpec,
    step: str | None,
    group_facts: list[Fact],
) -> list[str]:
    """模板真正生效：步骤允许的事实类型、必填条件缺绑都要转人工，不把「定义了模板」算作已接入。"""
    reasons: list[str] = []
    spec = template.step_by_key(step) if step else None
    if spec is None:
        return reasons
    attrs = {f.attribute for f in group_facts}
    disallowed = sorted(a for a in attrs if a not in spec.allowed_fact_types)
    if disallowed:
        reasons.append(
            f"步骤「{spec.name}」挂载了该步骤不允许的事实类型 {disallowed}，待人工核对"
        )
    for label in spec.required_conditions:
        attr = _REQUIRED_CONDITION_ATTR.get(label)
        if attr and attr not in attrs:
            reasons.append(
                f"步骤「{spec.name}」缺少必填条件「{label}」对应的事实绑定，待人工核对"
            )
    return reasons


def _qa_pair(cells: list[Block], hmap: dict | None = None) -> tuple[Block | None, Block | None]:
    """按表头列把一行问答拆成 (问句格, 答句格)。

    列映射来自整表预存的 ``hmap``；识别不出时返回 ``(None, None)``，
    由调用方整表待核，不回退「首列问、次列答」猜列。
    """
    if hmap and hmap.get("recognized"):
        question = next((c for c in cells if c.col == hmap["qcol"]), None)
        answer = next((c for c in cells if c.col == hmap["acol"]), None)
        return question, answer
    return None, None


def _split_qa_paragraphs(blocks: list[Block]) -> tuple[Block | None, Block | None]:
    """段落式问答：按「问：/答：」前缀拆出问句段与答句段；前缀缺失时回退自然问句。"""
    question = next((b for b in blocks if _has_q_marker(b.text)), None)
    answer = next((b for b in blocks if _has_a_marker(b.text)), None)
    if question is None:
        question = next((b for b in blocks if _is_natural_question(b.text)), None)
    if answer is None:
        answer = next((b for b in blocks if b is not question), None)
    return question, answer


def build_items(
    read: ReadResult,
    facts: list[Fact],
    rules: RulesResult,
    template: TemplateSpec,
) -> list[DraftItem]:
    """按规则结果与模板生成待核 Items（状态由 validator 最终升级/阻断）。"""
    items: list[DraftItem] = []

    ambiguous_map = {b.block_index: reason for b, reason in rules.ambiguous}
    blocked_map = {b.block_index: verdict for b, verdict in rules.blocked}
    suppressed_ids = {b.block_index for b, _ in rules.suppressed}
    blocked_ids = set(blocked_map)
    structural_ids = {b.block_index for b in rules.structural}

    playable = list(rules.playable)
    paragraphs = [b for b in playable if b.kind == "paragraph"]

    # 按原文顺序重放标题，记录每个块出现时继承到的步骤归属
    inherited_by_index: dict[int, str | None] = {}
    inherited: str | None = None
    for block in read.blocks:
        if block.is_heading:
            assignment = assign_step(block.section_path, block.text, None)
            if not assignment.ambiguous:
                inherited = assignment.step
        else:
            inherited_by_index[block.block_index] = inherited

    para_groups = _merge_continuation(paragraphs)
    header_map = _build_header_map(read.blocks)
    cell_groups = _group_cell_blocks(
        playable, read.blocks, rules.table_categories, suppressed_ids, blocked_ids,
        structural_ids, header_map,
    )

    groups: list[tuple[list[Block], str]] = [(g, "paragraph") for g in para_groups]
    groups.extend(cell_groups)
    # 已被问答组成对覆盖的阻断格，不再单独拆出一条重复条目（两侧出处都在问答组内）
    qa_covered = {
        b.block_index for cells, kind in cell_groups if kind == "qa" for b in cells
    }
    # 硬阻断块（占位符/不播/隐私）各自保留为一条 blocked 条目，不销毁出处
    for block, _verdict in rules.blocked:
        if block.block_index in qa_covered:
            continue
        groups.append(([block], "blocked"))
    # 保持原文先后顺序
    order = {b.block_index: i for i, b in enumerate(read.blocks)}
    groups.sort(key=lambda g: min(order[b.block_index] for b in g[0]))

    item_no = 0
    fact_index: dict[int, str] = {}
    for idx, fact in enumerate(facts):
        fact.fact_id = f"f{idx}"
        fact_index[id(fact)] = fact.fact_id

    for group, kind in groups:
        item_no += 1
        first = group[0]
        inherited_here = inherited_by_index.get(first.block_index)
        tkey = first.table_index if first.table_index is not None else -1
        category = rules.table_categories.get(tkey, "")
        allow_body = first.kind == "paragraph"
        assignment = assign_step(
            first.section_path, first.text, inherited_here, allow_body_keyword=allow_body
        )
        step = assignment.step if not assignment.ambiguous else None

        group_facts = _facts_for(group, facts)
        source_ids = [_source_id(b) for b in group]
        fact_ids = [fact_index[id(f)] for f in group_facts]
        blocked_verdict = blocked_map.get(first.block_index)
        hard_blocked = blocked_verdict is not None and blocked_verdict.reason_code in (
            R_PLACEHOLDER, R_DO_NOT_READ, R_PRIVACY,
        )

        source_text = "".join(b.text for b in group)
        # 硬阻断条目不成稿：原文只留在 source_text 供溯源，draft_text 置空；
        # 待填空白类仅转人工，保留成稿以便补全。
        draft_text = "" if hard_blocked else _clean_draft(source_text)
        facts_text = "\n".join(_format_fact(f) for f in group_facts)

        # ---- 用途分轨（完整章节路径 + 整表表头 + 相邻问答判定；识别不清落待核） ----
        hmap = header_map.get(tkey, {})
        usage_verdict = judge_usage_with_context(group, read.blocks)
        usage = usage_verdict.usage
        trigger = "always"
        question: Block | None = None
        answer: Block | None = None
        partner_blocked = False
        reasons: list[str] = []
        item_keywords: list[str] = []

        if kind == "qa":
            question, answer = _qa_pair(group, hmap)
            if question is None and answer is None:
                # 单列问答表：表头没有问/答列，按前缀标记配对
                question, answer = _split_qa_paragraphs(group)
        elif kind == "paragraph" and usage == USAGE_FAQ:
            question, answer = _split_qa_paragraphs(group)

        if usage == USAGE_FAQ:
            trigger = FAQ_TRIGGER
            reasons.append(FAQ_BLOCK_REASON)
            answer_missing = answer is None or not answer.text.strip()
            question_missing = question is None or not question.text.strip()
            partner_blocked = any(
                b.block_index in blocked_ids or b.block_index in suppressed_ids for b in group
            )
            if answer_missing:
                reasons.append("问答缺答句，不得作为可播孤句，待补齐后人工核准")
            if question_missing:
                reasons.append("问答缺问句，关键词无法定位，待补齐后人工核准")
            if partner_blocked:
                reasons.append("搭档问答格被阻断/抑制，整对随搭档一同留待核，不得单独播出")
            # 问句只留在原文溯源，不进主循环成稿
            if answer is not None:
                draft_text = _clean_draft(strip_a_prefix(answer.text))
            else:
                draft_text = ""
            if question is not None:
                q_text = strip_q_prefix(question.text)
                item_keywords = [
                    w for w in re.split(r"[，,。；;？?！!\s]+", q_text) if w
                ]
        elif usage == USAGE_PENDING_REVIEW:
            reasons.append(usage_verdict.reason)

        if kind == "unclear_table":
            reasons.append("问答表头识别不出（缺问列/答列或多列歧义），整表待核，不猜列")
        if category == TABLE_UNKNOWN:
            reasons.append("表头无法识别的多列表格，整表待人工核定用途，不默认口播")

        if kind == "blocked" or hard_blocked:
            usage = USAGE_INTERNAL

        if blocked_verdict is not None:
            reasons.append(blocked_verdict.reason)
        step_required = category not in ("qa", "script")
        inline_step, _ = parse_inline_label(first.text)
        if first.block_index in ambiguous_map and step_required:
            reasons.append(ambiguous_map[first.block_index])
        if inline_step == "offer":
            reasons.append("上链接段口径待人工核对后放行")
        if any(b.block_index in rules.soft_pending_blocks for b in group):
            reasons.append("口径需以页面/预约确认或尚未定稿，转人工核对后放行")
        if any(b.block_index in rules.arithmetic_blocks for b in group):
            reasons.append("含推算/算账/锁价表述，结论口径需人工核对")
        if any(b.block_index in rules.surcharge_blocks for b in group):
            reasons.append("附加费口径需人工确认")
        if any(f.status == "conflict" for f in group_facts):
            reasons.append("存在互斥事实冲突，待人工裁定，不擅自择一")
        if step is None and step_required and not hard_blocked:
            reasons.append("步骤归属不确定，转人工")
        reasons.extend(_template_checks(template, step, group_facts))

        item = DraftItem(
            item_id=f"i{item_no}",
            step=step,
            usage=usage,
            trigger=trigger,
            keywords=item_keywords,
            source_text=source_text,
            facts_text=facts_text,
            draft_text=draft_text,
            source_ids=source_ids,
            fact_ids=fact_ids,
        )

        if hard_blocked or any(f.status == "conflict" for f in group_facts):
            item.status = STATUS_BLOCKED
        elif kind == "qa" and (
            answer is None or not answer.text.strip()
            or question is None or not question.text.strip()
            or partner_blocked
        ):
            item.status = STATUS_BLOCKED
        elif first.block_index in rules.pending_section_blocks:
            item.status = STATUS_PENDING
            reasons.append("接话/答疑段口径待人工核对后放行")
        elif reasons:
            item.status = STATUS_PENDING
        else:
            item.status = STATUS_PENDING
        item.blocking_reason = reasons
        items.append(item)

    return items


@dataclass
class PipelineResult:
    """零模型完整通路的产物：从 DOCX 字节到待提交 Items。"""

    read: ReadResult
    facts: list[Fact]
    rules: RulesResult
    template: TemplateSpec
    items: list[DraftItem]
    reports: list[object] = field(default_factory=list)


def run_pipeline(data: bytes, template_id: str) -> PipelineResult:
    """DOCX 字节 → 解析 → 事实 → 规则 → 成稿 → 硬校验。全程不调用模型。"""
    read = read_docx(data)
    categories = categorize_tables(read.blocks)
    facts = extract_facts(read.blocks, categories)
    rules = apply_rules(read.blocks, facts)
    template = get_template(template_id)
    items = build_items(read, facts, rules, template)
    reports = validate_items(items, facts, read.blocks)
    return PipelineResult(
        read=read, facts=facts, rules=rules, template=template,
        items=items, reports=reports,
    )
