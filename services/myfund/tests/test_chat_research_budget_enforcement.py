"""Raw per-call costs stay inside research allocations and preserve finalization.

Scripted providers run the real agent loop; no remote model, financial service
or user database is used. Repeated prompt input remains fully accumulated.
"""
import asyncio
import copy
import json
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from app import agent_orchestrator as orchestrator
from app import agent_runtime as runtime
from app import chat_orchestration_planning as planning
from app import orchestration_shared as shared
from app import config
from app.agent_types import _empty_usage
from app.orchestration_core import TokenBudget, UsageAccumulator, allocate_child_budget
from test_mybot_report_harness_reliability import REPORT, schema
from test_mybot_runtime_budget import _context, _runtime

TOOL = "quote_a_realtime"


def ctx(**extra):
    values = {"_mybot_research": True, "_mybot_research_tools": (TOOL,),
              "_mybot_research_findings_state": {}, "_mybot_research_history": [],
              "_research_decision": {"asset_research": True, "depth": "focused", "initial_child_count": 2},
              "_automation_config": {"tool_groups": {}},
              "_hard_deadline_monotonic": time.monotonic() + 60,
              "_final_deadline_monotonic": time.monotonic() + 90,
              "_chat_gate_config": {"orchestration_input_budget_tokens": 512000,
                  "orchestration_output_budget_tokens": 48000, "orchestration_planner_input_reserve_tokens": 8000,
                  "orchestration_planner_output_reserve_tokens": 6000,
                  "orchestration_final_input_reserve_tokens": 240000,
                  "orchestration_final_output_reserve_tokens": 24000, "orchestration_child_max_rounds": 10}}
    values.update(extra)
    return _context(**values)


def reported(input_tokens, output_tokens=100):
    return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cached_input_tokens": input_tokens}


class GrowingResearch:
    def __init__(self, *, child=False):
        self.child = child
        self.requests, self.handled = [], []

    async def provider(self, _model, messages, **kwargs):
        amount = runtime._request_input_bound(messages, kwargs.get("tools"))
        self.requests.append((copy.deepcopy(messages), copy.deepcopy(kwargs), amount))
        piece = reported(amount, min(100, kwargs["max_tokens"]))
        if kwargs.get("tools"):
            number = len(self.requests)
            return {"content": "正在核对已返回的现金流资料", "finish_reason": "tool_calls", "usage": piece,
                    "tool_calls": [{"id": f"quote-{number}", "type": "function", "function": {
                        "name": TOOL, "arguments": json.dumps({"symbol": f"600{number:03d}"})}}]}
        if self.child:
            body = {"schema_version": 1, "status": "partial", "coverage": {
                "covered_dimensions": ["现金流"], "missing_dimensions": []}, "summary": "现金流资料支持有限判断。",
                "claims": [{"dimension": "现金流", "kind": "research_finding",
                            "statement": "经营现金流覆盖短债两倍，因此偿债风险可控。", "source_tools": [TOOL]}], "gaps": []}
            content = json.dumps(body, ensure_ascii=False)
        else:
            content = REPORT
        return {"content": content, "finish_reason": "stop", "tool_calls": None, "usage": piece}

    async def handler(self, name, arguments, allowlist, context):
        assert name == TOOL and name in allowlist
        self.handled.append({key: copy.deepcopy(context[key]) for key in (
            "_regular_token_budget", "_child_token_budget", "_skip_todo_plan") if key in context})
        return json.dumps({"price": 40.12, "source": "Synthetic filing", "sequence": len(self.handled),
                           "cash_flow_note": "已披露现金流与偿债资料。" * 150}, ensure_ascii=False), None


def actual_runtime(script, *, tools=None):
    from contextlib import ExitStack
    stack = ExitStack()
    stack.enter_context(_runtime(script.provider, tools=tools or [schema(TOOL)]))
    stack.enter_context(patch.object(runtime, "_run_handler", side_effect=script.handler))
    stack.enter_context(patch.object(orchestrator, "_chat_main_tools", return_value=[TOOL]))
    stack.enter_context(patch.object(planning, "_chat_main_tools", return_value=[TOOL]))
    return stack


def test_two_real_executor_children_stop_before_raw_allocations_and_leave_full_writer_reserve():
    context = ctx()
    budget = TokenBudget(512000, 48000, final_input_reserve=240000, final_output_reserve=24000,
                         cache_discount_percent=100)
    planner = budget.reserve(8000, 6000)
    budget.commit(planner, reported(8000, 100))
    total, ledger, requests = _empty_usage(), UsageAccumulator(), []
    runtime._add_usage(total, reported(8000, 100))
    for number in range(2):
        assignment = {"subtask_id": f"child-{number}", "public_label": "现金流核验", "objective": "核验现金流",
            "required_dimensions": ["现金流"], "named_dimensions": ["现金流"], "tool_scope": {"allowed_tools": [TOOL]},
            "budget": {"input_tokens": 132000, "output_tokens": 9000}}
        script = GrowingResearch(child=True)
        captured, events = [], []
        real_agent = orchestrator.run_agent
        async def capture_agent(*args, **kwargs):
            response = await real_agent(*args, **kwargs)
            captured.append(response)
            return response
        with actual_runtime(script), patch.object(orchestrator, "run_agent", side_effect=capture_agent):
            result = asyncio.run(orchestrator._run_orchestrated_child(assignment, "分析现金流", None,
                parent_context=context, budget=budget, usage=total, usage_ledger=ledger, events=events, on_event=None))
        raw_input = sum(item[2] for item in script.requests)
        assert len(script.requests) >= 3 and script.requests[-1][1]["tools"] is None
        receipt = json.loads(captured[0].answer)
        assert captured[0].finish_reason == "child_budget_partial"
        assert receipt["errors"][-1]["code"] == "CHILD_TOKEN_BUDGET_REACHED"
        assert result["facts"] and result["status"] == "partial"
        card = next(event for event in events if event.kind == "child_complete")
        assert card.items == ["经营现金流覆盖短债两倍，因此偿债风险可控。"]
        assert "CHILD_TOKEN_BUDGET_REACHED" not in json.dumps(card.metadata, ensure_ascii=False)
        assert result["usage"]["input_tokens"] == raw_input <= 132000
        assert result["usage"]["output_tokens"] <= 9000
        assert raw_input > max(item[2] for item in script.requests)  # full retransmitted history is charged each time
        assert all(item["_child_token_budget"]["cache_discount_percent"] == 100 for item in script.handled)
        assert all(item["_regular_token_budget"] == {"input_tokens": 132000, "output_tokens": 9000} for item in script.handled)
        requests.extend(script.requests)
    assert total["input_tokens"] == 8000 + sum(item[2] for item in requests)
    assert budget.snapshot()["actual"]["input_tokens"] == total["input_tokens"] <= 272000
    assert total["cached_input_tokens"] == total["input_tokens"]  # cached costs remain raw for this quota
    assert budget.reserve(240000, 24000, final=True) is not None
    assert "_child_token_budget" not in context and "_regular_token_budget" not in context


@pytest.mark.parametrize("raw", ["child secret runtime info", '{"schema_version":1,"status":[],"claims":[]}',
    '{"status":"partial","claims":[],"errors":[{"code":"CHILD_TOKEN_BUDGET_REACHED"}]}'])
def test_only_complete_recognized_child_contracts_bypass_whole_text_sanitizer(raw):
    assert shared._child_contract_answer(raw) == shared._public_text(raw)


def test_recognized_child_contract_still_sanitizes_each_public_claim():
    raw = json.dumps({"schema_version": 1, "status": "partial", "summary": "现金流资料支持有限判断。",
        "claims": [{"kind": "research_finding", "statement": "child secret result.json"},
                   {"kind": "research_finding", "statement": "经营现金流覆盖短债两倍，因此偿债风险可控。"}],
        "errors": [{"code": "CHILD_TOKEN_BUDGET_REACHED"}]}, ensure_ascii=False)
    material, facts, _, structured = shared._child_material_contract(shared._child_contract_answer(raw), [TOOL])
    assert structured and len(facts) == 1 and facts[0]["statement"] in material
    assert "secret" not in material and "CHILD_TOKEN_BUDGET" not in material


def test_parallel_children_use_unique_mybot_evidence_and_never_automation_checkpoint(tmp_path):
    from app import mybot_tool_results
    from app.run_workspace import create_mybot_workspace, read_mybot_run_file

    identity = {"user_id": 1, "bot_id": 10, "run_id": 100}
    @contextmanager
    def active_write(context):
        assert {key: context[key] for key in identity} == identity
        yield identity

    async def run_children(context, budget):
        async def child(number):
            return await orchestrator._run_orchestrated_child({"subtask_id": f"child-{number}",
                "public_label": "现金流核验", "objective": "核验现金流", "required_dimensions": ["现金流"],
                "named_dimensions": ["现金流"], "tool_scope": {"allowed_tools": [TOOL, "read_run_file"]},
                "budget": {"input_tokens": 132000, "output_tokens": 9000}}, "分析现金流", None,
                parent_context=context, budget=budget, usage=total, usage_ledger=ledger, events=[], on_event=None)
        return await asyncio.gather(child(0), child(1))

    script = GrowingResearch(child=True)
    budget = TokenBudget(512000, 48000, final_input_reserve=240000, final_output_reserve=24000,
                         cache_discount_percent=100)
    total, ledger = _empty_usage(), UsageAccumulator()
    with patch.object(config, "ARTIFACTS_ROOT", tmp_path), \
            patch.object(config, "MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS", 1000, create=True), \
            patch.object(mybot_tool_results, "_active_write", side_effect=active_write), \
            patch("app.points.get_balance", return_value=100), patch("app.points.balance_floor", return_value=0), \
            patch.object(runtime, "_record_tool_result", side_effect=AssertionError("automation writer forbidden")), \
            patch("app.run_workspace.record_child_checkpoint", side_effect=AssertionError("automation checkpoint forbidden")), \
            actual_runtime(script, tools=[schema(TOOL), schema("read_run_file")]):
        root = create_mybot_workspace(**identity)
        context = ctx(**identity, _run_workspace=str(root), _mybot_research_tools=(TOOL, "read_run_file"))
        results = asyncio.run(run_children(context, budget))
        assert all(result["facts"] for result in results)
        assert total["input_tokens"] == sum(item[2] for item in script.requests) <= 264000
        assert budget.snapshot()["actual"]["input_tokens"] == total["input_tokens"]
        manifest = json.loads((root / "manifest.json").read_text())
        assert isinstance(manifest["files"], list)
        paths = [entry["path"] for entry in manifest["files"]]
        assert len(paths) == len(set(paths)) == len(script.handled) > 2
        for relative in paths:
            raw = read_mybot_run_file(root, relative, **identity)
            payload = json.loads(raw)
            assert payload["cash_flow_note"] == "已披露现金流与偿债资料。" * 150
            assert Path(relative).suffix == ".txt"
        assert not list(root.rglob("*checkpoint*"))
        assert not list((root / "derived" / "tool_outputs").glob("*.json"))
        assert budget.reserve(240000, 24000, final=True) is not None


@pytest.mark.parametrize("kind", ["inherited_zero", "already_spent", "expired_deadline"])
def test_single_path_cannot_reset_zero_or_consumed_budget_or_original_deadline(kind):
    context = ctx()
    budget = TokenBudget(50000, 2000, final_input_reserve=20000, final_output_reserve=500,
                         cache_discount_percent=100)
    if kind == "inherited_zero":
        context["_regular_token_budget"] = {"input_tokens": 0, "output_tokens": 2000}
    elif kind == "already_spent":
        prior = budget.reserve(50000, 2000, final=True)
        budget.commit(prior, reported(50000, 2000))
    else:
        context["_hard_deadline_monotonic"] = time.monotonic() - 10
        context["_final_deadline_monotonic"] = time.monotonic() - 5
    script = GrowingResearch()
    original_deadline = context["_hard_deadline_monotonic"]
    with actual_runtime(script):
        operation = orchestrator._fallback_single_after_planner_failure("mybot_flash", "分析现金流",
            history=None, context=context, role="invest", persona=None, symbols=None, max_iter=24,
            usage=_empty_usage(), usage_ledger=UsageAccumulator(), events=[], on_event=None, budget=budget,
            planner_error="synthetic planner failure")
        if kind == "expired_deadline":
            result = asyncio.run(operation)
            assert result.error
        else:
            with pytest.raises(RuntimeError, match="main research token budget exhausted"):
                asyncio.run(operation)
    assert not script.requests and not script.handled
    assert context["_hard_deadline_monotonic"] == original_deadline
    assert budget.snapshot()["actual"]["input_tokens"] == (50000 if kind == "already_spent" else 0)


@pytest.mark.parametrize("path", ["fast", "fallback"])
def test_single_research_paths_keep_original_remaining_total_and_unlock_only_final_closure(path):
    context = ctx(_mybot_research_findings_state={"record": {"theses": [{"status": "verified"}]}})
    budget = TokenBudget(50000, 2000, final_input_reserve=20000, final_output_reserve=500,
                         cache_discount_percent=100)
    prior = budget.reserve(2000, 100)
    budget.commit(prior, reported(2000, 100))
    total, ledger = _empty_usage(), UsageAccumulator()
    runtime._add_usage(total, reported(2000, 100))
    script = GrowingResearch()
    original_deadline = context["_hard_deadline_monotonic"]
    with actual_runtime(script), patch.object(planning, "evaluate_report_quality_safely", return_value={"advisory_only": True}):
        common = dict(history=None, context=context, role="invest", persona=None, symbols=None,
                      max_iter=24, usage=total, usage_ledger=ledger, events=[], on_event=None, budget=budget)
        if path == "fast":
            result = asyncio.run(planning._run_main_agent_single_fast_path("mybot_flash", "分析现金流", **common,
                research_decision={"required_dimensions": ["现金流"]}, feasibility_estimate={}, source_count=1, tool_groups={}))
        else:
            result = asyncio.run(orchestrator._fallback_single_after_planner_failure("mybot_flash", "分析现金流", **common,
                planner_error="synthetic planner failure"))
    assert result.answer == REPORT and script.handled
    assert script.requests[-1][1]["tools"] is None
    assert all(item["_skip_todo_plan"] for item in script.handled)
    assert all(item["_regular_token_budget"] == {"input_tokens": 48000, "output_tokens": 1900,
        "final_input_reserve": 20000, "final_output_reserve": 500} for item in script.handled)
    assert total["input_tokens"] == 2000 + sum(item[2] for item in script.requests) <= 50000
    assert budget.snapshot()["actual"]["input_tokens"] == total["input_tokens"]
    assert budget.snapshot()["actual"]["output_tokens"] <= 2000
    assert context["_hard_deadline_monotonic"] == original_deadline and "_regular_token_budget" not in context


@pytest.mark.parametrize("large,expected_calls", [(3000, 1), (150000, 0)])
def test_planner_reserves_real_large_guide_request_from_regular_layer_only(large, expected_calls):
    context = ctx(_mybot_input_tokens=1000000)
    budget = TokenBudget(512000, 48000, final_input_reserve=240000, final_output_reserve=24000,
                         cache_discount_percent=100)
    allocation = allocate_child_budget(512000 - 8000, 48000 - 6000, requested_children=2,
                                      final_input_reserve=240000, final_output_reserve=24000)
    total, ledger, seen = _empty_usage(), UsageAccumulator(), []
    async def provider(_model, messages, **kwargs):
        amount = runtime._request_input_bound(messages, None)
        seen.append(amount)
        assert amount > 8000 and budget.snapshot()["reserved"]["input_tokens"] >= amount
        assert budget.snapshot()["reserved"]["input_tokens"] <= budget.snapshot()["work_cap"]["input_tokens"]
        tasks = [{"public_label": label, "objective": "核验" + label, "named_dimensions": [label],
                  "suggested_tools": [TOOL]} for label in ("现金流", "偿债能力")]
        return {"content": json.dumps({"tasks": tasks}, ensure_ascii=False), "usage": reported(amount)}
    with patch.object(orchestrator, "chat_completion", side_effect=provider), \
            patch.object(orchestrator, "_planner_prompt", return_value="完整授权研究指南。" * large):
        operation = planning._plan_orchestrated_chat("分析现金流", None, context=context, budget=budget,
            usage=total, usage_ledger=ledger, allocation=allocation, tool_groups={})
        if expected_calls:
            result = asyncio.run(operation)
            assert result["tasks"] and all(item["budget"]["input_tokens"] < allocation.child["input_tokens"] for item in result["tasks"])
        else:
            with pytest.raises(RuntimeError, match="planner input allowance"):
                asyncio.run(operation)
    assert len(seen) == expected_calls
    assert budget.snapshot()["actual"]["input_tokens"] == (seen[0] if seen else 0) == total["input_tokens"]
    assert budget.reserve(240000, 24000, final=True) is not None
