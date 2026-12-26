"""External capability contract; local Q&A delegates to the configured LLM gateway."""
from __future__ import annotations

import logging
from typing import Any, Protocol, runtime_checkable

from ..core.config import Settings
from .llm import LLMGateway, LLMResult

log = logging.getLogger("ailive.platform")


@runtime_checkable
class PlatformCapabilities(Protocol):
    """Liora 需要从外部平台获得的能力。

    三种能力对应当前三个真实痛点：
      answer_question —— 库外问题的应答（当前 mock LLM 只能播模板句）；
      lookup_business_data —— 业务数据查询（房态、商品、订单等，用于话术变量）；
      notify —— 事件通知（开播、异常、播报质量告警）。
    """

    name: str

    async def answer_question(
        self,
        *,
        industry: str,
        role: str,
        trigger: str,
        context: list[str],
        variables: dict[str, str],
        max_candidates: int = 3,
    ) -> LLMResult: ...

    async def lookup_business_data(self, key: str) -> dict[str, Any]: ...

    async def notify(self, *, task_id: int, event: str, payload: dict[str, Any]) -> bool: ...


class LocalPlatformCapabilities:
    """默认实现：不引入任何新行为。

    answer_question 原样转调 LLMGateway；另两项当前系统没有对应外部数据源，
    返回空结果，调用方按「无数据」处理即可。
    """

    name = "local"

    def __init__(self, settings: Settings, llm: LLMGateway) -> None:
        self.settings = settings
        self.llm = llm

    async def answer_question(
        self,
        *,
        industry: str,
        role: str,
        trigger: str,
        context: list[str],
        variables: dict[str, str],
        max_candidates: int = 3,
    ) -> LLMResult:
        return await self.llm.generate_scripts(
            industry=industry,
            role=role,
            trigger=trigger,
            context=context,
            variables=variables,
            max_candidates=max_candidates,
        )

    async def lookup_business_data(self, key: str) -> dict[str, Any]:
        return {}

    async def notify(self, *, task_id: int, event: str, payload: dict[str, Any]) -> bool:
        return False


def build_platform_capabilities(settings: Settings, llm: LLMGateway) -> PlatformCapabilities:
    # Register your separately authorized business adapter here. Stock answer and
    # rewrite providers are real clients selected by the gateway configuration.
    return LocalPlatformCapabilities(settings, llm)
