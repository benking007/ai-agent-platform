# -*- coding: utf-8 -*-
"""主子 Agent run 隔离域：目录、工具、原子写与 graceful stop。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import config  # noqa: E402
from app.agent_runtime import run_agent  # noqa: E402
from app.agent_tools import TOOL_REGISTRY, invoke_tool  # noqa: E402
from app.run_workspace import (  # noqa: E402
    CHILD_RESULT_UNTRUSTED_MARKER,
    RunWorkspacePathError,
    create_child_workspace,
    create_run_workspace,
    import_input_file,
    read_run_file,
    record_tool_output,
    write_child_result,
)


def _assignment(subtask_id: str = "r01_t01") -> dict:
    return {
        "subtask_id": subtask_id,
        "scope_hash": "sha256:test-scope",
        "objective": "核验事实",
        "required_dimensions": ["price"],
        "target_gap_ids": ["initial:price"],
    }


def _result(status: str = "partial") -> dict:
    return {
        "schema_version": 1,
        "status": status,
        "coverage": {
            "required_dimensions": ["price"],
            "covered_dimensions": [],
            "missing_dimensions": ["price"],
            "score": 0.0,
        },
        "facts": [],
        "calculations": [],
        "gaps": [
            {
                "id": "gap_price",
                "dimension": "price",
                "description": "尚缺价格证据",
                "severity": "blocking",
                "retryable": True,
                "desired_evidence": "最新价格",
                "attempted_request_hashes": [],
            }
        ],
        "errors": [],
        "summary": "已有信息不足，保留缺口。",
        "runtime": {},
    }


def _tool_response() -> dict:
    return {
        "content": "准备调用工具",
        "usage": {"input_tokens": 3, "output_tokens": 2},
        "finish_reason": "tool_calls",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "agim_now", "arguments": "{}"},
            }
        ],
    }


def _answer_response(payload: dict) -> dict:
    return {
        "content": json.dumps(payload, ensure_ascii=False),
        "usage": {"input_tokens": 4, "output_tokens": 3},
        "finish_reason": "stop",
        "tool_calls": None,
    }


class RunIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root_patch = patch.object(config, "ARTIFACTS_ROOT", Path(self.temp.name))
        self.root_patch.start()

    def tearDown(self) -> None:
        self.root_patch.stop()
        self.temp.cleanup()

    def _parent(self, user: int = 7, task: int = 42, run: int = 99) -> Path:
        return create_run_workspace(user, task, run)

    def test_child_directory_shape_and_cross_scope_reads_are_rejected(self):
        parent = self._parent()
        child_1 = create_child_workspace(parent, 1, 1, _assignment())
        child_2 = create_child_workspace(
            parent, 1, 2, _assignment("r01_t02")
        )
        other_run = self._parent(run=100)
        other_run_child = create_child_workspace(
            other_run, 1, 1, _assignment()
        )
        other_user = self._parent(user=8)
        other_user_child = create_child_workspace(
            other_user, 1, 1, _assignment()
        )

        self.assertEqual(
            child_1.relative_to(parent).parts,
            ("children", "round_01", "child_01"),
        )
        self.assertTrue((child_1 / "manifest.json").is_file())
        self.assertTrue((child_1 / "inputs").is_dir())
        self.assertTrue((child_1 / "derived").is_dir())
        self.assertIn(
            '"child_id": "child_01"',
            read_run_file(
                child_1,
                "manifest.json",
                user_id=7,
                task_id=42,
                run_id=99,
                require_identity=True,
            ),
        )
        with self.assertRaises(RunWorkspacePathError):
            read_run_file(
                child_1,
                child_2 / "manifest.json",
                user_id=7,
                task_id=42,
                run_id=99,
                require_identity=True,
            )
        with self.assertRaises(RunWorkspacePathError):
            read_run_file(
                other_run_child,
                "manifest.json",
                user_id=7,
                task_id=42,
                run_id=99,
                require_identity=True,
            )
        with self.assertRaises(RunWorkspacePathError):
            read_run_file(
                other_user_child,
                "manifest.json",
                user_id=7,
                task_id=42,
                run_id=99,
                require_identity=True,
            )

    def test_child_summary_indexes_materialized_paths_without_duplicate_buckets(self):
        parent = self._parent()
        source = Path(self.temp.name) / "kline_daily.json"
        source.write_text('{"payload":{"technical_summary":{"as_of":"2026-09-01"}}}', encoding="utf-8")
        import_input_file(parent, source, label="legacy_snapshot")

        child = create_child_workspace(parent, 1, 1, _assignment())
        summary = json.loads(
            (child / "inputs" / "parent_manifest_summary.json").read_text(
                encoding="utf-8"
            )
        )
        indexed = summary["available_files"]
        self.assertEqual(
            indexed[0]["parent_path"],
            "inputs/legacy_snapshot_kline_daily.json",
        )
        self.assertEqual(
            indexed[0]["path"],
            "inputs/legacy_snapshot_kline_daily.json",
        )
        self.assertTrue((child / indexed[0]["path"]).is_file())
        self.assertNotIn("inputs/shared/inputs/", indexed[0]["path"])

    def test_tool_output_and_result_use_same_directory_atomic_replace(self):
        parent = self._parent()
        child = create_child_workspace(parent, 1, 1, _assignment())
        real_replace = os.replace
        calls: list[tuple[Path, Path]] = []

        def tracking_replace(source, target):
            calls.append((Path(source), Path(target)))
            return real_replace(source, target)

        with patch("app.run_workspace.os.replace", side_effect=tracking_replace):
            tool_entry = record_tool_output(
                child,
                sequence=1,
                tool_name="quote_a_realtime",
                content='{"price": 10.5}',
            )
            result_path = write_child_result(
                child,
                _result(),
                status="partial",
                user_id=7,
                task_id=42,
                run_id=99,
            )

        targets = {target for _source, target in calls}
        self.assertIn(child / tool_entry["path"], targets)
        self.assertIn(result_path, targets)
        for source, target in calls:
            self.assertEqual(source.parent, target.parent)
            self.assertTrue(source.name.startswith(".tmp-"))
        self.assertFalse(list(child.rglob(".tmp-*")))

    def test_read_child_result_schema_and_cross_run_guard(self):
        parent = self._parent()
        child = create_child_workspace(parent, 1, 1, _assignment())
        write_child_result(
            child,
            _result(),
            status="partial",
            user_id=7,
            task_id=42,
            run_id=99,
        )
        context = {
            "_agent_role": "automation_parent",
            "_orchestration_context": True,
            "_parent_run_workspace": str(parent),
            "_run_workspace": str(parent),
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        allowed = asyncio.run(
            invoke_tool(
                "read_child_result",
                {"round": 1, "child_id": "child_01"},
                context=context,
            )
        )
        traversal = asyncio.run(
            invoke_tool(
                "read_child_result",
                {"round": 1, "child_id": "../child_01"},
                context=context,
            )
        )
        cross_run = asyncio.run(
            invoke_tool(
                "read_child_result",
                {"round": 1, "child_id": "child_01"},
                context={**context, "run_id": 100},
            )
        )
        no_workspace = asyncio.run(
            invoke_tool(
                "read_child_result",
                {"round": 1, "child_id": "child_01"},
                context={"_agent_role": "automation_parent", "user_id": 7},
            )
        )

        self.assertIn(CHILD_RESULT_UNTRUSTED_MARKER, allowed)
        self.assertIn('"status":"partial"', allowed)
        self.assertIn("child_id 必须为 child_NN", traversal)
        self.assertIn("身份不匹配", cross_run)
        self.assertIn("不是主子 Agent 编排场景", no_workspace)
        schema = TOOL_REGISTRY["read_child_result"].schema["parameters"]
        self.assertEqual(schema["required"], ["round", "child_id"])
        self.assertNotIn("path", schema["properties"])


class GracefulStopTests(unittest.IsolatedAsyncioTestCase):
    async def test_max_iter_without_evidence_keeps_zero_coverage(self):
        response = {"content": "继续核验", "finish_reason": "max_iter", "tool_calls": None,
                    "usage": {"input_tokens": 1, "output_tokens": 1}}
        with patch("app.agent_runtime.chat_completion", new=AsyncMock(return_value=response)), patch(
            "app.points.get_balance", return_value=100
        ):
            result = await run_agent("flash", "核验价格", role="automation_child", max_iter=4,
                                     tools_allowlist=[], context={
                                         "_run_workspace": str(self.child),
                                         "_automation_assignment": _assignment(),
                                     })
        payload = json.loads(result.answer)
        self.assertEqual(payload["coverage"]["score"], 0)
        self.assertEqual(payload["coverage"]["missing_dimensions"], ["price"])
        self.assertIn("child_max_rounds=4", payload["errors"][0]["message"])

    async def test_invalid_result_json_retains_contract_error_message(self):
        response = {"content": "{invalid-json", "finish_reason": "stop", "tool_calls": None,
                    "usage": {"input_tokens": 1, "output_tokens": 1}}
        with patch("app.agent_runtime.chat_completion", new=AsyncMock(return_value=response)), patch(
            "app.points.get_balance", return_value=100
        ):
            result = await run_agent("flash", "核验价格", role="automation_child", max_iter=4,
                                     tools_allowlist=[], context={"_run_workspace": str(self.child)})
        self.assertEqual(result.finish_reason, "child_json_contract")
        self.assertIn("未产出合法 result.json", result.error)

    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root_patch = patch.object(config, "ARTIFACTS_ROOT", Path(self.temp.name))
        self.root_patch.start()
        parent = create_run_workspace(7, 42, 99)
        self.child = create_child_workspace(parent, 1, 1, _assignment())

    async def asyncTearDown(self) -> None:
        self.root_patch.stop()
        self.temp.cleanup()

    async def test_report_harness_can_request_readonly_data_and_audits_result(self):
        parent = self.child.parents[2]
        captured: list[dict] = []
        calls = {"value": 0}

        async def tool_then_report(_backend, _messages, **kwargs):
            captured.append(kwargs)
            calls["value"] += 1
            if calls["value"] == 1:
                response = _tool_response()
                response["tool_calls"][0]["function"] = {
                    "name": "data_index_search",
                    "arguments": json.dumps({"query": "恒生电子均线"}),
                }
                return response
            return {
                "content": "# 恒生电子均线监控\n\n## 结论\n\n当前材料支持明确判断。",
                "usage": {"input_tokens": 4, "output_tokens": 3},
                "finish_reason": "stop",
                "tool_calls": None,
            }

        context = {
            "_run_workspace": str(parent),
            "_parent_run_workspace": str(parent),
            "_automation_config": {"tool_groups": {"general_data_web": True}},
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        handler = AsyncMock(return_value=('{"matches":[{"path":"/quote"}]}', "🔎"))
        with (
            patch("app.agent_runtime.chat_completion", side_effect=tool_then_report),
            patch("app.agent_runtime._run_handler", new=handler),
            patch(
                "app.agent_runtime.register_user_data_mcp",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.agent_runtime.register_ifund_mcp",
                new=AsyncMock(return_value=True),
            ),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "把已验收材料写成最终报告",
                role="automation_parent",
                mode="synthesis",
                max_iter=4,
                max_tokens=4096,
                tools_allowlist=["data_index_search", "memory_save"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.tool_calls, ["data_index_search"])
        handler.assert_awaited_once()
        mounted = {item["function"]["name"] for item in captured[0].get("tools") or []}
        self.assertIn("data_index_search", mounted)
        self.assertNotIn("memory_save", mounted)
        manifest = json.loads((parent / "manifest.json").read_text(encoding="utf-8"))
        supplement_paths = [
            item.get("path") for item in manifest["files"].get("derived", [])
        ]
        self.assertIn(
            "derived/tool_outputs/0001_data_index_search.json", supplement_paths
        )

    async def test_stop_signal_finishes_current_llm_round_without_new_tool_call(self):
        stop = threading.Event()
        captured: list[dict] = []

        async def fake_chat(_backend, _messages, **kwargs):
            captured.append(kwargs)
            if len(captured) == 1:
                stop.set()
                return _tool_response()
            return _answer_response(_result())

        context = {
            "_run_workspace": str(self.child),
            "_graceful_stop_event": stop,
            "_soft_deadline_monotonic": time.monotonic() + 5,
            "_hard_deadline_monotonic": time.monotonic() + 10,
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        with (
            patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
            patch("app.agent_runtime._run_handler", new=AsyncMock()) as handler,
            patch(
                "app.agent_runtime.openai_tools",
                return_value=[
                    {
                        "type": "function",
                        "function": {
                            "name": "agim_now",
                            "description": "time",
                            "parameters": {"type": "object", "properties": {}},
                        },
                    }
                ],
            ),
            patch("app.agent_runtime.register_user_data_mcp", new=AsyncMock(return_value=True)),
            patch("app.agent_runtime.register_ifund_mcp", new=AsyncMock(return_value=True)),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "执行当前 assignment",
                role="automation_child",
                max_iter=6,
                max_tokens=4096,
                tools_allowlist=["agim_now"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.tool_calls, [])
        handler.assert_not_awaited()
        self.assertEqual(len(captured), 2)
        self.assertIsNotNone(captured[0]["tools"])
        self.assertIsNone(captured[1]["tools"])
        registry = context["_child_execution_registry"]
        self.assertEqual(registry.snapshot()["active_tasks"], 0)
        self.assertEqual(registry.snapshot()["active_threads"], 0)
        child_manifest = json.loads(
            (self.child / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(child_manifest["status"], "partial")
        self.assertTrue((self.child / "derived" / "result.json").is_file())

    async def test_child_token_allowance_stops_tools_and_returns_partial(self):
        captured: list[dict] = []

        async def budget_then_result(_backend, _messages, **kwargs):
            captured.append(kwargs)
            if len(captured) == 1:
                response = _tool_response()
                response["usage"] = {
                    "input_tokens": 80_000,
                    "cached_input_tokens": 0,
                    "output_tokens": 40,
                }
                return response
            response = _answer_response(_result())
            response["usage"] = {"input_tokens": 10, "output_tokens": 5}
            return response

        context = {
            "_run_workspace": str(self.child),
            "_soft_deadline_monotonic": time.monotonic() + 5,
            "_hard_deadline_monotonic": time.monotonic() + 10,
            "_automation_assignment": _assignment(),
            "_automation_config": {"child_max_rounds": 14},
            "_child_token_budget": {
                "input_tokens": 100_000,
                "output_tokens": 50,
                "final_input_reserve": 20_000,
                "final_output_reserve": 10,
                "cache_discount_percent": 50,
            },
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        with (
            patch("app.agent_runtime.chat_completion", side_effect=budget_then_result),
            patch("app.agent_runtime._run_handler", new=AsyncMock()) as handler,
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "执行当前 assignment",
                role="automation_child",
                max_iter=12,
                max_tokens=4096,
                tools_allowlist=["agim_now"],
                context=context,
            )

        handler.assert_not_awaited()
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["max_tokens"], 40)
        self.assertEqual(captured[1]["max_tokens"], 10)
        self.assertEqual(result.finish_reason, "child_budget_partial")
        payload = json.loads(result.answer)
        self.assertEqual(payload["status"], "partial")
        self.assertEqual(payload["errors"][-1]["code"], "CHILD_TOKEN_BUDGET_REACHED")
        self.assertLessEqual(result.usage["input_tokens"], 100_000)
        self.assertLessEqual(result.usage["output_tokens"], 50)

    async def test_configured_evidence_budget_returns_nonempty_retryable_result(self):
        calls = {"value": 0}
        captured_messages = []

        async def always_tool(_backend, messages, **_kwargs):
            calls["value"] += 1
            captured_messages.append(list(messages))
            response = _tool_response()
            response["tool_calls"][0]["id"] = f"call_{calls['value']}"
            response["tool_calls"][0]["function"]["arguments"] = json.dumps(
                {"round": calls["value"]}
            )
            return response

        assignment = _assignment()
        context = {
            "_run_workspace": str(self.child),
            "_soft_deadline_monotonic": time.monotonic() + 5,
            "_hard_deadline_monotonic": time.monotonic() + 10,
            "_automation_assignment": assignment,
            "_automation_config": {"child_max_rounds": 4},
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        with (
            patch("app.agent_runtime.chat_completion", side_effect=always_tool),
            patch(
                "app.agent_runtime._run_handler",
                new=AsyncMock(return_value=('{"items":[{"name":"sample"}]}', "🔎")),
            ),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "执行当前 assignment",
                role="automation_child",
                max_iter=6,
                max_tokens=4096,
                tools_allowlist=["agim_now"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, "graceful_partial")
        self.assertTrue(result.answer)
        payload = json.loads(result.answer)
        self.assertEqual(payload["status"], "partial")
        self.assertGreater(len(payload["facts"]), 0)
        self.assertIn("child_max_rounds=4", payload["errors"][0]["message"])
        self.assertIn("已用 4 轮", payload["errors"][0]["message"])
        self.assertNotIn("未产出合法 result.json", payload["errors"][0]["message"])
        self.assertTrue(payload["gaps"][0]["retryable"])
        self.assertIn("已保留现有工具材料", payload["summary"])
        checkpoint = json.loads(
            (self.child / "derived" / "checkpoint.json").read_text(encoding="utf-8")
        )
        self.assertEqual(checkpoint["tool_round"], 3)
        self.assertEqual(len(checkpoint["evidence"]), 3)
        final_instruction = captured_messages[-1][-1]["content"]
        self.assertIn("result.json", final_instruction)
        self.assertIn("第一个字符必须是 {", final_instruction)
        self.assertIn("schema_version、status、coverage", final_instruction)
        self.assertIn("derived/tool_outputs/", final_instruction)

    async def test_max_iter_persists_material_facts_and_all_required_gaps(self):
        calls = {"value": 0}
        captured: list[dict] = []
        raw_tail_marker = "RAW-EVIDENCE-TAIL-MUST-STAY-ON-DISK"
        large_tool_result = json.dumps(
            {
                "source": "/api/v1/test/kline",
                "dimension": "price",
                "symbol": "300308",
                "count": 180,
                "items": [
                    {
                        "trade_date": f"2026{i // 28 + 1:02d}{i % 28 + 1:02d}",
                        "close": 100 + i,
                        "pct_chg": round(i / 100, 2),
                        "raw_blob": raw_tail_marker if i == 179 else "X" * 200,
                    }
                    for i in range(180)
                ],
            },
            ensure_ascii=False,
        )

        async def tool_then_truncated(_backend, _messages, **kwargs):
            calls["value"] += 1
            captured.append(kwargs)
            if calls["value"] == 1:
                return _tool_response()
            if calls["value"] <= 4:
                return {
                    "content": "继续整理已取得的证据",
                    "usage": {"input_tokens": 3, "output_tokens": 2},
                    "finish_reason": "length",
                    "tool_calls": None,
                }
            # 最终化轮仍请求工具属于无效收尾；runtime 必须自行固化材料。
            return _tool_response()

        assignment = {
            **_assignment(),
            "required_dimensions": ["price", "news"],
            "target_gap_ids": ["initial:price", "initial:news"],
        }
        context = {
            "_run_workspace": str(self.child),
            "_soft_deadline_monotonic": time.monotonic() + 5,
            "_hard_deadline_monotonic": time.monotonic() + 10,
            "_automation_assignment": assignment,
            "_automation_config": {"child_max_rounds": 4},
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        with (
            patch("app.agent_runtime.chat_completion", side_effect=tool_then_truncated),
            patch(
                "app.agent_runtime._run_handler",
                new=AsyncMock(return_value=(large_tool_result, "🔎")),
            ),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "执行当前 assignment",
                role="automation_child",
                max_iter=4,
                max_tokens=4096,
                tools_allowlist=["agim_now"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(result.finish_reason, "max_iter_partial")
        self.assertEqual(calls["value"], 5)
        self.assertIsNone(captured[-1]["tools"])
        payload = json.loads(result.answer)
        self.assertGreater(len(payload["facts"]), 0)
        self.assertEqual(
            {gap["dimension"] for gap in payload["gaps"]},
            {"price", "news"},
        )
        persisted = json.loads(
            (self.child / "derived" / "result.json").read_text(encoding="utf-8")
        )
        self.assertLess((self.child / "derived" / "result.json").stat().st_size, 8_000)
        self.assertEqual(persisted["status"], "partial")
        self.assertGreater(len(persisted["facts"]), 0)
        checkpoint_fact = persisted["facts"][0]
        evidence_path = str(checkpoint_fact["evidence_path"])
        self.assertTrue(evidence_path)
        self.assertTrue((self.child / evidence_path).is_file())
        self.assertLessEqual(len(str(checkpoint_fact["value"])), 400)
        self.assertIn("items_count", str(checkpoint_fact["value"]))
        self.assertNotIn(raw_tail_marker, str(checkpoint_fact["value"]))
        self.assertNotIn(raw_tail_marker, persisted["summary"])
        self.assertIn(
            raw_tail_marker,
            (self.child / evidence_path).read_text(encoding="utf-8"),
        )
        checkpoint = json.loads(
            (self.child / "derived" / "checkpoint.json").read_text(encoding="utf-8")
        )
        self.assertLessEqual(len(checkpoint["evidence"][0]["preview"]), 400)
        self.assertEqual(
            {gap["dimension"] for gap in persisted["gaps"]},
            {"price", "news"},
        )
        self.assertEqual(persisted["errors"][0]["code"], "MAX_ITER_INCOMPLETE")
        self.assertGreater(persisted["coverage"]["score"], 0)
        self.assertEqual(persisted["coverage"]["covered_dimensions"], ["price"])
        self.assertEqual(persisted["coverage"]["missing_dimensions"], ["news"])
        for gap in persisted["gaps"]:
            self.assertNotIn("未产出合法 result.json", gap["description"])
            self.assertIn("child_max_rounds=4", gap["description"])

    async def test_child_evidence_budget_scales_with_child_max_rounds(self):
        calls = {"value": 0}

        async def tool_then_result(_backend, _messages, **_kwargs):
            calls["value"] += 1
            if calls["value"] <= 9:
                response = _tool_response()
                response["tool_calls"][0]["id"] = f"call_{calls['value']}"
                response["tool_calls"][0]["function"]["arguments"] = json.dumps(
                    {"round": calls["value"]}
                )
                return response
            return _answer_response(_result())

        assignment = _assignment()
        context = {
            "_run_workspace": str(self.child),
            "_soft_deadline_monotonic": time.monotonic() + 20,
            "_hard_deadline_monotonic": time.monotonic() + 30,
            "_automation_assignment": assignment,
            "_automation_config": {"child_max_rounds": 12},
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        handler = AsyncMock(return_value=('{"items":[{"name":"sample"}]}', "🔎"))
        with (
            patch("app.agent_runtime.chat_completion", side_effect=tool_then_result),
            patch("app.agent_runtime._run_handler", new=handler),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "执行当前 assignment",
                role="automation_child",
                max_iter=12,
                max_tokens=4096,
                tools_allowlist=["agim_now"],
                context=context,
            )

        self.assertIsNone(result.error)
        self.assertEqual(calls["value"], 10)
        self.assertEqual(handler.await_count, 9)
        self.assertEqual(result.finish_reason, "stop")
        checkpoint = json.loads(
            (self.child / "derived" / "checkpoint.json").read_text(encoding="utf-8")
        )
        self.assertEqual(checkpoint["tool_round"], 9)
        self.assertEqual(len(checkpoint["evidence"]), 9)

    async def test_tool_markup_in_final_content_uses_checkpoint_partial(self):
        calls = {"value": 0}

        async def tool_then_markup(_backend, _messages, **_kwargs):
            calls["value"] += 1
            if calls["value"] <= 11:
                response = _tool_response()
                response["tool_calls"][0]["id"] = f"call_{calls['value']}"
                response["tool_calls"][0]["function"]["arguments"] = json.dumps(
                    {"round": calls["value"]}
                )
                return response
            return {
                "content": "<tool_calls><invoke name='web_fetch'/></tool_calls>",
                "usage": {"input_tokens": 4, "output_tokens": 3},
                "finish_reason": "stop",
                "tool_calls": None,
            }

        context = {
            "_run_workspace": str(self.child),
            "_soft_deadline_monotonic": time.monotonic() + 20,
            "_hard_deadline_monotonic": time.monotonic() + 30,
            "_automation_assignment": _assignment(),
            "_automation_config": {"child_max_rounds": 12},
            "user_id": 7,
            "task_id": 42,
            "run_id": 99,
        }
        with (
            patch("app.agent_runtime.chat_completion", side_effect=tool_then_markup),
            patch(
                "app.agent_runtime._run_handler",
                new=AsyncMock(return_value=('{"items":[{"name":"sample"}]}', "🔎")),
            ),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                "执行当前 assignment",
                role="automation_child",
                max_iter=12,
                max_tokens=4096,
                tools_allowlist=["agim_now"],
                context=context,
            )

        self.assertIsNone(result.error, result.error)
        self.assertTrue(result.answer, result.finish_reason)
        self.assertTrue(result.answer.startswith("{"), result.answer)
        payload = json.loads(result.answer)
        self.assertEqual(result.finish_reason, "graceful_partial")
        self.assertEqual(payload["status"], "partial")
        self.assertGreater(len(payload["facts"]), 0)
        self.assertNotIn("tool_calls", result.answer)


if __name__ == "__main__":
    unittest.main()
