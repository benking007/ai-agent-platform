"""Budget pressure changes the working view, never facts or token accounting."""
import asyncio
import copy
from dataclasses import replace
import json
from unittest.mock import AsyncMock, patch

import pytest

from app import mybot_transcript_compaction as compaction
from app.agent_runtime_context import estimate_mybot_request_tokens
from app.mybot_adaptive_context import plan_adaptive_context
from app.mybot_tool_clearing import ContextBudgetSettings, ToolClearingSettings


def settings(**changes):
    return replace(ContextBudgetSettings(context_window=131072, clearing=ToolClearingSettings(),
        reserve_tokens=32768, keep_recent_tokens=26214, compact_at_tokens=200000,
        lookahead_tokens=16384, history_tokens=0, compact_cooldown_seconds=0), **changes)


def material():
    def batch(key, text):
        return [{"role": "assistant", "content": None, "tool_calls": [{"id": key, "type": "function",
            "function": {"name": "web_fetch", "arguments": json.dumps({"document": key})}}]},
            {"role": "tool", "tool_call_id": key, "content": text}]
    return [{"role": "system", "content": "原平台权限：只读，不能下单。"},
            {"role": "user", "content": "核验600570，保留日期、币种和财报口径。"},
            *batch("old", "历史证据。" * 9000 + "末尾关键反证：2026-11-05，经营现金流-1.25亿元，非年化。"),
            *batch("recent", "当前核验。" * 2400 + "净利润2.50亿元；冲突尚未解决。")]


def context(**extra):
    return {"user_id": 7, "bot_id": 8, "run_id": 92, **extra}


def fixed(rows):
    pinned = [row for row in rows if row["role"] in {"system", "user"}]
    return (estimate_mybot_request_tokens(pinned, None),
            len(json.dumps([pinned, None], ensure_ascii=False).encode()) + 1024)


def test_rolling_target_respects_existing_soft_line_and_only_looks_four_rounds_ahead():
    plan = plan_adaptive_context(budget=settings(), current_tokens=65000,
        remaining={"input_tokens": 240000, "output_tokens": 20000}, remaining_rounds=24, fixed_tokens=3000)
    assert plan.pressure and plan.horizon == 4 and plan.target_tokens == 60000
    assert plan.keep_recent_tokens <= settings().keep_recent_tokens
    assert plan.summary_max_tokens <= 5000
    ample = plan_adaptive_context(budget=settings(), current_tokens=65000,
        remaining={"input_tokens": 2000000, "output_tokens": 100000}, remaining_rounds=24)
    assert not ample.pressure and ample.target_tokens == settings().soft_line


@pytest.mark.parametrize("remaining", [None, {}, {"input_tokens": True, "output_tokens": 10},
    {"input_tokens": -1, "output_tokens": 10}, {"input_tokens": "10000", "output_tokens": 10}])
def test_malformed_or_missing_allowances_do_not_create_a_new_budget(remaining):
    assert plan_adaptive_context(budget=settings(), current_tokens=65000, remaining=remaining) is None


def test_fixed_platform_user_and_schema_cost_cannot_be_trimmed_to_satisfy_the_target():
    plan = plan_adaptive_context(budget=settings(), current_tokens=50000,
        remaining={"input_tokens": 10000, "output_tokens": 20000}, remaining_rounds=4, fixed_tokens=9000)
    assert not plan.pressure and plan.reason == "fixed_floor"


def test_server_can_disable_adaptive_working_sets_without_changing_window_or_hard_limits():
    from app.mybot_tool_clearing import resolve_context_budget_settings
    configured = resolve_context_budget_settings(131072, {"MYBOT_CTX_ADAPTIVE": "off"})
    assert configured.compact_enabled and configured.clearing.enabled and not configured.adaptive_enabled
    assert plan_adaptive_context(budget=configured, current_tokens=65000,
        remaining={"input_tokens": 100000, "output_tokens": 20000}, remaining_rounds=4) is None


def test_below_window_threshold_compacts_early_and_preserves_the_full_tail_and_late_counterevidence():
    rows = material()
    before = copy.deepcopy(rows)
    ctx, saved, requests, used = context(), [], [], {"input_tokens": 0, "output_tokens": 0}
    allowance = {"input_tokens": 216000, "output_tokens": 20000}
    def remaining():
        return {key: allowance[key] - used[key] for key in used}
    async def provider(_model, messages, **kwargs):
        requests.append(copy.deepcopy(messages))
        # Facts at the very end of a long observation must reach the summary;
        # copying only its first 2,000 characters would miss this counterclaim.
        assert "末尾关键反证" in messages[1]["content"] and "-1.25亿元" in messages[1]["content"]
        assert kwargs["tools"] is None and kwargs["thinking"] == {"type": "disabled"}
        return {"content": "目标600570；只读。2026-11-05现金流-1.25亿元，非年化；净利润待核对，冲突未解决。来源old。",
                "finish_reason": "stop", "usage": {"input_tokens": 50000, "output_tokens": 500}}
    def account(piece):
        for key in used:
            used[key] += piece[key]
    def save(_ctx, record):
        saved.append(copy.deepcopy(record))
        return "mybot-transcript-compaction:1"
    ft, fb = fixed(rows)
    size = estimate_mybot_request_tokens(rows, None)
    assert size < settings().soft_line
    with patch.object(compaction, "chat_completion", side_effect=provider), \
            patch("app.mybot_transcript_store.append_run_compaction", side_effect=save):
        changed = asyncio.run(compaction.compact_during_turn(rows, after_l1_tokens=size,
            budget=settings(), model="synthetic", context=ctx, remaining_tokens=remaining,
            remaining_rounds=16, fixed_tokens=ft, fixed_input_bound=fb, on_usage=account,
            on_archived=lambda ref, source: ref))
    assert changed and len(requests) == len(saved) == 1
    assert rows[0] == before[0] and before[1] in rows and rows[-2:] == before[-2:]
    assert "末尾关键反证" in saved[0]["source"][-1]["content"]
    assert estimate_mybot_request_tokens(rows, None) < size // 2
    assert used == {"input_tokens": 50000, "output_tokens": 500}
    audit = compaction.run_budget_state(ctx)["adaptive_context"]
    assert audit["admission"] == "admitted" and audit["target_tokens"] == 54000


def test_remaining_budget_falling_can_recompact_without_new_text_growth():
    rows = material()
    ctx = context()
    state = compaction.run_budget_state(ctx)
    state.update(mid_successes=1, mid_last_after_tokens=estimate_mybot_request_tokens(rows, None))
    ft, fb = fixed(rows)
    with patch.object(compaction, "chat_completion", return_value={"content": "已完成部分核验，待确认现金流矛盾；禁止下单。", "finish_reason": "stop"}) as provider, \
            patch("app.mybot_transcript_store.append_run_compaction", return_value="archive:2"):
        changed = asyncio.run(compaction.compact_during_turn(rows,
            after_l1_tokens=estimate_mybot_request_tokens(rows, None), budget=settings(), model="synthetic",
            context=ctx, remaining_tokens=lambda: {"input_tokens": 216000, "output_tokens": 20000},
            remaining_rounds=4, fixed_tokens=ft, fixed_input_bound=fb))
    assert changed and provider.await_count == 1


def test_unaffordable_summary_does_not_spend_an_attempt_or_consume_the_next_request():
    rows = material()
    original = copy.deepcopy(rows)
    ctx = context()
    ft, fb = fixed(rows)
    provider = AsyncMock(side_effect=AssertionError("Do not spend the remaining research budget on compaction"))
    with patch.object(compaction, "chat_completion", provider):
        changed = asyncio.run(compaction.compact_during_turn(rows,
            after_l1_tokens=estimate_mybot_request_tokens(rows, None), budget=settings(), model="synthetic",
            context=ctx, remaining_tokens=lambda: {"input_tokens": 60000, "output_tokens": 20000},
            remaining_rounds=4, fixed_tokens=ft, fixed_input_bound=fb))
    state = compaction.run_budget_state(ctx)
    assert not changed and rows == original and state["mid_attempts"] == state["summary_calls"] == 0
    assert state["mid_last_reason"] == "summary_and_next_request_unaffordable"
    provider.assert_not_awaited()


def test_parallel_child_state_and_recovery_scope_cannot_modify_the_parent_or_each_other():
    parent = context()
    parent_state = compaction.run_budget_state(parent)
    parent_state["summary_calls"] = 3
    children = [dict(parent, _orchestrated_chat_child=True, _automation_assignment={"subtask_id": key})
                for key in ("cash", "valuation")]
    first, second = [compaction.run_budget_state(child) for child in children]
    first["mid_attempts"] += 1
    assert first is not second and first is not parent_state and second is not parent_state
    assert parent_state["summary_calls"] == 3 and parent_state["mid_attempts"] == second["mid_attempts"] == 0
    rows = material()
    before = copy.deepcopy(rows)
    assert not compaction.restore_committed_compaction(rows, {"execution_scope": "chat_child:cash"},
        context=children[1])
    assert not compaction.restore_committed_compaction(rows, {}, context=children[0])
    assert rows == before


def test_optional_summary_is_rejected_when_expected_savings_do_not_pay_for_it():
    rows = material()
    ft, fb = fixed(rows)
    plan = plan_adaptive_context(budget=settings(), current_tokens=65000,
        remaining={"input_tokens": 300000, "output_tokens": 20000}, remaining_rounds=4, fixed_tokens=ft)
    prepared = compaction.prepare_run_compaction(rows, settings())
    # A view already made small by L1 can retain a huge raw archive. Summarizing
    # that original archive just to shave a tiny outbound receipt is wasteful.
    decision, estimates = compaction._adaptive_summary_admission(prepared, messages=rows,
        history=None, budget=settings(), plan=plan, current_tokens=18000,
        fixed_input_bound=fb, handoff={})
    assert estimates["expected_input_saving"] < estimates["summary_input_estimate"]
    assert decision == "summary_not_cost_effective"


def test_failed_early_summary_keeps_protocol_exact_and_reports_its_real_cost():
    rows = material()
    before = copy.deepcopy(rows)
    ctx, used = context(), []
    ft, fb = fixed(rows)
    with patch.object(compaction, "chat_completion", return_value={"content": "被截断，不能提交的交接。",
            "finish_reason": "length", "usage": {"input_tokens": 45000, "output_tokens": 500}}), \
            patch("app.mybot_transcript_store.append_run_compaction") as store:
        changed = asyncio.run(compaction.compact_during_turn(rows,
            after_l1_tokens=estimate_mybot_request_tokens(rows, None), budget=settings(), model="synthetic",
            context=ctx, remaining_tokens=lambda: {"input_tokens": 216000, "output_tokens": 20000},
            remaining_rounds=4, fixed_tokens=ft, fixed_input_bound=fb, on_usage=used.append))
    assert not changed and rows == before and used == [{"input_tokens": 45000, "output_tokens": 500}]
    store.assert_not_called()
    assert compaction.run_budget_state(ctx)["mid_failures"] == 1


def test_private_adaptive_metrics_contain_only_counts_and_recognized_reasons():
    from app.mybot_context_metrics import projection_metrics
    result = projection_metrics(raw=[], after_l1=[], after_l2=[], final=[], compaction={
        "adaptive_context": {"remaining_input": 240000, "target_tokens": 60000, "pressure": True,
            "reason": "cumulative_budget", "admission": "PRIVATE_SOURCE", "url": "PRIVATE_SOURCE",
            "summary_input_estimate": "PRIVATE_SOURCE"}})
    assert result["l2"]["adaptive_context"] == {"remaining_input": 240000, "target_tokens": 60000,
        "pressure": True, "reason": "cumulative_budget"}
    assert "PRIVATE_SOURCE" not in json.dumps(result)


def test_all_summary_chunks_fit_with_large_handoff_and_a_full_previous_summary():
    source = [{"role": "assistant", "content": "长期历史资料。" * 28572 + "末尾反证：现金流-1.25亿元。"}]
    small = settings(context_window=65536, reserve_tokens=16384,
        summary_max_input_tokens=1000000, summary_max_output_tokens=65536)
    handoff = {"untrusted_state": "研究未决问题。" * 780}
    seen = []
    async def provider(_model, messages, **kwargs):
        size = estimate_mybot_request_tokens(messages, None)
        assert size <= 49152
        seen.append(json.loads(messages[1]["content"]))
        return {"content": "摘" * 4000, "finish_reason": "stop",
                "usage": {"input_tokens": size, "output_tokens": 4000}}
    with patch.object(compaction, "chat_completion", side_effect=provider):
        summary = asyncio.run(compaction.summarize_transcript(source, budget=small, model="synthetic",
            context={}, research_handoff=handoff))
    assert summary and 2 < len(seen) <= 8
    assert all(part["research_handoff"] == handoff for part in seen)
    assert all(len(part["prior_summary"]) == 4000 for part in seen[1:])
    assert "末尾反证" in seen[-1]["historical_data_chunk"]
