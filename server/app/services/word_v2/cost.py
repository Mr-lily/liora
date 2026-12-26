"""预算记账（C4，零模型、不发真实请求）。

纪律（冻结契约第 5 节 / 任务卡 T-013 第 2 节）：

- 默认规则导入：模型费用 ￥0.00/次，不产生任何 TTS 费；新提交不自动合成。
- 可选离线抽取/起草（本轮**不实现任何真实模型调用**，只做记账 + 可注入的假调用方）：
  - 整份最多 **6 个实际请求**（含重试与单条重生成）；
  - 单次 8 秒、后台主动处理 120 秒上限（不计排队、人等人）；
  - 整份累计输入 12,000 / 输出 2,400 token；
  - 审批前展示向上取整的 ￥0.05/份上限；供应商/模型/费率核不实时关闭付费入口。
- 重试：只对「明确未执行」或「有可靠幂等保障」的暂时错误重试**一次**；
  「未知是否计费」的错误保留预算，**不自动重发**。
- 不能可靠给出上界就不发。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

# ---- 硬性上限 ----
MAX_REQUESTS = 6
SINGLE_TIMEOUT_SECONDS = 8
BACKGROUND_TIMEOUT_SECONDS = 120
MAX_INPUT_TOKENS = 12_000
MAX_OUTPUT_TOKENS = 2_400

# 费率（DeepSeek 官方人民币口径：高峰未缓存输入 ￥2/百万 token、输出 ￥8/百万 token）
# 仅用于本地记账估算；供应商、模型、币种或费率变了或核不实，关闭付费入口，不用占位价下单。
PRICE_PER_M_INPUT_CNY = 2.0
PRICE_PER_M_OUTPUT_CNY = 8.0
# 每份审批前展示的费用上限（向上取整到分）
PER_JOB_CAP_CNY = 0.05

# ---- 一次调用的计费/失败状态 ----
CALL_OK = "ok"
# 明确未执行，或有可靠幂等保障的暂时错误：允许重试一次
CALL_RETRYABLE = "retryable"
# 未知是否计费：保留预算，不自动重发
CALL_UNKNOWN_BILLING = "unknown_billing"
CALL_FAILED = "failed"

_RETRYABLE_STATUSES = {CALL_RETRYABLE}


class BudgetExhaustedError(RuntimeError):
    """预算或次数/ token 上限已尽；不再发起调用。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class CallUsage:
    """一次可注入调用方返回的计费量与结果状态。"""

    input_tokens: int = 0
    output_tokens: int = 0
    status: str = CALL_OK
    note: str = ""


@dataclass
class BudgetLedger:
    """单任务预算台账。可序列化进 ``WordImportJob.cost``。"""

    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    amount_cny: float = 0.0
    budget_exhausted: bool = False
    retries_used: int = 0
    # 已知被保留但结果未知计费的估算量（不自动重发）
    reserved_input_tokens: int = 0
    reserved_output_tokens: int = 0
    notes: list[str] = field(default_factory=list)

    # ------------------------------------------------------------ 序列化

    def to_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "amount_cny": round(self.amount_cny, 4),
            "budget_exhausted": self.budget_exhausted,
            "retries_used": self.retries_used,
            "reserved_input_tokens": self.reserved_input_tokens,
            "reserved_output_tokens": self.reserved_output_tokens,
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "BudgetLedger":
        data = data or {}
        return cls(
            requests=int(data.get("requests", 0)),
            input_tokens=int(data.get("input_tokens", 0)),
            output_tokens=int(data.get("output_tokens", 0)),
            amount_cny=float(data.get("amount_cny", 0.0)),
            budget_exhausted=bool(data.get("budget_exhausted", False)),
            retries_used=int(data.get("retries_used", 0)),
            reserved_input_tokens=int(data.get("reserved_input_tokens", 0)),
            reserved_output_tokens=int(data.get("reserved_output_tokens", 0)),
            notes=list(data.get("notes", [])),
        )

    # ------------------------------------------------------------ 上界与记账

    @property
    def cap_cny(self) -> float:
        """每份审批前展示的费用上限（￥0.05/份）。"""
        return PER_JOB_CAP_CNY

    @property
    def raw_amount_cny(self) -> float:
        """按实际计量估算的费用（未取整）；展示口径见 ``cap_cny``。"""
        return (
            self.input_tokens * PRICE_PER_M_INPUT_CNY / 1_000_000
            + self.output_tokens * PRICE_PER_M_OUTPUT_CNY / 1_000_000
        )

    def remaining_tokens(self) -> tuple[int, int]:
        return (
            max(0, MAX_INPUT_TOKENS - self.input_tokens - self.reserved_input_tokens),
            max(0, MAX_OUTPUT_TOKENS - self.output_tokens - self.reserved_output_tokens),
        )

    def can_call(self) -> tuple[bool, str]:
        """发调用前的上界检查：次数 / 输入输出 token / 费用上限任一耗尽即拒绝。"""
        if self.requests >= MAX_REQUESTS:
            return False, f"请求次数已达上限（{MAX_REQUESTS}）"
        in_left, out_left = self.remaining_tokens()
        if in_left <= 0:
            return False, "输入 token 已达上限"
        if out_left <= 0:
            return False, "输出 token 已达上限"
        if self.raw_amount_cny >= PER_JOB_CAP_CNY:
            return False, "费用已达每份上限"
        if self.budget_exhausted:
            return False, "预算已耗尽"
        return True, ""

    def _mark_exhausted_if_needed(self) -> None:
        in_left, out_left = self.remaining_tokens()
        if (
            self.requests >= MAX_REQUESTS
            or in_left <= 0
            or out_left <= 0
            or self.raw_amount_cny >= PER_JOB_CAP_CNY
        ):
            self.budget_exhausted = True

    def record(self, usage: CallUsage) -> None:
        """登记一次实际调用的计量；触发上限即标记预算耗尽。"""
        self.requests += 1
        self.input_tokens += max(0, int(usage.input_tokens))
        self.output_tokens += max(0, int(usage.output_tokens))
        self.amount_cny = round(self.raw_amount_cny, 4)
        if usage.note:
            self.notes.append(usage.note)
        self._mark_exhausted_if_needed()

    def reserve_unknown(self, est_input: int, est_output: int) -> None:
        """结果未知是否计费：按估算量保留预算，不自动重发。"""
        self.reserved_input_tokens += max(0, int(est_input))
        self.reserved_output_tokens += max(0, int(est_output))
        self._mark_exhausted_if_needed()


def estimate_cap_cny() -> float:
    """审批前展示的每份费用上限（向上取整到分，￥0.05）。"""
    return math.ceil(PER_JOB_CAP_CNY * 100) / 100


def run_with_budget(
    ledger: BudgetLedger,
    caller: Callable[[dict[str, Any]], CallUsage],
    payload: dict[str, Any],
    *,
    est_input_tokens: int = 0,
    est_output_tokens: int = 0,
) -> CallUsage:
    """在预算护栏内执行一次可注入调用；按纪律决定是否重试。

    - 调用前 ``can_call`` 不通过 → 抛 :class:`BudgetExhaustedError`，不发请求。
    - ``retryable``：仅在尚未重试过时重试一次；重试仍占请求次数。
    - ``unknown_billing``：保留估算预算，不重发。
    - 其余失败状态：记账后原样返回，不自动重发。
    """
    ok, reason = ledger.can_call()
    if not ok:
        raise BudgetExhaustedError(reason)

    usage = caller(payload)
    ledger.record(usage)

    if usage.status in _RETRYABLE_STATUSES and ledger.retries_used < 1:
        can_retry, retry_reason = ledger.can_call()
        if can_retry:
            ledger.retries_used += 1
            retry_usage = caller(payload)
            ledger.record(retry_usage)
            return retry_usage
        ledger.notes.append(f"可重试但预算不足，未重发：{retry_reason}")
    elif usage.status == CALL_UNKNOWN_BILLING:
        ledger.reserve_unknown(est_input_tokens, est_output_tokens)
        ledger.notes.append("结果未知是否计费，保留预算，未自动重发")

    return usage
