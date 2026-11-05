"""Plan a smaller working context from an existing, unmodified token allowance.

This is a compression hint, never a new budget or an authorization decision.
The runtime still admits the complete outbound request against its hard ledger.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .mybot_tool_clearing import ContextBudgetSettings


@dataclass(frozen=True)
class AdaptiveContextPlan:
    remaining_input: int
    remaining_output: int
    horizon: int
    fixed_tokens: int
    target_tokens: int
    keep_recent_tokens: int
    summary_max_tokens: int
    pressure: bool
    reason: str

    def audit(self) -> dict:
        # Numbers and server-owned reason labels only, never evidence content.
        return dict(vars(self))


def plan_adaptive_context(*, budget: ContextBudgetSettings, current_tokens: int,
                          remaining: Mapping | None, remaining_rounds: int = 1,
                          fixed_tokens: int = 0) -> AdaptiveContextPlan | None:
    if not budget.adaptive_enabled:
        return None
    if not isinstance(remaining, Mapping) or any(
        type(remaining.get(key)) is not int or remaining[key] < 0
        for key in ("input_tokens", "output_tokens")
    ):
        return None
    inp, out = remaining["input_tokens"], remaining["output_tokens"]
    # A short rolling horizon avoids dividing by all 16/24 allowed rounds and
    # compressing useful context before any evidence has even been collected.
    horizon = min(4, max(1, remaining_rounds)) if type(remaining_rounds) is int else 1
    fixed = max(0, fixed_tokens) if type(fixed_tokens) is int else 0
    target = min(budget.soft_line, inp // horizon)
    room = max(0, target - fixed)
    reason = "below_target"
    pressure = current_tokens > target and target < budget.soft_line
    if not inp or out < 1024:
        pressure, reason = False, "insufficient_allowance"
    elif room < 2048:
        # System/schema/current request are never trimmed to meet a target.
        pressure, reason = False, "fixed_floor"
    elif pressure:
        reason = "cumulative_budget"
    return AdaptiveContextPlan(
        inp, out, horizon, fixed, target,
        min(budget.keep_recent_tokens, max(1024, room // 2)),
        min(4096, max(256, room // 4), max(256, out // 4)),
        pressure, reason,
    )
