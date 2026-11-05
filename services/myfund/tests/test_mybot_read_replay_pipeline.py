"""Exercise MyBot read replay through the real runtime and authorized handlers."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from app import agent_runtime, config, run_workspace
from app.agent_runtime_context import estimate_mybot_request_tokens
from app.agent_tools import TOOL_REGISTRY, openai_tools
from app.db import get_conn
from app.mybot_request_context import MybotRequestContext
from app.mybot_run_lifecycle import bind_legacy_execution, reset_legacy_execution
from app.mybot_tool_results import bind_mybot_workspace
from app.research_evidence import record_observation
from test_mybot_context_pipeline import assert_complete_protocol
from test_mybot_runtime_budget import _answer, _context, _runtime


_FIRST = "SYNTHETIC 603233 20.26 2026-10-30"
_NEXT = "SYNTHETIC 601083 13.93 2026-10-31"
_BODY = _FIRST.ljust(1000, "据") + _NEXT.ljust(1000, "据") + "合成资料" * 500
_FINISH = "已核对合成资料的日期和价格。"


def _is_shortcut(text):
    try:
        return json.loads(text).get("code") == "already_read"
    except (AttributeError, ValueError):
        return False


class ReadReplayPipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mybot-read-replay-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(self.root / "test.db"),
            ARTIFACTS_ROOT=self.root / "workspace", MYBOT_CTX_CLEAR=False, MYBOT_CTX_COMPACT=False,
            MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS=2000, MYBOT_TOOL_RESULT_MAX_CHARS=32000)
        settings.start()
        self.addCleanup(settings.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,execution_owner TEXT,execution_lease_until TEXT);
INSERT INTO mybot VALUES(10,1,1),(20,2,1);
INSERT INTO mybot_run VALUES(100,1,10,'running','replay-test','2099-01-01 00:00:00'),
 (200,2,20,'running','replay-test','2099-01-01 00:00:00');
""")
        self.owner = {"user_id": 1, "bot_id": 10, "run_id": 100}
        self.other_owner = {"user_id": 2, "bot_id": 20, "run_id": 200}

    def _context(self, **kwargs):
        return _context(**self.owner, **kwargs)

    def _register_file(self, context):
        lease = bind_legacy_execution(context["run_id"], "replay-test")
        try:
            root = bind_mybot_workspace(context)
            return run_workspace.record_mybot_tool_output(root, **{
                key: context[key] for key in self.owner}, tool_name="synthetic", content=_BODY)["path"]
        finally:
            reset_legacy_execution(lease)

    async def _run(self, context, plans, names, *, baseline=False, deny_after=None, finalize_after=None):
        tools = [row for row in openai_tools() if row.get("function", {}).get("name") in names]
        self.assertEqual({row["function"]["name"] for row in tools}, set(names))
        requests, results = [], {}
        tool_free_requests = []
        guidance_counts = []
        from app.skill_service import authorize_tool
        real_handler = agent_runtime._run_handler

        async def provider(_model, messages, **kwargs):
            self.assertIn("请核对合成资料。", [row.get("content") for row in messages])
            assert_complete_protocol(self, messages)
            step = len(requests)
            requests.append(estimate_mybot_request_tokens(messages, kwargs.get("tools")))
            if kwargs.get("tools") is None:
                tool_free_requests.append(step)
            results.update({row["tool_call_id"]: row["content"] for row in messages if row.get("role") == "tool"})
            if finalize_after is not None:
                guidance_counts.append(sum(row.get("role") == "system" and "回执表示该页已读" in row.get("content", "")
                                           for row in messages))
                if kwargs.get("tools") is None:
                    self.assertEqual(step, finalize_after)
                    return _answer(_FINISH)
            if step == len(plans):
                return _answer(_FINISH)
            name, arguments = plans[step]
            if callable(arguments):
                arguments = arguments(results)
            if arguments.get("recover"):
                schema = next(tool for tool in kwargs["tools"] if tool["function"]["name"] == name)
                self.assertEqual(schema["function"]["parameters"]["properties"]["recover"]["type"], "boolean")
            return {"content": "", "finish_reason": "tool_calls", "usage": {},
                    "reasoning_content": "按原始时点逐项核对合成证据。",
                    "tool_calls": [{"id": f"replay-{step}", "type": "function", "function": {
                        "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}

        def authorize(name, tool_context):
            if deny_after is not None and len(requests) >= deny_after:
                return False
            return authorize_tool(name, tool_context)

        lease = bind_legacy_execution(context["run_id"], "replay-test")
        try:
            with ExitStack() as stack:
                stack.enter_context(_runtime(provider, tools=tools))
                stack.enter_context(patch.object(agent_runtime, "_run_handler", real_handler))
                stack.enter_context(patch("app.points.get_balance", return_value=1_000_000))
                stack.enter_context(patch("app.skill_service.authorize_tool", side_effect=authorize))
                stack.enter_context(patch.object(MybotRequestContext, "evidence_read_shortcut", return_value=None)
                                    if baseline else nullcontext())
                result = await agent_runtime.run_agent("mybot_flash", "请核对合成资料。",
                    context=context, tools_allowlist=names, max_iter=len(plans) + 2)
        finally:
            reset_legacy_execution(lease)
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, _FINISH)
        expected_calls = len(plans) if finalize_after is None else finalize_after
        self.assertEqual(len(requests), expected_calls + 1)
        self.assertEqual(len(results), expected_calls)
        output = {"results": [results[f"replay-{index}"] for index in range(expected_calls)],
                  "tool_free_requests": tool_free_requests,
                  "model_requests": len(requests), "tool_calls": expected_calls,
                  "input_estimate": sum(requests), "peak_input_estimate": max(requests)}
        if finalize_after is not None:
            output["guidance_counts"] = guidance_counts
        return output

    def _report_pair(self, case, old, new, old_reads, new_reads):
        self.assertLess(new["input_estimate"], old["input_estimate"])
        self.assertLess(new_reads, old_reads)
        if os.environ.get("MYBOT_READ_REPLAY_PRINT_BENCHMARK") == "1":
            def metrics(run, reads):
                return {**{key: value for key, value in run.items() if key != "results"}, "physical_reads": reads}
            print(json.dumps({"case": case, "baseline": metrics(old, old_reads),
                              "shortcuts": metrics(new, new_reads)}), file=sys.stderr)

    async def test_file_pages_repeat_but_offsets_and_limits_remain_distinct(self):
        async def sample(baseline):
            context = self._context()
            path = self._register_file(context)
            plans = [("read_run_file", {"path": path, "offset": offset, "max_chars": limit})
                     for offset, limit in [(0, 1000), (0, 1000), (1000, 1000), (1000, 1000), (1000, 512)]]
            with patch.object(run_workspace, "read_mybot_run_file", wraps=run_workspace.read_mybot_run_file) as read:
                data = await self._run(context, plans, ["read_run_file"], baseline=baseline)
            return data, read.call_count

        old, old_reads = await sample(True)
        new, new_reads = await sample(False)
        self.assertEqual((old_reads, new_reads), (5, 3))
        first, repeated, next_page, repeated_next, shorter = new["results"]
        self.assertEqual(json.loads(first)["content"], _BODY[:1000])
        self.assertEqual(json.loads(next_page)["content"], _BODY[1000:2000])
        self.assertEqual(json.loads(shorter)["content"], _BODY[1000:1512])
        for receipt, expected_offset in ((repeated, 0), (repeated_next, 1000)):
            self.assertTrue(_is_shortcut(receipt))
            self.assertEqual(json.loads(receipt)["offset"], expected_offset)
            self.assertNotIn("SYNTHETIC", receipt)
        self._report_pair("file_pages", old, new, old_reads, new_reads)

    async def test_research_evidence_keeps_part_and_page_boundaries(self):
        source = {"api_name": "synthetic", "fixture": "原始参数" * 500}

        async def sample(baseline):
            context = self._context(_mybot_research=True,
                _mybot_research_tools=("fin_data_query", "research_evidence_read"))
            recorded = record_observation(context, "fin_data_query", source, _BODY)
            self.assertTrue(recorded["ok"])
            plans = [("research_evidence_read", {"observation_id": recorded["receipt_id"],
                      "offset": offset, "limit": 1000, "part": part})
                     for part, offset in [("result", 0), ("result", 0), ("arguments", 0), ("arguments", 0), ("result", 1000)]]
            spec = TOOL_REGISTRY["research_evidence_read"]
            with patch.object(spec, "handler", new=AsyncMock(wraps=spec.handler)) as read:
                data = await self._run(context, plans, ["research_evidence_read"], baseline=baseline)
            return data, read.call_count

        old, old_reads = await sample(True)
        new, new_reads = await sample(False)
        self.assertEqual((old_reads, new_reads), (5, 3))
        first, repeated, args, repeated_args, next_page = new["results"]
        self.assertEqual(json.loads(first)["text"], _BODY[:1000])
        self.assertEqual(json.loads(next_page)["text"], _BODY[1000:2000])
        self.assertEqual(json.loads(args)["text"], json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":"))[:1000])
        self.assertTrue(_is_shortcut(repeated))
        self.assertTrue(_is_shortcut(repeated_args))
        self._report_pair("research_evidence", old, new, old_reads, new_reads)

    async def test_spill_pointer_does_not_count_as_the_first_read(self):
        async def synthetic_tool(_args):
            return _BODY

        def page(results, offset=1000):
            path = re.search(r"path=([^\s]+)", results["replay-0"]).group(1)
            return {"path": path, "offset": offset, "max_chars": 1000}

        async def sample(baseline):
            context = self._context()
            plans = [("agim_now", {}), ("read_run_file", page), ("read_run_file", page),
                     ("read_run_file", lambda rows: page(rows, 2000))]
            with patch.object(TOOL_REGISTRY["agim_now"], "handler", new=synthetic_tool), \
                 patch.object(run_workspace, "read_mybot_run_file", wraps=run_workspace.read_mybot_run_file) as read:
                data = await self._run(context, plans, ["agim_now", "read_run_file"], baseline=baseline)
            return data, read.call_count

        old, old_reads = await sample(True)
        new, new_reads = await sample(False)
        self.assertEqual((old_reads, new_reads), (3, 2))
        spill, first, repeated, next_page = new["results"]
        self.assertNotIn(_NEXT, spill)
        self.assertEqual(json.loads(first)["content"], _BODY[1000:2000])
        self.assertTrue(_is_shortcut(repeated))
        self.assertEqual(json.loads(next_page)["content"], _BODY[2000:3000])
        self._report_pair("unread_spill", old, new, old_reads, new_reads)

    async def test_denied_or_foreign_owner_request_does_not_reuse_a_read(self):
        context = self._context()
        path = self._register_file(context)
        plan = ("read_run_file", {"path": path, "offset": 0, "max_chars": 1000})
        with patch.object(run_workspace, "read_mybot_run_file", wraps=run_workspace.read_mybot_run_file) as read:
            data = await self._run(context, [plan, plan], ["read_run_file"], deny_after=2)
        self.assertEqual(read.call_count, 1)
        self.assertIn(_FIRST, data["results"][0])
        self.assertEqual(json.loads(data["results"][1])["code"], "context_denied")
        foreign = {**context, **self.other_owner}
        foreign.pop("_run_workspace", None)
        self._register_file(foreign)
        data = await self._run(foreign, [plan], ["read_run_file"])
        self.assertFalse(_is_shortcut(data["results"][0]))
        self.assertNotIn(_FIRST, data["results"][0])

    async def test_repeat_streak_can_recover_once_and_then_continue_to_new_page(self):
        context = self._context()
        path = self._register_file(context)
        normal = {"path": path, "offset": 0, "max_chars": 1000}
        retry = {**normal, "recover": True}
        next_page = {**normal, "offset": 1000}
        plans = [("read_run_file", args) for args in [normal] * 3 + [retry, retry, next_page]]
        with patch.object(run_workspace, "read_mybot_run_file", wraps=run_workspace.read_mybot_run_file) as read:
            data = await self._run(context, plans, ["read_run_file"])
        self.assertEqual(read.call_count, 3)
        self.assertTrue(all(_is_shortcut(item) for item in data["results"][1:3]))
        self.assertIn(_FIRST, data["results"][3])
        self.assertEqual(json.loads(data["results"][4])["code"], "recovery_limit")
        self.assertIn(_NEXT, data["results"][5])

    async def test_persistent_repeat_gets_one_guidance_then_one_tool_free_finalization(self):
        context = self._context()
        path = self._register_file(context)
        plan = ("read_run_file", {"path": path, "offset": 0, "max_chars": 1000})
        with patch.object(run_workspace, "read_mybot_run_file", wraps=run_workspace.read_mybot_run_file) as read:
            data = await self._run(context, [plan] * 20, ["read_run_file"], finalize_after=4)
        self.assertEqual(read.call_count, 1)
        self.assertIn(_FIRST, data["results"][0])
        self.assertTrue(all(_is_shortcut(item) for item in data["results"][1:]))
        self.assertEqual(data["guidance_counts"], [0, 0, 0, 1, 1])

    async def test_research_rechecking_distinct_read_pages_does_not_force_finalization(self):
        context = self._context(_mybot_research=True,
            _mybot_research_tools=("fin_data_query", "research_evidence_read"))
        recorded = record_observation(context, "fin_data_query", {"api_name": "synthetic"}, _BODY)
        self.assertTrue(recorded["ok"])
        pages = [{"observation_id": recorded["receipt_id"], "offset": offset,
                  "limit": 1000, "part": "result"} for offset in (0, 1000, 2000)]
        plans = [("research_evidence_read", page) for page in [*pages, *pages]]
        spec = TOOL_REGISTRY["research_evidence_read"]
        with patch.object(spec, "handler", new=AsyncMock(wraps=spec.handler)) as read:
            data = await self._run(context, plans, ["research_evidence_read"])
        self.assertEqual(read.call_count, 3)
        self.assertTrue(all(_is_shortcut(item) for item in data["results"][3:]))
        self.assertEqual(data["tool_free_requests"], [])
