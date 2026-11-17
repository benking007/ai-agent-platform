"""Real agent loops exercise adaptive projection with isolated model/storage I/O."""
import asyncio
import copy
import json
from unittest.mock import AsyncMock, patch

from app import agent_runtime as runtime
from app import mybot_transcript_compaction as compaction
from app.agent_runtime_context import estimate_mybot_request_tokens, mybot_history_evidence
from app.mybot_turn_budget import TurnBudget, TurnBudgetLimits
from test_mybot_runtime_budget import _answer, _context, _runtime
from test_mybot_transcript_compaction import budget


def schema():
    return {"type": "function", "function": {"name": "agim_now", "description": "读取公开时间",
        "parameters": {"type": "object", "properties": {"sequence": {"type": "integer"}}}}}


def test_remaining_intersects_raw_regular_child_and_unknown_ledger_exposure():
    ledger = TurnBudget(limits=TurnBudgetLimits(input_tokens=100000, output_tokens=10000,
        final_input_tokens=20000, final_output_tokens=2000))
    step = ledger.begin_step()
    unknown = ledger.reserve_attempt(step_id=step, input_tokens=30000, max_output_tokens=1000, model="synthetic")
    ledger.settle_attempt(unknown["attempt_id"], None)
    snapshot = ledger.snapshot()
    ctx = {"_regular_token_budget": {"input_tokens": 90000, "output_tokens": 9000},
           "_child_token_budget": {"input_tokens": 80000, "output_tokens": 8000,
               "final_input_reserve": 10000, "final_output_reserve": 1000, "cache_discount_percent": 100}}
    used = {"input_tokens": 10000, "output_tokens": 500, "cached_input_tokens": 10000}
    baseline = dict(used)
    assert snapshot["unknown_usage_attempts"] == 1
    assert runtime._compaction_remaining_tokens(ctx, used, turn_snapshot=snapshot,
        usage_at_snapshot=baseline) == {"input_tokens": 50000, "output_tokens": 6500}
    used.update(input_tokens=12000, output_tokens=700)
    assert runtime._compaction_remaining_tokens(ctx, used, turn_snapshot=snapshot,
        usage_at_snapshot=baseline) == {"input_tokens": 48000, "output_tokens": 6300}
    assert runtime._compaction_remaining_tokens(ctx, used, final=True,
        turn_snapshot=snapshot, usage_at_snapshot=baseline, turn_final=True) == {
            "input_tokens": 68000, "output_tokens": 7300}
    assert ledger.snapshot()["input_token_exposure"] == 30000


def test_no_allowance_returns_no_dynamic_hint_and_zero_remains_zero():
    assert runtime._compaction_remaining_tokens({}, {}) is None
    assert runtime._compaction_remaining_tokens({"_regular_token_budget": {
        "input_tokens": 0, "output_tokens": 0}}, {}) == {"input_tokens": 0, "output_tokens": 0}


def test_runtime_passes_complete_fixed_floor_and_live_remaining_rounds():
    calls, captured_tools = [], []
    history = [mybot_history_evidence("旧用户记录不属于固定成本" * 50)]
    prompt, system = "当前用户原文与硬约束，不允许交易。", "完整平台约束。" * 100
    ctx = _context(_regular_token_budget={"input_tokens": 300000, "output_tokens": 10000,
        "final_input_reserve": 80000, "final_output_reserve": 2000})
    async def observe(messages, **kwargs):
        calls.append(kwargs)
        assert kwargs["remaining_tokens"]() == {"input_tokens": 220000, "output_tokens": 8000}
        expected = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        assert kwargs["fixed_tokens"] == estimate_mybot_request_tokens(expected, captured_tools[0])
        return False
    from app.mybot_request_context import MybotRequestContext
    original_payload = MybotRequestContext.payload
    def payload(self):
        result = original_payload(self)
        if not captured_tools:
            captured_tools.append(copy.deepcopy(result))
        return result
    with _runtime(lambda *_args, **_kwargs: _answer(), system=system, tools=[schema()]), \
            patch.object(compaction, "compact_during_turn", side_effect=observe), \
            patch.object(MybotRequestContext, "payload", payload):
        result = asyncio.run(runtime.run_agent("mybot_flash", prompt, context=ctx,
            history=history, tools_allowlist=["agim_now"], max_iter=9))
    assert not result.error and calls[0]["remaining_rounds"] == 9
    assert calls[0]["fixed_input_bound"] > calls[0]["fixed_tokens"]
    assert "旧用户记录" in history[0]["content"]


def test_cumulative_pressure_clears_recoverable_results_below_window_without_summary_cost():
    async def replay(adaptive_enabled):
        requests = []
        summaries = AsyncMock(side_effect=AssertionError("Paid summary is unnecessary for recoverable old results"))
        async def provider(_model, messages, **kwargs):
            requests.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
            response = {"content": "完成核验，保留可核验结论。", "finish_reason": "stop", "tool_calls": None}
            if len(requests) <= 3:
                response.update(content="核对下一份资料", finish_reason="tool_calls", tool_calls=[{
                    "id": f"call-{len(requests)}", "type": "function", "function": {
                        "name": "agim_now", "arguments": json.dumps({"sequence": len(requests)})}}])
            return {**response, "usage": {"input_tokens": 40000, "output_tokens": 100}}
        ctx = _context(_regular_token_budget={"input_tokens": 250000, "output_tokens": 10000})
        with _runtime(provider, tools=[schema()]), \
                patch("app.config.MYBOT_CTX_ADAPTIVE", adaptive_enabled), \
                patch.object(runtime, "_run_handler", new=AsyncMock(return_value=("可核验资料" * 2000, None))), \
                patch.object(compaction, "chat_completion", summaries):
            result = await runtime.run_agent("mybot_flash", "请按来源逐项核验", context=ctx,
                tools_allowlist=["agim_now"], max_iter=16)
        summaries.assert_not_awaited()
        assert not result.error and len(requests) == 4
        assert result.usage["input_tokens"] == 160000
        return requests, ctx
    baseline, _ = asyncio.run(replay(False))
    adaptive, ctx = asyncio.run(replay(True))
    baseline_cost = sum(estimate_mybot_request_tokens(m, k.get("tools")) for m, k in baseline)
    adaptive_cost = sum(estimate_mybot_request_tokens(m, k.get("tools")) for m, k in adaptive)
    assert adaptive_cost < baseline_cost
    assert any("已归档" in json.dumps(messages, ensure_ascii=False) for messages, _ in adaptive)
    assert ctx["_mybot_context_budget"]["adaptive_context"] is not None


def test_executor_child_compacts_its_copied_history_and_keeps_parent_state():
    parent_state = {"owner": [7, 8, 92], "execution_scope": "main", "records": [{"summary": "parent-only"}]}
    parent = _context(user_id=7, bot_id=8, run_id=92, _mybot_transcript_budget_state=parent_state)
    child = {**parent, "_orchestrated_chat_child": True,
        "_automation_assignment": {"subtask_id": "cashflow-child"},
        "_regular_token_budget": {"input_tokens": 500000, "output_tokens": 10000},
        "_child_token_budget": {"input_tokens": 500000, "output_tokens": 10000,
            "final_input_reserve": 100000, "final_output_reserve": 2000, "cache_discount_percent": 100}}
    history = [mybot_history_evidence("历史完整约束，600570、2026-10-30、现金流。" * 700),
               mybot_history_evidence("最近研究记录，不得交易。" * 700)]
    original_history, original_parent = copy.deepcopy(history), copy.deepcopy(parent_state)
    summaries, provider_messages = [], []
    async def summarize(_model, messages, **kwargs):
        summaries.append(copy.deepcopy(messages))
        return {"content": "已核验600570于2026-10-30的现金流，尚缺来源复核；不得交易。",
                "finish_reason": "stop", "usage": {"input_tokens": 1000, "output_tokens": 100}}
    async def provider(_model, messages, **kwargs):
        provider_messages.append(copy.deepcopy(messages))
        body = {"schema_version": 1, "status": "partial", "coverage": {
            "covered_dimensions": ["现金流"], "missing_dimensions": []}, "summary": "已核验现金流。",
            "claims": [{"dimension": "现金流", "kind": "research_finding", "statement": "现金流充裕。",
                        "source_tools": ["agim_now"]}], "gaps": []}
        return {**_answer(json.dumps(body, ensure_ascii=False)),
                "usage": {"input_tokens": 100, "output_tokens": 100}}
    with _runtime(provider), patch.object(compaction, "chat_completion", side_effect=summarize), \
            patch("app.mybot_tool_clearing.resolve_context_budget_settings", return_value=budget()), \
            patch("app.mybot_transcript_store.append_run_compaction", return_value="stored:child"):
        result = asyncio.run(runtime.run_agent("mybot_flash", "核验现金流", role="executor", context=child,
            history=history, tools_allowlist=[], max_iter=8))
    assert summaries and not result.error
    assert history == original_history and parent_state == original_parent
    assert child[compaction.STATE_KEY] is not parent_state
    assert child[compaction.STATE_KEY]["execution_scope"] == "chat_child:cashflow-child"
    assert child[compaction.STATE_KEY]["mid_successes"] == 1
    assert result.usage["input_tokens"] == 1000 * len(summaries) + 100
    assert "600570" in json.dumps(provider_messages, ensure_ascii=False)


def test_child_projected_request_still_fails_closed_when_fixed_input_exceeds_allowance():
    ctx = _context(_orchestrated_chat_child=True, _automation_assignment={"subtask_id": "too-small"},
        _child_token_budget={"input_tokens": 1000, "output_tokens": 2000,
            "final_input_reserve": 100, "final_output_reserve": 500, "cache_discount_percent": 100})
    provider = AsyncMock(side_effect=AssertionError("Hard child allowance must remain enforced"))
    with _runtime(provider, system="不可裁剪的固定平台约束。" * 300), \
            patch("app.points.get_balance", return_value=100), patch("app.points.balance_floor", return_value=0):
        result = asyncio.run(runtime.run_agent("mybot_flash", "核验现金流", role="executor", context=ctx,
            tools_allowlist=[], max_iter=8))
    provider.assert_not_awaited()
    assert result.usage["input_tokens"] == 0
    assert json.loads(result.answer)["status"] == "partial"


def test_delegated_child_final_handoff_cannot_unlock_shared_turn_final_reserve():
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app import mybot_turn_budget

    ledger = TurnBudget(limits=TurnBudgetLimits(input_tokens=100000, output_tokens=10000,
        final_input_tokens=20000, final_output_tokens=2000))
    executor = SimpleNamespace(delegated=True, controller=SimpleNamespace(snapshot=lambda: {"tasks": []}),
        select_task=lambda: object(), instruction=lambda: "核验本子任务，不得动用父级成稿额度。",
        mount=Mock(), public_answer="")
    ctx = _context(_orchestrated_chat_child=True, _mybot_turn_subtask=True,
        _automation_assignment={"subtask_id": "shared-child"},
        _regular_token_budget={"input_tokens": 500000, "output_tokens": 10000},
        _child_token_budget={"input_tokens": 500000, "output_tokens": 10000,
            "final_input_reserve": 100000, "final_output_reserve": 2000, "cache_discount_percent": 100})
    compact_calls, provider_calls = [], []
    async def observe(messages, **kwargs):
        compact_calls.append({"global_final": kwargs["final"],
            "rounds": kwargs["remaining_rounds"], "remaining": kwargs["remaining_tokens"]()})
        return False
    async def provider(_model, messages, **kwargs):
        provider_calls.append(copy.deepcopy(kwargs))
        text = "尚需核验，不能结束。" if len(provider_calls) == 1 else json.dumps({
            "schema_version": 1, "status": "partial", "summary": "尚缺完整证据。", "claims": [], "gaps": ["来源不足"]})
        return {**_answer(text), "usage": {"input_tokens": 1000, "output_tokens": 10}}
    with _runtime(provider), patch.object(runtime, "turn_executor", return_value=executor), \
            patch.object(runtime, "ensure_turn_budget", return_value=ledger), \
            patch.object(mybot_turn_budget, "ensure_turn_budget", return_value=ledger), \
            patch.object(compaction, "compact_during_turn", side_effect=observe):
        result = asyncio.run(runtime.run_agent("mybot_flash", "核验现金流", role="executor", context=ctx,
            tools_allowlist=[], max_iter=1))
    assert len(provider_calls) == len(compact_calls) == 2
    assert all(not call["global_final"] for call in compact_calls)
    assert compact_calls[-1]["rounds"] == 1
    # 100K - 1K used - 20K final reserve - 2K growth headroom for the parent final.
    assert compact_calls[-1]["remaining"] == {"input_tokens": 77000, "output_tokens": 7990}
    assert not result.error and json.loads(result.answer)["status"] == "partial"
    assert not ledger.snapshot()["finalizing"]
    assert all(not attempt["final"] for attempt in ledger._state["attempts"].values())
