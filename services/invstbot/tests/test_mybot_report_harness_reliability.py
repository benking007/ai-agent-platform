"""Real report runtime with scripted providers; no network, user DB or charging.

Exercise the legacy research finalizer after child research has finished. The
provider and tool I/O are synthetic; protocol, phase deadlines, authorization,
context fitting, aggregate limits and usage accounting remain real.
"""
import asyncio
import copy
import json
import threading
import time
from unittest.mock import patch

import pytest

from app import agent_orchestrator as orchestrator
from app import agent_runtime as runtime
from app.agent_types import _empty_usage
from app.orchestration_core import TokenBudget, UsageAccumulator
from test_mybot_runtime_budget import _context, _runtime

TOOLS = ("load_analysis_guide", "read_run_file", "research_record_findings")
REPORT = "# 现金流研究结论\n经营现金流覆盖短债两倍，因此当前偿债风险可控。建议分批配置，经营现金流连续两个季度转负时重新评估。"


def schema(name):
    return {"type": "function", "function": {"name": name, "description": "Synthetic read-only evidence fixture",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": True}}}


def usage(input_tokens=100, output_tokens=100):
    return {"prompt_tokens": input_tokens, "completion_tokens": output_tokens, "total_tokens": input_tokens + output_tokens}


def answer(text=REPORT, **changes):
    return {"content": text, "tool_calls": None, "finish_reason": "stop", "usage": usage(), **changes}


def tool_call(name, index, **changes):
    return {"content": "正在核对来源资料", "finish_reason": "tool_calls", "usage": usage(), "tool_calls": [{
        "id": f"call-{index}", "type": "function", "function": {"name": name, "arguments": json.dumps({"offset": index})}}], **changes}


def context(**changes):
    values = {"_mybot_research": True, "_mybot_research_tools": TOOLS,
              "_mybot_research_findings_state": {}, "_research_decision": {"asset_research": True},
              "_chat_gate_config": {"orchestration_final_input_reserve_tokens": 240000,
                                    "orchestration_final_output_reserve_tokens": 24000}}
    values.update(changes)
    return _context(**values)


def gate(required=("现金流",)):
    return {"coverage": {"required_dimensions": list(required)}, "guide_modules": [], "unresolved_gaps": [],
            "usable_results": [{"public_label": "现金流分析", "objective": "分析现金流",
                                "facts": [{"statement": "经营现金流覆盖短债两倍"}], "material": "完整来源资料已核验"}],
            "task_contract": {"thresholds": {"required_coverage": 1, "request_coverage": 1, "guide_accountability": 1}}}


def harness(ctx, *, max_iter=16, required=("现金流",), budget=None):
    total = _empty_usage()
    ledger = UsageAccumulator()
    parent_budget = budget or TokenBudget(512000, 48000, final_input_reserve=240000,
                                          final_output_reserve=24000, cache_discount_percent=100)
    result = asyncio.run(orchestrator._run_report_harness("mybot_flash", "分析现金流", gate(required), history=None,
        context=ctx, role="invest", persona=None, symbols=None, max_iter=max_iter, budget=parent_budget,
        usage=total, usage_ledger=ledger, events=[], on_event=None))
    return result, total, parent_budget


class ScriptedResearch:
    def __init__(self, record, *, measured_input=False):
        self.record = record
        self.measured_input = measured_input
        self.requests = []
        self.handled = []
        self.phases = []

    async def provider(self, _model, messages, **kwargs):
        self.requests.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
        index = len(self.requests) - 1
        sequence = ["load_analysis_guide", "read_run_file", "read_run_file", "read_run_file", "research_record_findings"]
        # Providers must honor disabled tools in the runtime's last closure turn.
        reply = tool_call(sequence[index], index) if kwargs.get("tools") and index < len(sequence) else answer()
        input_amount = runtime._request_input_bound(messages, kwargs.get("tools")) if self.measured_input else 100
        output_amount = min(100, kwargs["max_tokens"])
        reply["usage"] = usage(input_amount, output_amount)
        return reply

    async def handler(self, name, arguments, _allowlist, tool_context):
        self.handled.append(name)
        self.phases.append({"hard": tool_context.get("_hard_deadline_monotonic"),
                            "final": tool_context.get("_final_deadline_monotonic"),
                            "budget": copy.deepcopy(tool_context.get("_regular_token_budget"))})
        if name == "research_record_findings":
            self.record["record"] = {"theses": [{"status": "verified"}]}
        return json.dumps({"ok": True, "source_slice": len(self.handled), "data": "cash flow covers debt twice"}), None


def real_runtime(script):
    from contextlib import ExitStack
    stack = ExitStack()
    actual_handler = runtime._run_handler
    stack.enter_context(_runtime(script.provider, tools=[schema(name) for name in TOOLS]))
    async def permitted_handler(name, arguments, allowlist, tool_context):
        if name not in allowlist:
            return await actual_handler(name, arguments, allowlist, tool_context)
        return await script.handler(name, arguments, allowlist, tool_context)
    stack.enter_context(patch.object(runtime, "_run_handler", side_effect=permitted_handler))
    stack.enter_context(patch.object(orchestrator, "_chat_main_tools", return_value=[]))
    return stack


@pytest.mark.parametrize("max_iter", [None, 16, 24])
def test_mybot_writer_completes_more_than_four_tool_rounds_inside_original_final_window(max_iter):
    now = time.monotonic()
    ctx = context(_hard_deadline_monotonic=now - 5, _final_deadline_monotonic=now + 60,
                  _tool_timeout_sec=5)
    original_main = ctx["_hard_deadline_monotonic"]
    final_deadline = ctx["_final_deadline_monotonic"]
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    with real_runtime(script):
        result, total, budget = harness(ctx, max_iter=max_iter)
    assert result[:2] == (REPORT, "harness") and result[3] is None
    assert script.handled == ["load_analysis_guide", "read_run_file", "read_run_file", "read_run_file", "research_record_findings"]
    assert len(script.requests) == 6
    assert all(row["hard"] == final_deadline and row["final"] == final_deadline for row in script.phases)
    assert ctx["_hard_deadline_monotonic"] == original_main and ctx["_final_deadline_monotonic"] == final_deadline
    assert "_regular_token_budget" not in ctx  # only the phase copy gets the allowance
    assert total["input_tokens"] == total["output_tokens"] == 600
    assert budget.snapshot()["actual"] == {"input_tokens": 600, "output_tokens": 600}
    assert not budget.snapshot()["overrun"]
    assert [options["max_tokens"] for _, options in script.requests] == [24000, 23900, 23800, 23700, 23600, 23500]


def test_non_mybot_writer_keeps_existing_four_tool_round_ceiling():
    ctx = {"_chat_gate_config": {"orchestration_final_input_reserve_tokens": 240000,
                                "orchestration_final_output_reserve_tokens": 24000}, "_skip_todo_plan": True}
    script = ScriptedResearch({})
    with real_runtime(script), patch.object(orchestrator, "research_main_tools", return_value=list(TOOLS)):
        result, _, _ = harness(ctx, max_iter=24)
    assert script.handled == ["load_analysis_guide", "read_run_file", "read_run_file", "read_run_file"]
    assert len(script.requests) == 5 and not script.requests[-1][1].get("tools")
    assert result[0] == REPORT


@pytest.mark.parametrize("stop_reason", ["expired", "zero", "stopped"])
def test_final_deadline_and_stop_never_reopen_tool_or_model_execution(stop_reason):
    now = time.monotonic()
    cancel = threading.Event()
    if stop_reason == "stopped":
        cancel.set()
    final_deadline = {"expired": now - 1, "zero": 0, "stopped": now + 60}[stop_reason]
    ctx = context(_hard_deadline_monotonic=now - 10,
                  _final_deadline_monotonic=final_deadline, _cancel_event=cancel)
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    with real_runtime(script):
        result, total, _ = harness(ctx)
    assert result[1] == "deterministic" and not result[0]
    assert script.requests == [] and script.handled == []
    assert total["input_tokens"] == total["output_tokens"] == 0


def test_stage_uses_remaining_parent_allowance_instead_of_resetting_the_total_budget():
    ctx = context()
    parent = TokenBudget(100000, 1000, final_input_reserve=100000, final_output_reserve=1000,
                         cache_discount_percent=100)
    prior = parent.reserve(100, 100, final=True)
    parent.commit(prior, usage(100, 100))
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    with real_runtime(script):
        result, total, budget = harness(ctx, budget=parent)
    assert result[:2] == (REPORT, "harness")
    assert script.requests[0][1]["max_tokens"] == 900
    assert all(row["budget"] == {"input_tokens": 99900, "output_tokens": 900} for row in script.phases)
    assert total["output_tokens"] == 600 and budget.snapshot()["actual"]["output_tokens"] == 700


def test_aggregate_output_allowance_bounds_all_tool_rounds_and_repair_attempts():
    ctx = context(_regular_token_budget={"input_tokens": 240000, "output_tokens": 350})
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    with real_runtime(script):
        result, total, budget = harness(ctx, max_iter=24)
    assert result[1] == "deterministic"
    assert len(script.requests) == 4 and len(script.handled) == 4
    assert [options["max_tokens"] for _, options in script.requests] == [350, 250, 150, 50]
    assert total["output_tokens"] == 350 == budget.snapshot()["actual"]["output_tokens"]
    assert ctx["_regular_token_budget"]["output_tokens"] == 350
    assert not budget.snapshot()["overrun"]


def test_aggregate_input_allowance_checks_actual_projected_requests_before_next_call():
    ctx = context(_regular_token_budget={"input_tokens": 50000, "output_tokens": 24000})
    script = ScriptedResearch(ctx["_mybot_research_findings_state"], measured_input=True)
    with real_runtime(script):
        result, total, budget = harness(ctx, max_iter=24)
    assert result[1] == "deterministic" and len(script.requests) < 6
    assert 0 < total["input_tokens"] <= 50000
    assert total["input_tokens"] == budget.snapshot()["actual"]["input_tokens"]
    assert sum(runtime._request_input_bound(messages, options.get("tools")) for messages, options in script.requests) == total["input_tokens"]
    assert all(row["budget"]["input_tokens"] <= 50000 for row in script.phases)
    assert not budget.snapshot()["overrun"]


@pytest.mark.parametrize("key", ["input_tokens", "output_tokens"])
def test_explicit_zero_inherited_allowance_stays_zero_and_never_calls_provider(key):
    inherited = {"input_tokens": 240000, "output_tokens": 24000, key: 0}
    ctx = context(_regular_token_budget=inherited)
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    with real_runtime(script):
        result, _, budget = harness(ctx)
    assert result[1] == "deterministic" and not script.requests and not script.handled
    assert ctx["_regular_token_budget"] == inherited
    assert budget.snapshot()["actual"] == {"input_tokens": 0, "output_tokens": 0}


def test_more_rounds_do_not_restore_unauthorized_write_tools():
    ctx = context(_mybot_research_findings_state={"record": {"theses": [{"status": "verified"}]}})
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    async def provider(_model, messages, **options):
        script.requests.append((copy.deepcopy(messages), options))
        return tool_call("send_email", 0) if len(script.requests) == 1 else answer()
    script.provider = provider
    with real_runtime(script):
        result, _, _ = harness(ctx)
    assert result[0] == REPORT and script.handled == []
    assert all(row.get("function", {}).get("name") != "send_email" for row in script.requests[0][1]["tools"])
    assert any(row.get("role") == "tool" and "未挂载工具" in row.get("content", "") for row in script.requests[-1][0])


def test_long_valid_report_with_coverage_gaps_is_retained_and_repairs_share_allowance():
    ctx = context(_mybot_research_findings_state={"record": {"theses": [{"status": "verified"}]}},
                  _regular_token_budget={"input_tokens": 50000, "output_tokens": 500})
    long_report = REPORT + "\n\n" + "经营现金流覆盖债务两倍，因此应按来源披露与季度口径复核，不能用缺失数据推导否定结论。" * 30
    requested = []
    async def writer(_model, _messages, **kwargs):
        requested.append(kwargs["max_tokens"])
        return answer(long_report)
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    script.provider = writer
    with real_runtime(script):
        result, total, _ = harness(ctx, required=("完全不同的待核验经营指标",))
    assert result[0] == long_report and result[1] == "harness_partial"
    assert len(ctx["_report_harness_audit"]["attempts"]) == 2
    assert requested == [500, 400] and total["output_tokens"] == 200
    assert "初步研究结论" not in result[0]


def test_report_phase_reuses_outer_plan_without_an_unmetered_todo_request():
    from unittest.mock import AsyncMock
    ctx = context()
    ctx.pop("_skip_todo_plan", None)
    script = ScriptedResearch(ctx["_mybot_research_findings_state"])
    with real_runtime(script), patch.object(runtime, "plan_todo_items", new=AsyncMock(return_value=[])) as planner:
        result, total, _ = harness(ctx)
    planner.assert_not_awaited()
    assert result[:2] == (REPORT, "harness")
    assert total["input_tokens"] == total["output_tokens"] == 600
    assert "_skip_todo_plan" not in ctx  # this is a phase-only policy
