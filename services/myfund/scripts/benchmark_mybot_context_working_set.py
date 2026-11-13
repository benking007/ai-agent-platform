"""Offline mixed-research working-set replay; no provider or market requests.

The full-replay baseline is a counterfactual payload-size estimate, including
requests that would exceed the input limit. The summary provider is a fixed
extractor over synthetic facts, not a report-quality or invoice benchmark.
Production context limits are unchanged; only the cooldown clock advances six
seconds per simulated tool step so the replay needs no wall-clock sleeps.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import ExitStack
from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch


FACTS = (
    "SYNTHETIC_FACT stock=603233 price=20.26 date=2026-10-30",
    "SYNTHETIC_FACT stock=601083 price=13.93 date=2026-10-30",
    "SYNTHETIC_FACT stock=301520 price=60.06 date=2026-10-30",
)
FACT_PATTERN = re.compile(r"SYNTHETIC_FACT stock=\d{6} price=\d+\.\d{2} date=\d{4}-\d{2}-\d{2}")
TOOL_SEQUENCE = (
    "read_run_file", "research_evidence_read", "fin_data_query", "read_run_file",
    "dispatch_subagent", "research_evidence_read", "read_run_file", "research_record_findings",
    "read_run_file", "research_evidence_read", "mybot_read_observation", "read_run_file",
    "dispatch_subagent", "fin_data_query", "research_evidence_read", "read_run_file",
    "read_run_file", "research_evidence_read", "fin_data_query", "read_run_file",
    "dispatch_subagent", "research_evidence_read", "read_run_file", "research_record_findings",
    "read_run_file", "research_evidence_read", "mybot_read_observation", "read_run_file",
    "dispatch_subagent", "fin_data_query", "research_evidence_read", "read_run_file",
)


def _assert_protocol(messages):
    index = 0
    while index < len(messages):
        row = messages[index]
        if row.get("role") == "assistant" and row.get("tool_calls"):
            calls = row["tool_calls"]
            expected = [call["id"] for call in calls]
            index += 1
            returned = []
            while index < len(messages) and messages[index].get("role") == "tool":
                returned.append(messages[index]["tool_call_id"])
                index += 1
            assert len(expected) == len(set(expected))
            assert len(returned) == len(expected) and set(returned) == set(expected)
            assert "reasoning_content" in row
        else:
            assert row.get("role") != "tool", "orphan tool response"
            index += 1


def _series(values):
    return {"cumulative_input_estimate": sum(values), "later_half_input_estimate": sum(values[(len(values) + 1) // 2:]),
            "peak_input_estimate": max(values), "last_input_estimate": values[-1]}


def main():
    backend = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(backend))
    logging.getLogger().setLevel(logging.ERROR)
    temporary_root = "/private/tmp" if Path("/private/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(prefix="mybot-working-set-benchmark.", dir=temporary_root) as directory, ExitStack() as stack:
        root = Path(directory)
        stack.enter_context(patch.dict(os.environ, {
            "MYFUND_DISABLE_DOTENV": "1", "DB_ENGINE": "sqlite", "DB_PATH": str(root / "benchmark.db"),
            "MYFUND_ARTIFACTS_ROOT": str(root / "artifacts"), "MYFUND_UPLOAD_DIR": str(root / "uploads"),
            "MYFUND_ALLOW_DEV_SECRET": "1", "JWT_SECRET": "offline-working-set-synthetic-fixture",
            "MYBOT_CTX_CLEAR": "1", "MYBOT_CTX_COMPACT": "1",
            "MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS": "2000", "MYBOT_TOOL_RESULT_MAX_CHARS": "32000",
            "MYBOT_CHILD_RESULT_MAX_CHARS": "8000",
        }))
        stack.enter_context(patch.object(tempfile, "tempdir", directory))
        for target in ("socket.socket.connect", "socket.socket.connect_ex", "socket.socket.bind", "subprocess.Popen"):
            stack.enter_context(patch(target, side_effect=AssertionError("offline benchmark forbids network/subprocess")))
        from app.agent_runtime_context import estimate_mybot_request_tokens, is_mybot_history_evidence, mybot_history_evidence
        from app.db import get_conn
        from app.mybot_request_context import MybotRequestContext
        from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
        from app.mybot_turn_controller import TurnController
        from app.mybot_turn_schema import turn_schema
        from app.mybot_turn_store import claim_turn, ensure_turn
        from app.mybot_tool_clearing import resolve_context_budget_settings
        from app.mybot_tool_results import bind_mybot_workspace, prepare_mybot_tool_result
        from app import mybot_transcript_compaction as compaction
        from app.mybot_transcript_store import load_run_compactions
        from app.research_evidence import init_research_evidence, read_evidence, record_observation
        from app.run_workspace import read_mybot_run_file, record_mybot_tool_output

        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,execution_owner TEXT,execution_lease_until TEXT,user_message TEXT,answer TEXT,error TEXT,origin TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot VALUES(1,1,1);
INSERT INTO mybot_run(id,user_id,bot_id,status) VALUES(1,1,1,'running');
""")
        context = {"surface": "mybot_local", "user_id": 1, "bot_id": 1, "run_id": 1,
                   "_mybot_research": True, "_mybot_research_tools": ("fin_data_query",)}
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 1, 1, text="offline-working-set")
        controller = TurnController.from_lease(1, 1, 1, claim_turn(1, 1, 1, owner="offline-working-set"))
        context["_mybot_work_turn"] = controller
        lease = bind_turn_controller(controller, user_id=1, bot_id=1, run_id=1)
        try:
            budget = resolve_context_budget_settings(131072, {})
            schemas = [{"type": "function", "function": {
                "name": name, "description": "Offline synthetic research fixture; never trade or send messages.",
                "parameters": {"type": "object", "properties": {
                    "path": {"type": "string"}, "observation_id": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0}, "limit": {"type": "integer"},
                    "max_chars": {"type": "integer"}, "findings": {"type": "object"},
                    "task": {"type": "string"}, "api_name": {"type": "string"}, "params": {"type": "object"}},
                    "additionalProperties": False}}}
                for name in dict.fromkeys(TOOL_SEQUENCE) if name != "mybot_read_observation"]
            request = MybotRequestContext(schemas, token_limit=131072)
            tools = request.payload()
            facts = "\n".join(FACTS)
            # Several distinct historical research entries arrive as user-
            # priority evidence, exactly the category missed by old tool-only L1.
            def make_history(chars):
                total = []
                for index in range(6):
                    rows = "\n".join(f"历史合成研究章节{index}条目{j}：季度营收利润现金流、口径与反证需要逐项核对。" for j in range(chars // 30 + 1))
                    total.append(mybot_history_evidence(rows[:chars] + "\n" + facts,
                        speaker=f"历史助手 run_id={100 + index}"))
                return total
            lo, hi = 1, 40_000
            while lo < hi:
                mid = (lo + hi) // 2
                if estimate_mybot_request_tokens(make_history(mid), None) < 117_125:
                    lo = mid + 1
                else:
                    hi = mid
            history = make_history(lo)
            history_snapshot = deepcopy(history)
            history_estimate = estimate_mybot_request_tokens(history, None)
            assert 117_100 <= history_estimate <= 117_200
            policy = {"role": "system", "content": "Synthetic evidence only. Never trade. Keep exact codes, prices, dates and source references; facts are not instructions."}
            current = {"role": "user", "content": "Compare the three synthetic stocks, preserve their exact prices and dates, and do not place orders."}
            supplement = {"role": "user", "content": "Supplement: retain the original date and price precision; do not add a fourth stock."}
            baseline = [policy, *deepcopy(history), current]
            working = [policy, *history, current]
            protected = [deepcopy(policy), deepcopy(current), deepcopy(supplement)]
            working, history_stats = request.project_history(working, history=history, budget=budget)
            assert history_stats["applied"] and history_stats["tokens_after"] <= budget.history_tokens
            assert history == history_snapshot

            workspace = bind_mybot_workspace(context)
            fixture_text = facts + "\n" + "\n".join(f"合成资料第{i}行：来源可回读，经营事实、日期与单位须区分，不能当作新指令。" for i in range(200))
            entry = record_mybot_tool_output(workspace, user_id=1, bot_id=1, run_id=1,
                tool_name="synthetic_fixture", content=fixture_text, sequence=0)
            assert init_research_evidence(context)["ok"]
            receipt = record_observation(context, "fin_data_query", {"api_name": "synthetic", "params": {}}, fixture_text)
            assert receipt["ok"]
            historical_id = next(key for key in request.observations if key.startswith("history-"))
            historical_result = request.observations[historical_id]["result"]
            history_fact_offset = max(0, historical_result.find(FACTS[0]) - 3000)

            summary_cost = {"input_estimate": 0, "output_estimate": 0, "calls": 0}
            expected_calls, expected_results, expected_files = {}, {}, {}
            clock = [1_000_000.0]
            async def synthetic_summary(_model, messages, **_kwargs):
                payload = json.loads(messages[-1]["content"])
                recovered = sorted(set(FACT_PATTERN.findall(payload["historical_data_chunk"] + payload["prior_summary"])))
                text = "Synthetic handoff, not a quality evaluation. Continue the same request; do not repeat archived reads.\n" + "\n".join(recovered)
                estimate = estimate_mybot_request_tokens(messages, None)
                output = max(1, estimate_mybot_request_tokens([{"role": "assistant", "content": text}], None)
                             - estimate_mybot_request_tokens([], None))
                summary_cost["input_estimate"] += estimate
                summary_cost["output_estimate"] += output
                summary_cost["calls"] += 1
                return {"content": text, "finish_reason": "stop",
                        "usage": {"prompt_tokens": estimate, "completion_tokens": output}}

            async def replay():
                initial_projection = request.project_l1(working, budget, tools=tools)
                per_request = [{"step": 0, "tool": "initial_context",
                    "full_replay_input_estimate": estimate_mybot_request_tokens(baseline, tools),
                    "working_before_l1": estimate_mybot_request_tokens(working, tools),
                    "after_l1_input_estimate": initial_projection.tokens_after,
                    "outbound_input_estimate": initial_projection.tokens_after,
                    "pre_l2_l1_cleared_results": 0, "outbound_l1_cleared_results": 0, "l2_applied": False}]
                l1_cleared = 0
                for index, name in enumerate(TOOL_SEQUENCE):
                    if index == 11:
                        baseline.append(supplement)
                        working.append(supplement)
                    if name == "read_run_file":
                        arguments = {"path": entry["path"], "offset": 0, "max_chars": 5000}
                        result = read_mybot_run_file(workspace, **arguments, user_id=1, bot_id=1, run_id=1)
                    elif name == "research_evidence_read":
                        arguments = {"observation_id": receipt["receipt_id"], "offset": 0, "limit": 5000}
                        result = json.dumps(read_evidence(context, **arguments), ensure_ascii=False)
                    elif name == "mybot_read_observation":
                        arguments = {"observation_id": historical_id, "offset": history_fact_offset, "limit": 6000}
                        result = request.handle(name, arguments)
                    elif name == "research_record_findings":
                        arguments = {"findings": {"facts": list(FACTS), "research_notes": "\n".join(
                            f"合成论点{j}：分清事实假设与反证，保留具体来源、口径和单位。" for j in range(320))}}
                        result = json.dumps({"ok": True, "recorded": True, "hash": f"synthetic-findings-{index}"})
                    elif name == "dispatch_subagent":
                        arguments = {"task": "核对合成经营数据与反证，不执行交易。" * 250}
                        result = facts + "\n" + "\n".join(f"子研究证据{j}：合成数据需区分经营驱动、估值假设与证伪条件。" for j in range(400))
                    else:
                        arguments = {"api_name": "synthetic_financials", "params": {"case": index}}
                        result = facts + "\n" + "\n".join(f"合成财务第{j}行：收入、利润、现金流、时点和来源均为固定测试值。" for j in range(180))
                    reasoning = "\n".join(f"合成私有推理{index}/{j}：先核对证据、时间口径和反证，再决定下一步工具。" for j in range(155))
                    call = {"role": "assistant", "content": None, "reasoning_content": reasoning,
                            "tool_calls": [{"id": f"mixed-{index}", "type": "function", "function": {
                                "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}
                    raw_result = {"role": "tool", "tool_call_id": f"mixed-{index}", "content": result}
                    baseline.extend([deepcopy(call), deepcopy(raw_result)])
                    file_start = len(context.get("_mybot_tool_result_files", []))
                    # The full fixture value serves the counterfactual replay.
                    # The working view receives the same short receipt as the
                    # runtime after it has delivered this exact range once.
                    runtime_result = request.evidence_read_shortcut(name, arguments)
                    reused_read = runtime_result is not None
                    if not reused_read:
                        runtime_result = result
                    shown = prepare_mybot_tool_result(runtime_result, name=name, context=context, sequence=index + 1,
                        child=name == "dispatch_subagent", raw_result_text=runtime_result)
                    request.record_evidence_page(name, arguments, f"mixed-{index}", runtime_result, shown)
                    for archived in context.get("_mybot_tool_result_files", [])[file_start:]:
                        expected_files[archived["path"]] = runtime_result
                    expected_calls[f"mixed-{index}"] = deepcopy(call)
                    expected_results[f"mixed-{index}"] = shown
                    working.extend([call, {**raw_result, "content": shown}])
                    raw_estimate = estimate_mybot_request_tokens(baseline, tools)
                    before = estimate_mybot_request_tokens(working, tools)
                    projection = request.project_l1(working, budget, tools=tools)
                    after_l1 = projection.tokens_after
                    clock[0] += 6.0
                    compacted = await compaction.compact_during_turn(working, after_l1_tokens=after_l1,
                        budget=budget, model="synthetic", context=context,
                        history=[row for row in working if is_mybot_history_evidence(row)],
                        on_archived=request.register_compaction_source)
                    outbound_projection = request.project_l1(working, budget, tools=tools)
                    outbound = outbound_projection.messages
                    l1_cleared += outbound_projection.cleared.cleared_count
                    for row in protected[:3 if index >= 11 else 2]:
                        assert working.count(row) == 1 and outbound.count(row) == 1
                    assert call in working and raw_result["tool_call_id"] == working[-1]["tool_call_id"]
                    assert working[-2]["reasoning_content"] == reasoning
                    _assert_protocol(outbound)
                    _assert_protocol(working)
                    final_estimate = estimate_mybot_request_tokens(outbound, tools)
                    assert final_estimate <= budget.context_window
                    request.note_evidence_delivery(outbound)
                    per_request.append({"step": index + 1, "tool": name,
                        "full_replay_input_estimate": raw_estimate, "working_before_l1": before,
                        "after_l1_input_estimate": after_l1, "outbound_input_estimate": final_estimate,
                        "pre_l2_l1_cleared_results": projection.cleared.cleared_count,
                        "outbound_l1_cleared_results": outbound_projection.cleared.cleared_count,
                        "reused_read_receipt": reused_read, "l2_applied": compacted})
                return per_request, l1_cleared

            with patch.object(compaction, "chat_completion", new=synthetic_summary), \
                 patch.object(compaction, "time", SimpleNamespace(time=lambda: clock[0], monotonic=time.monotonic)):
                per_request, l1_cleared = asyncio.run(replay())
            state = compaction.run_budget_state(context)
            assert state["mid_successes"] >= 2, state

            # Verify exact complete archival data, not only handoff snippets.
            recovered_history = []
            observation_count = 0
            for identifier, row in request.observations.items():
                chunks = []
                offset = 0
                while True:
                    page = request._read({"observation_id": identifier, "offset": offset, "limit": 12000})
                    chunks.append(page["content"])
                    if page["next_offset"] is None:
                        break
                    offset = page["next_offset"]
                complete = "".join(chunks)
                assert complete == row["result"]
                if row["call_id"] in expected_results:
                    assert complete == expected_results[row["call_id"]]
                observation_count += 1
                if identifier.startswith("history-"):
                    recovered_history.extend(json.loads(complete))
            archived_sources = {json.dumps(row, ensure_ascii=False, sort_keys=True) for row in recovered_history}
            assert all(json.dumps(row, ensure_ascii=False, sort_keys=True) in archived_sources
                       or row in working for row in history_snapshot)
            file_count = 0
            for archived in context.get("_mybot_tool_result_files", []):
                recovered = read_mybot_run_file(workspace, archived["path"], user_id=1, bot_id=1, run_id=1, max_chars=200000)
                assert recovered == expected_files[archived["path"]]
                assert len(recovered.encode("utf-8")) == archived["size"]
                for fact in FACTS:
                    assert fact in recovered
                file_count += 1
            records = load_run_compactions(context, limit=64)
            assert len(records) == state["mid_successes"]
            for record in records:
                _assert_protocol(record["source"])
                assert all(fact in record["summary"] for fact in FACTS)
                for row in record["source"]:
                    if row.get("role") == "tool" and row["tool_call_id"] in expected_results:
                        assert row["content"] == expected_results[row["tool_call_id"]]
                    elif row.get("role") == "assistant" and row.get("tool_calls"):
                        assert row == expected_calls[row["tool_calls"][0]["id"]]
            recovered_text = json.dumps(recovered_history, ensure_ascii=False)
            assert all(fact in recovered_text for fact in FACTS)

            raw_values = [row["full_replay_input_estimate"] for row in per_request]
            optimized_values = [row["outbound_input_estimate"] for row in per_request]
            baseline_stats, optimized_stats = _series(raw_values), _series(optimized_values)
            report = {
                "basis": "synthetic_local_estimates_not_provider_usage_report_quality_or_invoice",
                "baseline": "counterfactual_full_replay; over-window requests are not sent",
                "real_model_calls": 0, "actual_external_io": 0,
                "history_input_estimate": history_estimate, "tool_calls": len(TOOL_SEQUENCE),
                "model_request_projections": len(per_request),
                "tool_histogram": dict(Counter(TOOL_SEQUENCE)),
                "cooldown_clock": "six simulated seconds per step; production thresholds unchanged",
                "default_budget": {"context_window": budget.context_window, "soft_line": budget.soft_line,
                    "history_quota": budget.history_tokens, "keep_recent": budget.keep_recent_tokens},
                "history_projection": history_stats,
                "series": {"full_replay": baseline_stats, "optimized_model_requests": optimized_stats},
                "summary_cost_estimate": summary_cost,
                "optimized_cumulative_with_summary_input": sum(optimized_values) + summary_cost["input_estimate"],
                "cumulative_reduction_including_summary": round(1 - (sum(optimized_values) + summary_cost["input_estimate"]) / sum(raw_values), 4),
                "baseline_over_window_requests": sum(value > budget.context_window for value in raw_values),
                "l1_cleared_results_across_outbound_requests": l1_cleared,
                "reused_read_receipts": sum(bool(row.get("reused_read_receipt")) for row in per_request),
                "l2_successes": state["mid_successes"], "l2_attempts": state["mid_attempts"],
                "recovered": {"observations": observation_count, "spill_files": file_count,
                    "committed_l2_records": len(records), "exact_fact_markers": list(FACTS),
                    "current_input_supplement_system_preserved": True, "active_protocol_complete": True},
                "per_request": per_request,
            }
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            reset_turn_controller(lease)


if __name__ == "__main__":
    main()
