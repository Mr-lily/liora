"""两套版本化模板：``hotel_v1``（酒店）、``annual_card_v1``（文旅年卡）。

模板字段对齐契约 GET /config 返回：
``template_id / version / product_type / steps[]``，每步含
``order, name, allowed_fact_types, required_conditions, transition, style,
examples, max_chars``。

人工范例纪律（契约第 3 节）：
- 必须用**虚构脱敏数据**；每份价不能写成人均。
- 「周一到周四、节假日除外」两个条件都必须带。
- 不同周末补差没核对就留空（写「周末补差未核对，暂不说明」），不编造金额。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .rules import (STEP_ENDORSEMENT, STEP_MECHANISM, STEP_OFFER, STEP_PAIN,
                    STEP_SELLING, STEP_USAGE, STEP_WELCOME)


@dataclass
class StepSpec:
    order: int
    key: str
    name: str
    allowed_fact_types: list[str]
    required_conditions: list[str]
    transition: str
    style: str
    examples: list[str] = field(default_factory=list)
    max_chars: int = 120


@dataclass
class TemplateSpec:
    template_id: str
    version: str
    product_type: str
    steps: list[StepSpec]

    def step_by_key(self, key: str) -> StepSpec | None:
        for step in self.steps:
            if step.key == key:
                return step
        return None


_HOTEL_STEPS = [
    StepSpec(
        order=1, key=STEP_WELCOME, name="欢迎开场",
        allowed_fact_types=["statement"],
        required_conditions=[],
        transition="先打招呼留人",
        style="口语、亲切，不喊口号",
        examples=["欢迎来到咱们酒店直播间，今天给大家介绍一下房型和套餐。"],
    ),
    StepSpec(
        order=2, key=STEP_PAIN, name="痛点顾虑",
        allowed_fact_types=["statement", "limit"],
        required_conditions=[],
        transition="顺着观众顾虑讲",
        style="说人话，不贬低同行",
        examples=["出门玩怕订到不合适的房间，房型和包含项目咱们一条条说清楚。"],
    ),
    StepSpec(
        order=3, key=STEP_SELLING, name="卖点优势",
        allowed_fact_types=["rights", "statement", "room_type"],
        required_conditions=[],
        transition="转到产品卖点",
        style="只讲材料里有的优势",
        examples=["房间临湖，两份早餐包含在内，房型信息以页面为准。"],
    ),
    StepSpec(
        order=4, key=STEP_USAGE, name="使用方式",
        allowed_fact_types=["limit", "date_range", "statement"],
        required_conditions=["预约方式"],
        transition="讲怎么领取和使用",
        style="步骤清楚，不替观众做决定",
        examples=["下单后按页面提示预约，入住日期以预约确认为准。"],
    ),
    StepSpec(
        order=5, key=STEP_MECHANISM, name="权益机制",
        allowed_fact_types=["rights", "room_type", "date_range"],
        required_conditions=["包含项目", "适用日期"],
        transition="讲套餐包含什么",
        style="权益一条条列，不含的项目也要说明",
        examples=["套餐包含两份早餐，不含接送服务；周一到周四可用，节假日除外。"],
    ),
    StepSpec(
        order=6, key=STEP_OFFER, name="上链接",
        allowed_fact_types=["price", "date_range", "limit"],
        required_conditions=["价格", "适用日期", "限制条件"],
        transition="标题本身不播，标题下正文保留",
        style="价格与计价单位绑定，条件不省略",
        examples=[
            "这份套餐每份 398 元，周一到周四可用，节假日除外；"
            "周末补差未核对，暂不说明。"
        ],
    ),
    StepSpec(
        order=7, key=STEP_ENDORSEMENT, name="口碑背书",
        allowed_fact_types=["statement"],
        required_conditions=[],
        transition="收尾建立信任",
        style="只讲有据可查的口碑，不编评价",
        examples=["住过的客人反馈都记在页面评价里，大家可以自行查看。"],
    ),
]

_CARD_STEPS = [
    StepSpec(
        order=1, key=STEP_WELCOME, name="欢迎开场",
        allowed_fact_types=["statement"],
        required_conditions=[],
        transition="先打招呼留人",
        style="口语、亲切",
        examples=["欢迎来到直播间，今天介绍这张文旅年卡包含的景区和用法。"],
    ),
    StepSpec(
        order=2, key=STEP_PAIN, name="痛点顾虑",
        allowed_fact_types=["statement", "limit"],
        required_conditions=[],
        transition="顺着顾虑讲",
        style="不夸大省心程度",
        examples=["周末出门不知道去哪玩，年卡覆盖的景区咱们一个个说。"],
    ),
    StepSpec(
        order=3, key=STEP_SELLING, name="卖点优势",
        allowed_fact_types=["rights", "statement"],
        required_conditions=[],
        transition="转到卖点",
        style="只讲卡面写明的权益",
        examples=["年卡覆盖名单以页面为准，每张卡的使用次数按卡面说明。"],
    ),
    StepSpec(
        order=4, key=STEP_USAGE, name="使用方式",
        allowed_fact_types=["limit", "date_range", "statement"],
        required_conditions=["核销方式", "适用日期"],
        transition="讲怎么入园使用",
        style="流程清楚",
        examples=["到景区入口出示年卡核销，有效期以卡面日期为准。"],
    ),
    StepSpec(
        order=5, key=STEP_MECHANISM, name="权益机制",
        allowed_fact_types=["rights", "date_range"],
        required_conditions=["包含景区", "适用日期"],
        transition="讲包含哪些景区",
        style="名单逐条列，不含的单独说明",
        examples=["卡内包含列出的景区，不含另收费项目；周一到周四可用，节假日除外。"],
    ),
    StepSpec(
        order=6, key=STEP_OFFER, name="上链接",
        allowed_fact_types=["price", "date_range", "limit"],
        required_conditions=["价格", "适用日期", "限制条件"],
        transition="标题本身不播，标题下正文保留",
        style="价格与单位绑定，条件不省略",
        examples=[
            "这张卡每份 268 元，周一到周四可用，节假日除外；"
            "周末补差未核对，暂不说明。"
        ],
    ),
    StepSpec(
        order=7, key=STEP_ENDORSEMENT, name="口碑背书",
        allowed_fact_types=["statement"],
        required_conditions=[],
        transition="收尾",
        style="不编好评",
        examples=["已购用户的评价都在页面上，大家可以自行查看。"],
    ),
]

TEMPLATES: dict[str, TemplateSpec] = {
    "hotel_v1": TemplateSpec(
        template_id="hotel_v1", version="v1", product_type="hotel", steps=_HOTEL_STEPS,
    ),
    "annual_card_v1": TemplateSpec(
        template_id="annual_card_v1", version="v1", product_type="annual_card", steps=_CARD_STEPS,
    ),
}


def get_template(template_id: str) -> TemplateSpec:
    """按 ID 取模板；未知 ID 抛 KeyError（调用方 C4 负责回 400）。"""
    if template_id not in TEMPLATES:
        raise KeyError(f"未知模板：{template_id}")
    return TEMPLATES[template_id]


def list_templates() -> list[TemplateSpec]:
    return list(TEMPLATES.values())
