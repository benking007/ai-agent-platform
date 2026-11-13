"""Offline 32-tool context benchmark; estimates only, no provider API or secrets.

Runs in a disposable SQLite/filesystem sandbox. The L2 model is a deterministic
stub, so this measures repeated payload volume and recovery, not report quality.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


def main():
    backend = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(backend))
    with tempfile.TemporaryDirectory(prefix="mybot-context-benchmark.") as directory:
        root = Path(directory)
        settings = {"MYFUND_DISABLE_DOTENV": "1", "DB_ENGINE": "sqlite",
            "DB_PATH": str(root / "benchmark.db"), "MYFUND_ARTIFACTS_ROOT": str(root / "artifacts"),
            "MYFUND_ALLOW_DEV_SECRET": "1", "JWT_SECRET": "synthetic-context-benchmark-no-service",
            "MYBOT_CTX_COMPACT": "1"}
        with patch.dict(os.environ, settings), patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), patch("subprocess.Popen", side_effect=AssertionError("subprocess forbidden")):
            from app import config
            from app.db import get_conn
            from app.agent_runtime_context import estimate_mybot_request_tokens
            from app.mybot_tool_clearing import apply_context_budget, resolve_context_budget_settings
            from app.mybot_tool_results import prepare_mybot_tool_result
            from app.mybot_transcript_compaction import compact_during_turn, STATE_KEY
            from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
            from app.mybot_turn_controller import TurnController
            from app.mybot_turn_schema import turn_schema
            from app.mybot_turn_store import claim_turn, ensure_turn
            from app.run_workspace import read_mybot_run_file

            with get_conn() as conn:
                conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,execution_owner TEXT,execution_lease_until TEXT,user_message TEXT,answer TEXT,error TEXT,origin TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot VALUES(1,1,1);
INSERT INTO mybot_run(id,user_id,bot_id,status) VALUES(1,1,1,'running');
""")
            context = {"surface": "mybot_local", "user_id": 1, "bot_id": 1, "run_id": 1}
            with get_conn() as conn:
                conn.executescript(turn_schema())
            ensure_turn(1, 1, 1, text="benchmark")
            controller = TurnController.from_lease(1, 1, 1, claim_turn(1, 1, 1, owner="benchmark"))
            context["_mybot_work_turn"] = controller
            token = bind_turn_controller(controller, user_id=1, bot_id=1, run_id=1)
            tools = [{"type": "function", "function": {"name": name, "description": "Synthetic read-only source",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}}
                for name in ("fin_data_query", "read_run_file")]
            initial = [{"role": "system", "content": "Only synthetic data. Never trade. Preserve exact evidence dates and IDs."},
                       {"role": "user", "content": "Compare synthetic stock cases. Preserve all source references; do not place orders."}]
            raw, bypass = deepcopy(initial), deepcopy(initial)
            budget = resolve_context_budget_settings(131072)
            series = {name: [] for name in ("raw", "l1", "l1_bypass")}
            full_results = []
            try:
                for index in range(32):
                    call = {"role": "assistant", "content": None, "reasoning_content": f"private-{index}",
                        "tool_calls": [{"id": f"call-{index}", "type": "function", "function": {
                            "name": "fin_data_query", "arguments": json.dumps({"case": index})}}]}
                    result = f"CASE={index} DATE=2099-01-01 REVENUE={1000 + index}; " + "synthetic financial detail " * 900 + f" END={index}"
                    full_results.append(result)
                    raw.extend([deepcopy(call), {"role": "tool", "tool_call_id": f"call-{index}", "content": result}])
                    projected = prepare_mybot_tool_result(result, name="fin_data_query", context=context, sequence=index)
                    bypass.extend([deepcopy(call), {"role": "tool", "tool_call_id": f"call-{index}", "content": projected}])
                    series["raw"].append(estimate_mybot_request_tokens(raw, tools))
                    series["l1"].append(estimate_mybot_request_tokens(apply_context_budget(raw, budget, tools=tools).messages, tools))
                    series["l1_bypass"].append(estimate_mybot_request_tokens(apply_context_budget(bypass, budget, tools=tools).messages, tools))
                # Read back every complete UTF-8 result, not only the preview.
                entries = context["_mybot_tool_result_files"]
                recovered = [read_mybot_run_file(context["_run_workspace"], entry["path"], user_id=1, bot_id=1, run_id=1,
                                                 max_chars=200000) for entry in entries]
                assert recovered == full_results
                assert raw[:2] == initial and len(tools) == 2
                # Force a small L2 line as an isolated mechanism stress test.
                compact_budget = resolve_context_budget_settings(131072, {
                    "MYBOT_CTX_COMPACT_AT_TOKENS": 8000, "MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS": 2000,
                    "MYBOT_CTX_LOOKAHEAD_TOKENS": 1000})
                working = deepcopy(bypass)
                async def synthetic_summary(_model, _messages, **_kwargs):
                    return {"content": "Synthetic handoff: compare cases 0-31, date 2099-01-01; no orders. Full source paths remain recoverable.",
                            "finish_reason": "stop", "usage": {"prompt_tokens": 100, "completion_tokens": 24}}
                with patch("app.mybot_transcript_compaction.chat_completion", side_effect=synthetic_summary):
                    accepted = asyncio.run(compact_during_turn(working, after_l1_tokens=estimate_mybot_request_tokens(working, tools),
                        budget=compact_budget, model="synthetic", context=context))
                assert accepted and context[STATE_KEY]["mid_attempted"]
                assert working[0] == initial[0] and initial[1] in working
                summary = {name: {"cumulative_input_estimate": sum(values),
                    "later_half_input_estimate": sum(values[16:]), "last_request_estimate": values[-1]}
                    for name, values in series.items()}
                report = {"basis": "offline_request_estimate_not_provider_usage", "tool_calls": 32,
                    "real_model_calls": 0, "tools_unchanged": True, "full_results_recovered": len(recovered),
                    "default_budget": {"effective": budget.effective_compact_line, "soft": budget.soft_line},
                    "series": summary, "l2_stress": {"synthetic_summary_model": True, "accepted": accepted,
                    "before_estimate": estimate_mybot_request_tokens(bypass, tools),
                    "after_estimate": estimate_mybot_request_tokens(working, tools),
                    "forced_compact_at": 8000}}
                baseline = summary["raw"]["later_half_input_estimate"]
                report["later_half_reduction"] = {name: round(1 - summary[name]["later_half_input_estimate"] / baseline, 4)
                    for name in ("l1", "l1_bypass")}
                assert report["later_half_reduction"]["l1"] > .4
                assert report["later_half_reduction"]["l1_bypass"] > .8
                print(json.dumps(report, ensure_ascii=False, indent=2))
            finally:
                reset_turn_controller(token)


if __name__ == "__main__":
    main()
