"""Actual parent report input uses recoverable child previews, not raw 30k repeats."""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app import agent_orchestrator as orchestrator, config
from app.agent_types import AgentResult
from app.db import get_conn
from app.orchestration_core import TokenBudget, UsageAccumulator
from app.run_workspace import read_mybot_run_file


class MyBotChildResultBypassTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mybot-parent-materials.")
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        settings = patch.multiple(config, DB_ENGINE="sqlite",
                                  DB_PATH=str(self.directory / "test.db"),
                                  ARTIFACTS_ROOT=self.directory / "artifacts")
        settings.start(); self.addCleanup(settings.stop)
        cap = patch.object(config, "MYBOT_CHILD_RESULT_MAX_CHARS", 8000, create=True)
        cap.start(); self.addCleanup(cap.stop)
        self.auth = patch("app.skill_service.authorize_tool", return_value=True).start()
        self.addCleanup(patch.stopall)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,execution_owner TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1);
INSERT INTO mybot_run(id,user_id,bot_id,status) VALUES(100,1,10,'running');
""")
        self.context = {"surface": "mybot_local", "user_id": 1, "bot_id": 10, "run_id": 100}
        self.gate = {"usable": True, "coverage": {"required_dimensions": []},
                     "unresolved_gaps": [], "usable_results": [
                         {"public_label": "财务研究", "objective": "验证利润驱动", "coverage": {},
                          "facts": [{"kind": "inference", "statement": "利润率提高支持盈利增长",
                                     "reasoning_chain": ["营业利润已核对"], "confidence": "medium"}],
                          "material": '财务研究数据："收益"\n' * 3000}]}

    async def projected(self, tools=("read_run_file",)):
        return await orchestrator._parent_report_materials(self.gate, context=self.context, tools=tools)

    def read(self, entry):
        return read_mybot_run_file(self.context["_run_workspace"], entry["path"],
                                   user_id=1, bot_id=10, run_id=100, max_chars=200000)

    async def test_full_child_json_recoverable_and_serialized_parent_chunk_at_most_8k(self):
        before = copy.deepcopy(self.gate)
        projected = await self.projected()
        self.assertEqual(self.gate, before)
        self.assertLessEqual(len(json.dumps(projected[0], ensure_ascii=False)), 8000)
        self.assertIn("read_run_file", projected[0]["archived_material"])
        raw = json.loads(self.read(self.context["_mybot_tool_result_files"][0]))
        self.assertEqual(raw, orchestrator._report_materials(self.gate)[0])
        self.assertEqual(raw["facts"], self.gate["usable_results"][0]["facts"])

    async def test_toolless_or_missing_reader_keeps_full_material_without_io(self):
        for tools in (None, [], ["web_search"]):
            with self.subTest(tools=tools):
                self.assertEqual(await self.projected(tools), orchestrator._report_materials(self.gate))
        self.auth.assert_not_called()
        self.assertFalse((self.directory / "artifacts").exists())

    async def test_reader_denied_never_expands_capability_or_hides_evidence(self):
        self.auth.return_value = False
        self.assertEqual(await self.projected(), orchestrator._report_materials(self.gate))
        self.assertFalse((self.directory / "artifacts").exists())

    async def test_non_mybot_surface_never_changes_automation_or_web_chat(self):
        for surface in ("chat", "automation", None):
            self.context["surface"] = surface
            self.assertEqual(await self.projected(), orchestrator._report_materials(self.gate))
        self.auth.assert_not_called()
        self.assertFalse((self.directory / "artifacts").exists())

    async def test_archive_failure_or_disabled_child_flag_retains_complete_material(self):
        with patch("app.mybot_tool_results.record_mybot_tool_output", side_effect=OSError("disk full")):
            self.assertEqual(await self.projected(), orchestrator._report_materials(self.gate))
        with patch.object(config, "MYBOT_CHILD_RESULT_MAX_CHARS", 0):
            self.auth.reset_mock()
            self.assertEqual(await self.projected(), orchestrator._report_materials(self.gate))
            self.auth.assert_not_called()
        self.assertEqual(list((self.directory / "artifacts").rglob("*.txt")), [])

    async def test_small_child_material_adds_no_auth_or_workspace_hot_path(self):
        self.gate["usable_results"][0]["material"] = "完整短材料"
        self.assertEqual(await self.projected(), orchestrator._report_materials(self.gate))
        self.auth.assert_not_called()
        self.assertFalse((self.directory / "artifacts").exists())

    async def test_repair_reuses_one_projection_and_original_claims(self):
        projected = await self.projected()
        initial = orchestrator._report_harness_prompt("分析盈利", self.gate, research_materials=projected)
        repair = orchestrator._report_repair_prompt("分析盈利", self.gate, "原草稿", missing_dimensions=[],
                                                    research_materials=projected)
        entry = self.context["_mybot_tool_result_files"][0]
        for prompt in (initial, repair):
            self.assertIn(entry["path"], prompt)
            self.assertIn("利润率提高支持盈利增长", prompt)
            self.assertNotIn(self.gate["usable_results"][0]["material"], prompt)
        self.assertEqual(len(self.context["_mybot_tool_result_files"]), 1)

    async def test_archived_inference_chain_is_not_copied_around_child_cap(self):
        sentinel = "LONG_CHILD_INFERENCE_RECOVERY_SENTINEL"
        chain = "完整原始推理" * 3000 + sentinel
        self.gate["usable_results"][0]["facts"][0]["reasoning_chain"] = [chain]
        before = copy.deepcopy(self.gate)
        projected = await self.projected()
        prompt = orchestrator._report_harness_prompt("分析盈利", self.gate,
                                                     research_materials=projected)
        self.assertNotIn(sentinel, prompt)
        self.assertIn("先用 read_run_file", prompt)
        raw = json.loads(self.read(self.context["_mybot_tool_result_files"][0]))
        self.assertEqual(raw["facts"][0]["reasoning_chain"], [chain])
        self.assertEqual(self.gate, before)
        # A short, unarchived sibling still contributes its answer-first claim.
        sibling = {"label": "短研究", "facts": [{"kind": "inference",
                    "statement": "未归档的有效结论", "reasoning_chain": ["已核对"]}]}
        mixed = orchestrator._report_harness_prompt("分析盈利", self.gate,
                                                     research_materials=[*projected, sibling])
        self.assertIn("未归档的有效结论", mixed)
        self.assertNotIn(sentinel, mixed)

    async def test_real_harness_run_agent_receives_projected_material_and_raw_gate_validates(self):
        before = copy.deepcopy(self.gate)
        runtime = AsyncMock(return_value=AgentResult(answer="结论：利润率提高支持盈利增长。", finish_reason="stop"))
        with patch.object(orchestrator, "_chat_main_tools", return_value=["read_run_file"]), \
             patch.object(orchestrator, "run_agent", runtime), \
             patch.object(orchestrator, "_validate_harness_report", return_value=None) as validate:
            answer, method, _, error = await orchestrator._run_report_harness(
                "deepseek-flash", "分析盈利", self.gate, history=None, context=self.context,
                role="invest", persona=None, symbols=None, max_iter=2,
                budget=TokenBudget(1_000_000, 100_000), usage=orchestrator._empty_usage(), usage_ledger=UsageAccumulator(),
                events=[], on_event=None)
        self.assertEqual(method, "harness", error or self.context.get("_report_harness_audit"))
        self.assertIsNone(error)
        self.assertIn("利润率", answer)
        self.assertIs(validate.call_args.args[1], self.gate)
        self.assertEqual(self.gate, before)
        prompt = runtime.call_args.kwargs["system_extra"]
        self.assertIn(self.context["_mybot_tool_result_files"][0]["path"], prompt)
        self.assertNotIn(self.gate["usable_results"][0]["material"], prompt)
        self.assertEqual(runtime.call_args.kwargs["tools_allowlist"], ["read_run_file"])

    async def test_cancelled_parent_cannot_publish_child_archive(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='cancelled' WHERE id=100")
        with self.assertRaises(asyncio.CancelledError):
            await self.projected()
        self.assertFalse((self.directory / "artifacts").exists())


if __name__ == "__main__":
    unittest.main()
