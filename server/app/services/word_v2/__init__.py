"""word_v2 服务端核心库（C2+C3）：结构解析、事实抽取、规则、模板、成稿、硬校验。

本包**零模型**：不导入 LLM/HTTP 客户端，不做语义生成；模型开关关闭与否通路都能跑通。
下一棒（C4 后台与接口）照本清单调用，不要绕过这些函数直接读块。

## 公开 API 清单

### docx_reader
- ``DocxSecurityError(reason: str)`` — 归档超限 / 宏 / 嵌入对象 / 外链 / 损坏文件；
  ``reason`` 可直接展示给执行人。
- ``Block`` — 坐标块；字段：``kind, block_index, text, section_path, style,
  heading_level, is_heading, is_table_header, table_index, row, col,
  char_start, char_end``；``to_source_dict(source_id, doc_sha256) -> dict``。
- ``ReadResult`` — ``doc_sha256, blocks, warnings, security``。
- ``read_docx(data: bytes) -> ReadResult`` — 安全校验后解析；``raise DocxSecurityError``。
  无法稳定确定页码时只给原文坐标，**不编页码**。

### facts
- ``Fact`` — ``fact_id, product, attribute, raw_value, normalized_value, unit,
  time_cond, conditions[], source_ids[], status, origin, note``；
  ``conflict_key() -> str``。
- 属性常量：``ATTR_PRICE / ATTR_DATE / ATTR_RIGHTS / ATTR_LIMIT / ATTR_ROOM /
  ATTR_STATEMENT``；状态常量：``STATUS_EXTRACTED / CONFIRMED / REJECTED / CONFLICT``。
- ``extract_facts(blocks: list[Block], table_categories: dict[int, str] | None = None)
  -> list[Fact]`` — 规则式抽取；价格表逐条拆成带坐标的待核事实，重复事实去重合并。
- ``extract_date_phrases(text: str) -> list[str]``
- ``extract_condition_phrases(text: str) -> list[str]``

### rules
- ``Verdict(playable: bool, reason_code: str, reason: str)``
- ``StepAssignment(step: str | None, ambiguous: bool, reason: str)``
- ``Conflict(key, fact_ids, values, product, attribute)``
- ``RulesResult(playable, blocked, structural, suppressed, ambiguous, conflicts,
  table_categories, pending_section_blocks, soft_pending_blocks)``；``blocked`` 为
  保留出处的硬阻断条目，``suppressed`` 为不产出条目的内部/结构块。
- 原因码：``R_PRIVACY / R_TOC_PAGE / R_INTERNAL_NOTE / R_STAGE_DIRECTION /
  R_DO_NOT_READ / R_HEADING / R_TABLE_HEADER / R_PLACEHOLDER / R_INTERNAL_TABLE``；
  ``BLOCKED_CODES`` 为保留 blocked 条目的码集合。
- 七步常量：``STEP_WELCOME / STEP_PAIN / STEP_SELLING / STEP_USAGE /
  STEP_MECHANISM / STEP_OFFER / STEP_ENDORSEMENT``，``SEVEN_STEPS``。
- ``categorize_tables(blocks: list[Block]) -> dict[int, str]`` — qa / price /
  internal / script 分类。
- ``evaluate_block(block: Block, context: dict[str, str] | None = None) -> Verdict``
  — P0+P1 单块判定。
- ``parse_inline_label(text: str) -> tuple[str | None, str]`` — 剥离内联步骤标签。
- ``assign_step(section_path, text, inherited, allow_body_keyword=True) -> StepAssignment``
- ``detect_conflicts(facts: list[Fact]) -> list[Conflict]`` — P4 分组互斥报冲突。
- ``missing_conditions(fact: Fact, draft_text: str) -> list[str]`` — P3 缺失条件。
- ``apply_rules(blocks: list[Block], facts: list[Fact]) -> RulesResult``

### templates
- ``StepSpec(order, key, name, allowed_fact_types, required_conditions, transition,
  style, examples, max_chars)``
- ``TemplateSpec(template_id, version, product_type, steps)``；``step_by_key(key)``。
- ``get_template(template_id: str) -> TemplateSpec`` — 未知 ID ``raise KeyError``。
- ``list_templates() -> list[TemplateSpec]``；注册表 ``TEMPLATES``。

### draft
- ``DraftItem`` — ``item_id, step, role, trigger, usage, keywords[], source_text,
  facts_text, draft_text, source_ids[], fact_ids[], status, blocking_reason[]``。
- 用途分类：``USAGE_SCRIPT / USAGE_FAQ / USAGE_INTERNAL / USAGE_PENDING_REVIEW``；
  FAQ 条目 ``trigger=FAQ_TRIGGER``、不可提交，阻断原因 ``FAQ_BLOCK_REASON``。
- 状态常量：``STATUS_PENDING / STATUS_BLOCKED / STATUS_COMMITTABLE``。
- ``build_items(read: ReadResult, facts: list[Fact], rules: RulesResult,
  template: TemplateSpec) -> list[DraftItem]`` — 三栏成稿，优先保原文。
- ``PipelineResult(read, facts, rules, template, items, reports)``
- ``run_pipeline(data: bytes, template_id: str) -> PipelineResult`` — 零模型完整通路。

### validator
- ``ItemReport(item_id, ok, errors[], warnings[], needs_manual[])``
- ``validate_item(item, facts, blocks, confirmed_facts=None) -> ItemReport``；
  ``confirmed_facts`` 为人工最新已确认事实集合（Fact 列表或 fact_id 串），
  重做后用它重新校验，已确认绑定才允许明确人工放行。
- ``validate_items(items, facts, blocks, confirmed_facts=None) -> list[ItemReport]``
  — 回写 Item.status；FAQ/内部条目永不可提交，有错误阻断、仅存疑转 pending，不为变绿放宽规则。

### faq
- ``build_review_draft(*, items, facts, blocks, product="", doc_title="") -> ReviewDraft``
  — 从事实 + 原文块/条目生成 FAQ 审核稿；只出审核稿，不写 ``scripts`` 表、不进播报池。

## 不在本包范围（其他执行方负责）
HTTP 路由、数据库表、``jobs.py`` / ``cost.py`` / ``faq.py``、``client/``。
"""

from .docx_reader import (Block, DocxSecurityError, ReadResult, read_docx)
from .draft import (DraftItem, PipelineResult, STATUS_BLOCKED, STATUS_COMMITTABLE,
                     STATUS_PENDING, build_items, run_pipeline)
from .facts import (ATTR_DATE, ATTR_LIMIT, ATTR_PRICE, ATTR_RIGHTS, ATTR_ROOM,
                     ATTR_STATEMENT, Fact, extract_condition_phrases,
                     extract_date_phrases, extract_facts)
from .rules import (BLOCKED_CODES, Conflict, FAQ_BLOCK_REASON, FAQ_TRIGGER,
                    R_DO_NOT_READ, R_HEADING,
                    R_INTERNAL_NOTE, R_INTERNAL_TABLE, R_PLACEHOLDER,
                    R_PLACEHOLDER_MANUAL, R_PRIVACY,
                    R_STAGE_DIRECTION, R_TABLE_HEADER, R_TOC_PAGE, RulesResult,
                    StepAssignment, STEP_ENDORSEMENT, STEP_MECHANISM, STEP_OFFER,
                    STEP_PAIN, STEP_SELLING, STEP_USAGE, STEP_WELCOME, TABLE_UNKNOWN,
                    USAGE_FAQ,
                    USAGE_INTERNAL, USAGE_PENDING_REVIEW, USAGE_SCRIPT, UsageVerdict,
                    Verdict, apply_rules, assign_step, categorize_tables,
                    detect_conflicts, evaluate_block, judge_usage, judge_usage_with_context,
                    missing_conditions, parse_inline_label, rejudge_usage)
from .templates import StepSpec, TemplateSpec, get_template, list_templates
from .validator import ItemReport, is_fact_binding_reason, validate_item, validate_items

__all__ = [
    "Block", "DocxSecurityError", "ReadResult", "read_docx",
    "DraftItem", "PipelineResult", "STATUS_BLOCKED", "STATUS_COMMITTABLE",
    "STATUS_PENDING", "build_items", "run_pipeline",
    "ATTR_DATE", "ATTR_LIMIT", "ATTR_PRICE", "ATTR_RIGHTS", "ATTR_ROOM",
    "ATTR_STATEMENT", "Fact", "extract_condition_phrases", "extract_date_phrases",
    "extract_facts",
    "Conflict", "RulesResult", "StepAssignment", "Verdict",
    "BLOCKED_CODES", "R_DO_NOT_READ", "R_HEADING", "R_INTERNAL_NOTE",
    "R_INTERNAL_TABLE", "R_PLACEHOLDER", "R_PLACEHOLDER_MANUAL", "R_PRIVACY",
    "R_STAGE_DIRECTION",
    "R_TABLE_HEADER", "R_TOC_PAGE",
    "USAGE_SCRIPT", "USAGE_FAQ", "USAGE_INTERNAL", "USAGE_PENDING_REVIEW",
    "UsageVerdict", "TABLE_UNKNOWN",
    "FAQ_TRIGGER", "FAQ_BLOCK_REASON",
    "STEP_ENDORSEMENT", "STEP_MECHANISM", "STEP_OFFER", "STEP_PAIN",
    "STEP_SELLING", "STEP_USAGE", "STEP_WELCOME",
    "apply_rules", "assign_step", "categorize_tables", "detect_conflicts",
    "evaluate_block", "judge_usage", "judge_usage_with_context", "rejudge_usage",
    "missing_conditions", "parse_inline_label",
    "StepSpec", "TemplateSpec", "get_template", "list_templates",
    "ItemReport", "validate_item", "validate_items", "is_fact_binding_reason",
]
