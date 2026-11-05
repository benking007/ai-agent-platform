"""Compaction requests share the report phase allowance before provider I/O."""
import asyncio
import copy
from unittest.mock import AsyncMock, patch

import pytest

from app import agent_runtime as runtime
from app import mybot_transcript_compaction as compaction
from app.agent_runtime_context import mybot_history_evidence
from app.agent_types import _empty_usage
from test_mybot_runtime_budget import _answer, _context, _runtime
from test_mybot_transcript_compaction import budget


def remaining(allowance, used):
    return lambda: {key: max(0, allowance[key] - used[key]) for key in ("input_tokens", "output_tokens")}


@pytest.mark.parametrize("allowance", [
    {"input_tokens": 0, "output_tokens": 4096},
    {"input_tokens": 1, "output_tokens": 4096},
    {"input_tokens": 200000, "output_tokens": 0},
    {"input_tokens": 200000, "output_tokens": 255},
])
def test_phase_budget_shortage_skips_summary_before_model_and_keeps_source(allowance):
    source = [{"role": "assistant", "content": "完整历史事实600570，2026-10-30；禁止交易。" * 100}]
    original = copy.deepcopy(source)
    ctx, used = {}, {"input_tokens": 0, "output_tokens": 0}
    provider = AsyncMock(side_effect=AssertionError("No summary provider call is authorized"))
    with patch.object(compaction, "chat_completion", provider):
        result = asyncio.run(compaction.summarize_transcript(source, budget=budget(), model="synthetic",
            context=ctx, remaining_tokens=remaining(allowance, used)))
    assert result is None and source == original
    provider.assert_not_awaited()
    state = compaction.run_budget_state(ctx)
    assert state["summary_calls"] == 0 and state["summary_last_reason"] == "phase_token_budget"


def test_explicit_expired_final_deadline_is_not_replaced_by_later_hard_deadline():
    source = [{"role": "assistant", "content": "历史证据，保留原文。" * 100}]
    context = {"_final_deadline_monotonic": 0, "_hard_deadline_monotonic": float("inf")}
    provider = AsyncMock(side_effect=AssertionError("Expired final phase cannot call a model"))
    with patch.object(compaction, "chat_completion", provider):
        result = asyncio.run(compaction.summarize_transcript(source, budget=budget(), model="synthetic",
            context=context, final=True))
    assert result is None
    provider.assert_not_awaited()
    assert compaction.run_budget_state(context)["summary_calls"] == 0


def test_chunked_summary_rechecks_live_phase_usage_and_clamps_each_output_request():
    source = [{"role": "assistant", "content": "完整历史事实600570，2026-10-30；禁止交易。" * 2000}]
    original = copy.deepcopy(source)
    allowance = {"input_tokens": 500000, "output_tokens": 600}
    used = {"input_tokens": 0, "output_tokens": 0}
    requested = []
    async def provider(_model, messages, **kwargs):
        requested.append(kwargs["max_tokens"])
        assert runtime._request_input_bound(messages, None) <= allowance["input_tokens"] - used["input_tokens"]
        return {"content": "保留投资约束、来源和日期的有界摘要。", "finish_reason": "stop",
                "usage": {"input_tokens": 1000, "output_tokens": 200}}
    def add_usage(piece):
        for key in used:
            used[key] += piece[key]
    with patch.object(compaction, "chat_completion", side_effect=provider):
        result = asyncio.run(compaction.summarize_transcript(source, budget=budget(), model="synthetic",
            context={}, on_usage=add_usage, remaining_tokens=remaining(allowance, used)))
    assert result is None  # later chunks cannot be summarized with only 200 output tokens left
    assert requested == [600, 400] and used == {"input_tokens": 2000, "output_tokens": 400}
    assert source == original


def test_real_runtime_accounts_summary_usage_before_allocating_coding_output():
    ctx = _context(_regular_token_budget={"input_tokens": 500000, "output_tokens": 3000})
    history = [mybot_history_evidence("旧用户约束：禁止交易，必须保留来源与日期。" + "历史事实" * 5000),
               mybot_history_evidence("已核验现金流与偿债资料，2026-10-30。" + "分析材料" * 5000)]
    summaries, coding = [], []
    async def summarize(_model, messages, **kwargs):
        summaries.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
        assert kwargs["max_tokens"] == 3000 - 200 * (len(summaries) - 1)
        return {"content": "已确认来源与日期，未决事项仍需核验；禁止交易。", "finish_reason": "stop",
                "usage": {"input_tokens": 1000, "output_tokens": 200}}
    async def provider(_model, messages, **kwargs):
        coding.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
        assert kwargs["max_tokens"] == 3000 - 200 * len(summaries)
        return {**_answer("现金流资料支持有限结论，尚缺事项如实保留。"),
                "usage": {"input_tokens": 100, "output_tokens": 100}}
    # Rejecting the optional archive keeps the working history unchanged. Its
    # already-reported summary usage must still reduce this same coding call.
    with _runtime(provider), patch.object(compaction, "chat_completion", side_effect=summarize), \
            patch("app.mybot_tool_clearing.resolve_context_budget_settings", return_value=budget()), \
            patch("app.mybot_transcript_store.append_run_compaction", return_value=None):
        result = asyncio.run(runtime.run_agent("mybot_flash", "核验目前的现金流结论", context=ctx,
                                              history=history, tools_allowlist=[], max_iter=16))
    assert summaries and len(coding) == 1 and not result.error
    assert result.usage["input_tokens"] == len(summaries) * 1000 + 100
    assert result.usage["output_tokens"] == len(summaries) * 200 + 100
    assert result.usage["output_tokens"] <= 3000
    assert ctx["_regular_token_budget"] == {"input_tokens": 500000, "output_tokens": 3000}


def test_real_runtime_skips_compaction_and_coding_when_phase_input_is_exhausted():
    ctx = _context(_regular_token_budget={"input_tokens": 0, "output_tokens": 3000})
    history = [mybot_history_evidence("旧研究事实。" * 6000), mybot_history_evidence("最近研究资料。" * 6000)]
    summaries = AsyncMock(side_effect=AssertionError("Summary must be refused before provider I/O"))
    coding = AsyncMock(side_effect=AssertionError("Coding must also remain blocked"))
    with _runtime(coding), patch.object(compaction, "chat_completion", summaries), \
            patch("app.mybot_tool_clearing.resolve_context_budget_settings", return_value=budget()):
        result = asyncio.run(runtime.run_agent("mybot_flash", "核验现金流", context=ctx,
                                              history=history, tools_allowlist=[], max_iter=16))
    summaries.assert_not_awaited()
    coding.assert_not_awaited()
    assert result.error and compaction.run_budget_state(ctx)["summary_calls"] == 0
    assert result.usage["input_tokens"] == result.usage["output_tokens"] == 0
