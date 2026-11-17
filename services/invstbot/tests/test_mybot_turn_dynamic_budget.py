"""Run 756/757: stop evidence work while a complete final request still fits."""
from __future__ import annotations

import asyncio
import copy
import os
import sys
import threading
import unittest
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.mybot_turn_budget import TurnBudget, TurnBudgetExceeded, TurnBudgetLimits, metered_completion
from app.mybot_request_context import MybotRequestContext


def ledger(**overrides):
    return TurnBudget(limits=TurnBudgetLimits(**{
        "input_tokens": 512000, "output_tokens": 262144,
        "final_input_tokens": 32000, "final_output_tokens": 12000,
        **overrides,
    }))


def spent(budget, amount):
    step = budget.begin_step()
    attempt = budget.reserve_attempt(step_id=step, input_tokens=amount,
        max_output_tokens=100, model="synthetic")
    budget.settle_attempt(attempt["attempt_id"], {"prompt_tokens": amount, "completion_tokens": 100})


def test_run757_next_55k_request_is_stopped_before_reaching_462021():
    budget = ledger()
    # The old 32K floor admitted this next call: 407021 + 55000 = 462021,
    # leaving 49979, which cannot fund the complete 55K final request.
    spent(budget, 407021)
    step = budget.begin_step()
    with pytest.raises(TurnBudgetExceeded, match="token reservation"):
        budget.reserve_attempt(step_id=step, input_tokens=55000, max_output_tokens=500,
            model="synthetic", final_input_tokens=55000)
    assert budget.snapshot()["input_token_exposure"] == 407021
    final = budget.begin_step(final=True)
    budget.reserve_attempt(step_id=final, input_tokens=55000, max_output_tokens=12000,
        model="synthetic", final=True)
    assert budget.snapshot()["input_token_exposure"] == 462021
    assert budget.snapshot()["input_token_exposure"] <= budget.limits.input_tokens


def test_complete_no_reader_projection_can_reserve_more_than_tool_mode_request():
    budget = ledger()
    spent(budget, 390000)
    with pytest.raises(TurnBudgetExceeded):
        budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=46000,
            max_output_tokens=100, model="synthetic", final_input_tokens=90000)
    final = budget.begin_step(final=True)
    budget.reserve_attempt(step_id=final, input_tokens=90000, max_output_tokens=12000,
        model="synthetic", final=True)
    assert budget.snapshot()["input_token_exposure"] == 480000


def test_dynamic_reserve_is_monotonic_and_actual_usage_can_raise_it():
    budget = ledger()
    step = budget.begin_step()
    ticket = budget.reserve_attempt(step_id=step, input_tokens=46000, max_output_tokens=500,
        model="synthetic", final_input_tokens=55000)
    budget.settle_attempt(ticket["attempt_id"], {"prompt_tokens": 64000, "completion_tokens": 100})
    budget.reserve_attempt(step_id=step, input_tokens=1000, max_output_tokens=100,
        model="synthetic", final_input_tokens=1000)
    assert budget.snapshot()["final_input_reservation"] == 64000
    assert budget.limits.final_input_tokens == 32000
    assert budget.limits.input_tokens == 512000


def test_dynamic_reservation_is_atomic_under_concurrent_model_attempts():
    budget = ledger()
    spent(budget, 360000)
    step, outcomes = budget.begin_step(), []
    def reserve():
        try:
            budget.reserve_attempt(step_id=step, input_tokens=60000, max_output_tokens=100,
                model="synthetic", final_input_tokens=60000)
            outcomes.append("ok")
        except TurnBudgetExceeded:
            outcomes.append("denied")
    threads = [threading.Thread(target=reserve) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["denied", "ok"]
    assert budget.snapshot()["input_token_exposure"] == 420000
    budget.reserve_attempt(step_id=budget.begin_step(final=True), input_tokens=60000,
        max_output_tokens=100, model="synthetic", final=True)


def test_dynamic_final_reserve_also_protects_cost_envelope():
    budget = ledger(input_cost_per_million=1, output_cost_per_million=0, cost_limit=.49)
    spent(budget, 390000)
    with pytest.raises(TurnBudgetExceeded, match="cost envelope"):
        budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=46000,
            max_output_tokens=100, model="synthetic", final_input_tokens=64000)
    budget.reserve_attempt(step_id=budget.begin_step(final=True), input_tokens=64000,
        max_output_tokens=100, model="synthetic", final=True)
    assert budget.snapshot()["estimated_cost_exposure"] == pytest.approx(.454)


def test_dynamic_reserve_moves_soft_stop_before_static_32k_threshold():
    budget = ledger()
    step = budget.begin_step()
    budget.reserve_attempt(step_id=step, input_tokens=55000, max_output_tokens=100,
        model="synthetic", final_input_tokens=90000)
    spent(budget, 290000)
    assert budget.research_stop_reason() is not None  # 345K > (512K - 90K) * .8


def test_unknown_usage_cannot_release_dynamic_reserve_or_exposure():
    budget = ledger()
    ticket = budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=55000,
        max_output_tokens=100, model="synthetic", final_input_tokens=64000)
    budget.settle_attempt(ticket["attempt_id"], None)
    assert budget.snapshot()["input_token_exposure"] == 55000
    assert budget.snapshot()["final_input_reservation"] == 64000
    assert budget.snapshot()["unknown_usage_attempts"] == 1


def admit(budget, amount, final_projection, *, stage="main"):
    step = budget.begin_step(stage=stage)
    ticket = budget.reserve_attempt(step_id=step, input_tokens=amount, max_output_tokens=100,
        model="synthetic", final_input_tokens=final_projection)
    budget.settle_attempt(ticket["attempt_id"], {"prompt_tokens": amount, "completion_tokens": 100})


def test_run756_research_admission_keeps_room_for_its_own_tool_receipts():
    budget = ledger()
    admit(budget, 20000, 30000)
    admit(budget, 60000, 90000)
    assert budget.snapshot()["final_growth_reservation"] == 60000
    # The static rule admitted this step (80K + 130K + 200K <= 512K), after
    # which another 110K of receipts left no room for the 310K final packet.
    with pytest.raises(TurnBudgetExceeded, match="token reservation"):
        budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=130000,
            max_output_tokens=100, model="synthetic", final_input_tokens=200000)
    snapshot = budget.snapshot()
    assert snapshot["final_growth_reservation"] == 110000
    assert snapshot["final_input_reservation"] == 200000
    assert snapshot["input_token_exposure"] == 80000
    budget.reserve_attempt(step_id=budget.begin_step(final=True), input_tokens=200000,
        max_output_tokens=12000, model="synthetic", final=True)
    assert budget.snapshot()["input_token_exposure"] == 280000


def test_growth_headroom_starts_at_one_final_reply_and_ignores_child_projections():
    budget = ledger()
    assert budget.snapshot()["final_growth_reservation"] == 0
    admit(budget, 5000, 40000, stage="child")
    admit(budget, 5000, 6000)
    admit(budget, 5000, 60000, stage="child")
    assert budget.snapshot()["final_growth_reservation"] == 12000
    assert budget.snapshot()["final_input_reservation"] == 60000
    spent(budget, 512000 - 15000 - 60000 - 12000 - 1000)
    with pytest.raises(TurnBudgetExceeded, match="token reservation"):
        budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=1001,
            max_output_tokens=100, model="synthetic", final_input_tokens=1001)
    budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=1000,
        max_output_tokens=100, model="synthetic", final_input_tokens=1000)


def test_final_attempt_still_cannot_exceed_unchanged_hard_limit():
    budget = ledger()
    spent(budget, 462021)
    with pytest.raises(TurnBudgetExceeded):
        budget.reserve_attempt(step_id=budget.begin_step(final=True), input_tokens=55000,
            max_output_tokens=100, model="synthetic", final=True)
    assert budget.snapshot()["input_token_exposure"] == 462021


def test_final_compaction_cannot_take_the_public_answer_token_reserve():
    budget = ledger()
    spent(budget, 407021)
    # Raising the forecast is itself not a provider attempt or a new limit.
    ticket = budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=1,
        max_output_tokens=1, model="synthetic", final_input_tokens=64000)
    budget.settle_attempt(ticket["attempt_id"], {"prompt_tokens": 0, "completion_tokens": 0})
    budget.start_finalizing()
    summary = budget.begin_step(stage="context_compaction", final=True)
    with pytest.raises(TurnBudgetExceeded):
        budget.reserve_attempt(step_id=summary, input_tokens=55000, max_output_tokens=100,
            model="synthetic", final=True)
    budget.reserve_attempt(step_id=budget.begin_step(stage="finalization", final=True),
        input_tokens=55000, max_output_tokens=12000, model="synthetic", final=True)
    assert budget.snapshot()["input_token_exposure"] == 462021


def test_final_compaction_cannot_take_the_last_model_step():
    budget = ledger(model_steps=2)
    budget.begin_step()
    budget.start_finalizing()
    with pytest.raises(TurnBudgetExceeded, match="model-step"):
        budget.begin_step(stage="context_compaction", final=True)
    budget.begin_step(stage="finalization", final=True)


def test_final_compaction_cannot_take_the_last_api_attempt():
    budget = ledger(api_attempts=2)
    spent(budget, 1000)
    budget.start_finalizing()
    summary = budget.begin_step(stage="context_compaction", final=True)
    with pytest.raises(TurnBudgetExceeded, match="API-attempt"):
        budget.reserve_attempt(step_id=summary, input_tokens=1000, max_output_tokens=100,
            model="synthetic", final=True)
    budget.reserve_attempt(step_id=budget.begin_step(stage="finalization", final=True),
        input_tokens=1000, max_output_tokens=100, model="synthetic", final=True)


def test_preview_expands_complete_raw_evidence_without_mutating_archive():
    source = MybotRequestContext([], token_limit=200000)
    messages = [
        {"role": "system", "content": "系统约束"},
        {"role": "user", "content": "分析600570"},
        {"role": "assistant", "content": None, "reasoning_content": "私有完整推理",
         "tool_calls": [{"id": "read-1", "function": {"name": "fin_data_query", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "read-1", "content": "完整财务证据" * 50},
    ]
    before = copy.deepcopy(source.__dict__), copy.deepcopy(messages)
    candidate, groups = source.project_final_context(messages, preview=True)
    assert groups == 1
    assert "完整财务证据" * 50 in str(candidate)
    assert "私有完整推理" not in str(candidate)
    assert before == (source.__dict__, messages)
    committed, committed_groups = source.project_final_context(messages)
    assert candidate == committed and committed_groups == 1


def test_preview_forecasts_full_archived_evidence_even_above_window_without_mutation():
    from app.agent_runtime_context import estimate_mybot_request_tokens

    source = MybotRequestContext([], token_limit=2000)
    raw = "完整原始资料" * 1000
    messages = [
        {"role": "system", "content": "规则"}, {"role": "user", "content": "分析600570"},
        {"role": "assistant", "content": None, "reasoning_content": "私有推理",
         "tool_calls": [{"id": "read-1", "function": {"name": "web_fetch", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "read-1", "content": raw},
    ]
    assert source.archive_completed(messages, history=[]) == 1
    before = copy.deepcopy(source.__dict__), copy.deepcopy(messages)
    packet, _ = source.project_final_context(messages, preview=True)
    assert raw in str(packet)
    assert estimate_mybot_request_tokens(packet, None) > source.token_limit
    assert before == (source.__dict__, messages)
    assert source.project_final_context(messages)[0] is None


def test_metered_fallback_and_retry_cannot_spend_final_reservation():
    # One call of metered_completion remains one actual attempt. Both a stream
    # fallback and retry pass the same dynamic projection, never double-spend.
    class Controller:
        user_id, bot_id, run_id, owner, fencing_token = 1, 2, 3, "worker", 1
        def __init__(self):
            self.state = {}
        def budget_mutate(self, callback):
            return callback(self.state)
        def record_action(self, *args, **kwargs):
            pass
    controller = Controller()
    context = {"_mybot_work_turn": controller, "_mybot_turn_limits": {
        "input_tokens": 512000, "output_tokens": 262144,
        "final_input_tokens": 32000, "final_output_tokens": 12000}}
    calls = []
    async def provider(*args, **kwargs):
        assert "final_input_tokens" not in kwargs
        calls.append(kwargs)
        return {"content": "已核对", "usage": {"prompt_tokens": 55000, "completion_tokens": 100}}
    async def replay():
        with patch("app.agent_runtime_context.estimate_mybot_request_tokens", return_value=55000):
            for kind in ("primary", "stream_fallback", "retry"):
                await metered_completion(provider, "synthetic", [{"role": "user", "content": "当前请求"}],
                    context=context, max_tokens=500, final_input_tokens=64000, attempt_kind=kind)
    asyncio.run(replay())
    assert len(calls) == 3
    budget = context["_mybot_turn_budget"].snapshot()
    assert budget["input_token_exposure"] == 165000
    assert budget["final_input_reservation"] == 64000
    assert budget["retry_attempts"] == budget["stream_fallback_attempts"] == 1


class RuntimeBudgetBoundaryTests(unittest.TestCase):
    from test_mybot_turn_controller import TurnControllerTests
    setUp = TurnControllerTests.setUp

    def test_denied_request_commits_fenced_high_water_before_final_compaction(self):
        from app.mybot_turn_budget import ensure_turn_budget
        from test_mybot_runtime_budget import _context

        context = _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl,
            _mybot_turn_limits={"input_tokens": 512000, "output_tokens": 262144,
                                "final_input_tokens": 32000, "final_output_tokens": 12000})
        budget = ensure_turn_budget(context)
        spent(budget, 390000)
        with pytest.raises(TurnBudgetExceeded):
            budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=46000,
                max_output_tokens=100, model="synthetic", final_input_tokens=90000)
        # Read through a new real SQLite-backed ledger. A callback exception
        # rolls back UPDATE budget_json; a retained in-memory dict is no proof.
        recovered = TurnBudget(self.ctrl)
        assert recovered.snapshot()["final_input_reservation"] == 90000
        assert recovered.snapshot()["api_attempts"] == 1
        budget.start_finalizing()
        summary = budget.begin_step(stage="context_compaction", final=True)
        with pytest.raises(TurnBudgetExceeded):
            budget.reserve_attempt(step_id=summary, input_tokens=80000,
                max_output_tokens=100, model="synthetic", final=True)
        calls = []
        async def provider(*args, **kwargs):
            calls.append(kwargs)
            return {"content": "已核验的业务结论", "usage": {
                "prompt_tokens": 90000, "completion_tokens": 100}}
        with patch("app.agent_runtime_context.estimate_mybot_request_tokens", return_value=90000):
            asyncio.run(metered_completion(provider, "synthetic", [{"role": "user", "content": "成稿"}],
                context=context, final=True, stage="finalization", max_tokens=12000, tools=None))
        assert len(calls) == 1 and calls[0]["tools"] is None
        assert TurnBudget(self.ctrl).snapshot()["input_token_exposure"] == 480000

    def test_cost_denial_commits_fenced_dynamic_reserve(self):
        from app.mybot_turn_budget import ensure_turn_budget
        from test_mybot_runtime_budget import _context

        context = _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl,
            _mybot_turn_limits={"input_tokens": 512000, "output_tokens": 262144,
                "final_input_tokens": 32000, "final_output_tokens": 12000,
                "input_cost_per_million": 1, "output_cost_per_million": 0, "cost_limit": .49})
        budget = ensure_turn_budget(context)
        spent(budget, 390000)
        with pytest.raises(TurnBudgetExceeded, match="cost envelope"):
            budget.reserve_attempt(step_id=budget.begin_step(), input_tokens=46000,
                max_output_tokens=100, model="synthetic", final_input_tokens=64000)
        assert TurnBudget(self.ctrl).snapshot()["final_input_reservation"] == 64000

    def test_request_high_water_survives_controller_ledger_recreation(self):
        from app.mybot_turn_budget import ensure_turn_budget
        from test_mybot_runtime_budget import _context

        context = _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl,
            _mybot_turn_limits={"input_tokens": 512000, "output_tokens": 262144,
                                "final_input_tokens": 32000, "final_output_tokens": 12000})
        first = ensure_turn_budget(context)
        ticket = first.reserve_attempt(step_id=first.begin_step(), input_tokens=55000,
            max_output_tokens=100, model="synthetic", final_input_tokens=64000)
        first.settle_attempt(ticket["attempt_id"], {"prompt_tokens": 68000, "completion_tokens": 100})
        recovered = TurnBudget(self.ctrl)
        assert recovered.snapshot()["final_input_reservation"] == 68000
        assert recovered.limits.input_tokens == 512000
        assert recovered.limits.final_input_tokens == 32000

    def test_run757_boundary_reaches_final_provider_instead_of_failing_reservation(self):
        from app.agent_runtime import run_agent
        from app.mybot_turn_budget import ensure_turn_budget
        from test_mybot_runtime_budget import _answer, _context, _runtime

        context = _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl,
            _mybot_turn_limits={"input_tokens": 512000, "output_tokens": 262144,
                                "final_input_tokens": 32000, "final_output_tokens": 12000})
        budget = ensure_turn_budget(context)
        spent(budget, 407021)
        requests = []
        async def provider(_model, messages, **kwargs):
            requests.append(copy.deepcopy(kwargs))
            assert kwargs["tools"] is None
            return {**_answer("<final_answer>当前持仓列表为空，可以在自选中添加关注的产品。</final_answer>"),
                    "usage": {"prompt_tokens": 55000, "completion_tokens": 100}}

        with _runtime(provider), patch("app.points.get_balance", return_value=10000), \
                patch("app.agent_runtime.estimate_mybot_request_tokens", return_value=55000), \
                patch("app.agent_runtime_context.estimate_mybot_request_tokens", return_value=55000):
            result = asyncio.run(run_agent("mybot_flash", "看下我的持仓吧", context=context,
                                          tools_allowlist=[], max_iter=4))
        assert len(requests) == 1
        assert "当前持仓列表为空" in result.answer
        assert "reservation reached" not in str(result.error)
        snapshot = budget.snapshot()
        assert snapshot["stages"]["finalization"]["api_attempts"] == 1
        assert snapshot["input_token_exposure"] == 462021
        assert snapshot["input_token_exposure"] <= 512000

    def test_run756_research_tool_receipts_do_not_strand_the_final_request(self):
        from unittest.mock import AsyncMock
        from app.agent_runtime import run_agent
        from app.mybot_turn_budget import ensure_turn_budget
        from test_mybot_runtime_budget import _answer, _context, _runtime

        context = _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl,
            _mybot_turn_limits={"input_tokens": 80000, "output_tokens": 262144,
                                "final_input_tokens": 8000, "final_output_tokens": 12000})
        budget = ensure_turn_budget(context)
        requests = []
        async def provider(_model, messages, **kwargs):
            requests.append(kwargs.get("tools") is None)
            if kwargs.get("tools") is None:
                return {**_answer("<final_answer>600570 已依据取回的财务数据成稿。</final_answer>"), "usage": {}}
            return {"content": "继续核对", "finish_reason": "tool_calls", "usage": {}, "tool_calls": [
                {"id": f"read-{len(requests)}", "type": "function",
                 "function": {"name": "agim_now", "arguments": "{}"}}]}
        receipt = AsyncMock(return_value=('{"ok":true,"rows":"' + "财务数据" * 7500 + '"}', None))
        tools = [{"type": "function", "function": {"name": "agim_now", "description": "read",
                  "parameters": {"type": "object", "properties": {}}}}]
        with _runtime(provider, tools=tools), patch("app.points.get_balance", return_value=10000), \
                patch("app.agent_runtime._run_handler", new=receipt):
            result = asyncio.run(run_agent("mybot_flash", "分析股票 600570", context=context,
                                          tools_allowlist=["agim_now"], max_iter=12))
        # Before: the second research step was admitted, its 30K receipt grew
        # the complete final packet past the remaining allowance, the final
        # reservation was denied and the run fell back to a failed placeholder.
        assert requests == [False, True]
        assert not getattr(result, "deterministic_fallback", False)
        assert not result.error
        assert "600570 已依据取回的财务数据成稿" in result.answer
        snapshot = budget.snapshot()
        assert snapshot["stages"]["finalization"]["api_attempts"] == 1
        assert snapshot["input_token_exposure"] <= 80000
