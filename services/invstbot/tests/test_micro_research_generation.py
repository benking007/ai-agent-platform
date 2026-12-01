"""End-to-end generation contracts with a scripted model and isolated SQLite.

Browser execution is covered by the separate Chromium tests. These checks
exercise real workspaces, persisted self-test gates, versions and point ledger.
"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import config, micro_research_generation as generation
from app import micro_research_store as store
from app.db import get_conn
from app.llm import LLMError
from app.micro_research_billing import (
    generation_billing, refund_generation, settle_generation,
)
from app.micro_research_config import MicroResearchLimits
from app.points import consume_points, reset_reserved_column_cache
from micro_p1_fixtures import browser_check, green_report, plan_call, requirements_plan

MANIFEST = {"schema_version": 1, "title": "公开行情", "summary": "行情观察",
            "entry": "index.html", "layout": "adaptive", "permissions": ["quote"]}
HTML = '''<!doctype html><html lang="zh"><head><title>公开行情</title><style>
body{font:16px Georgia,serif;background:white}button{background:#F31549;color:white;min-height:40px}
</style></head><body><main><h1>公开行情</h1><p id="price">加载中</p><button id="refresh" data-primary>刷新</button></main>
<script>async function refresh(){try{const data=await invstbotMicro.quote({symbol:'600570',market:'CN'});document.querySelector('#price').textContent=Number(data.quote.price).toFixed(2)}catch(e){document.querySelector('#price').textContent='暂不可用'}}document.querySelector('#refresh').addEventListener('click',refresh);refresh()</script></body></html>'''
USAGE = {"input_tokens": 2000, "output_tokens": 2000, "cached_input_tokens": 500}
BRIEF = "观察 600570 的最新价格和更新时间，提供手动刷新。"
BRIEF_USAGE = {"input_tokens": 300, "output_tokens": 100, "cached_input_tokens": 25}


def brief_response(**overrides):
    return {"content": BRIEF, "usage": BRIEF_USAGE, "finish_reason": "stop", **overrides}


def seal_turn(content="已完成。"):
    names = ("invstbot_test", "invstbot_visual_qa", "invstbot_business_acceptance", "invstbot_micro_candidate")
    return {"content": content, "usage": USAGE, "tool_calls": [
        {"id": f"seal-{index}", "type": "function", "function": {"name": name, "arguments": "{}"}}
        for index, name in enumerate(names)]}


def model_responses():
    return [{"content": "", "usage": USAGE, "reasoning_content": "preserved protocol",
             "tool_calls": [plan_call(), *[{"id": str(i), "type": "function", "function": {
                 "name": "invstbot_write_file", "arguments": json.dumps({"path": name, "content": value})}}
                 for i, (name, value) in enumerate((('manifest.json', json.dumps(MANIFEST)), ('index.html', HTML)))]]},
            seal_turn()]


class GenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True),
                        patch("app.micro_research_tools.run_business_acceptance", new=AsyncMock(side_effect=browser_check)),
                        patch("app.micro_research_quality_config.get_micro_research_quality", return_value={"vision_mode": "off"})]
        for item in self.patches:
            item.start()
        reset_reserved_column_cache()
        with get_conn() as conn:
            conn.executescript('''CREATE TABLE user(id INTEGER PRIMARY KEY,enabled INTEGER NOT NULL DEFAULT 1);
              INSERT INTO user(id) VALUES(1); INSERT INTO user(id) VALUES(2);
              CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER); INSERT INTO mybot VALUES(1,1);
              CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER NOT NULL,total_granted INTEGER NOT NULL,reserved INTEGER NOT NULL,updated_at TEXT);
              INSERT INTO user_point_account VALUES(1,10000,10000,0,'');
              CREATE TABLE user_point_transaction(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,delta INTEGER,type TEXT,model_key TEXT,tokens_input INTEGER,tokens_output INTEGER,points INTEGER,ref_id TEXT,note TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(user_id,type,ref_id));
              CREATE TABLE model(key TEXT PRIMARY KEY,price_per_1k_input REAL,price_per_1k_output REAL);
              INSERT INTO model VALUES('mybot_flash',0.57,2.30);
            ''')
        self.app = store.create_app(1, "行情", "查看600570价格", 1)
        self.run = store.create_run(1, self.app["id"])
        self.model = patch.object(generation, "resolve_mybot_model", return_value=SimpleNamespace(key="mybot_flash"))
        self.model.start()
        self.preflight = patch("app.micro_research_validation.browser_preflight", return_value={"ok": True})
        self.preflight.start()
        self.gate = patch.object(generation, "gate_generation")
        self.gate.start()

    def tearDown(self):
        self.gate.stop()
        self.preflight.stop()
        self.model.stop()
        reset_reserved_column_cache()
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def balance(self):
        with get_conn() as conn:
            return conn.execute("SELECT balance FROM user_point_account WHERE user_id=1").fetchone()[0]

    def active_workspace(self, rid):
        with get_conn() as conn:
            row = conn.execute("SELECT workspace FROM micro_research_session WHERE run_id=?", (rid,)).fetchone()
        return Path(row["workspace"]) if row else Path(self.run["workspace"])

    async def generate(self):
        await generation.generate_app(1, self.app["id"], self.run["id"])
        return store.get_run(1, self.app["id"], self.run["id"])

    def set_limits(self, **changes):
        limits = MicroResearchLimits.from_dict(changes)
        store.update_run(1, self.app["id"], self.run["id"], progress=[
            {"stage": "prepare", "message": "准备生成", "limits": limits.to_dict()}])
        return limits

    async def test_complete_generation_aggregate_charge_save_and_share(self):
        self.set_limits(max_calls=3)
        calls = []
        responses = [brief_response(reasoning_content="private planner trace"), *model_responses()]

        async def llm(model, messages, **kwargs):
            calls.append((json.loads(json.dumps(messages)), kwargs))
            return responses.pop(0)

        with patch.object(generation, "chat_completion", side_effect=llm), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["usage"], {"input_tokens": 4300, "output_tokens": 4100, "cached_input_tokens": 1025})
        self.assertTrue(result["self_test"]["test"]["ok"])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][1]["role"], "summarize")
        self.assertFalse(calls[0][1].get("tools"))
        self.assertLessEqual(calls[0][1]["max_tokens"], 1024)
        self.assertIn(self.app["prompt"], calls[0][0][1]["content"])
        self.assertEqual(json.loads(calls[1][0][1]["content"]),
                         {"original_request": self.app["prompt"], "supplemental_brief": BRIEF})
        self.assertNotIn("private planner trace", json.dumps(calls[1][0]))
        self.assertIn("reasoning_content", calls[2][0][2])
        self.assertEqual([m["role"] for m in calls[2][0][-4:]], ["assistant", "tool", "tool", "tool"])
        self.assertEqual([event["stage"] for event in result["progress"]][:3], ["prepare", "refining", "generating"])
        self.assertNotIn(BRIEF, json.dumps(result["progress"], ensure_ascii=False))
        before_save = self.balance()
        saved = store.save_run(1, self.app["id"], self.run["id"])
        self.assertEqual(saved["latest_version"], 1)
        self.assertEqual(saved["prompt"], self.app["prompt"])
        history = store.list_version_history(1, self.app["id"])
        self.assertEqual(history["items"][0]["instruction"], self.app["prompt"])
        self.assertEqual(self.balance(), before_save)
        store.publish_version(1, self.app["id"], saved["latest_version"])
        share = store.create_share(1, self.app["id"])
        public = store.public_runtime(share["token"])
        self.assertEqual(public["version"], 1)
        self.assertNotIn("prompt", public)
        self.assertNotIn("owner_user_id", public["manifest"])
        with get_conn() as conn:
            audits = conn.execute("SELECT event FROM micro_research_audit WHERE run_id=?", (self.run["id"],)).fetchall()
            charges = conn.execute("SELECT tokens_input, tokens_output FROM user_point_transaction WHERE ref_id=?",
                                   (f"micro-run:{self.run['id']}",)).fetchall()
        self.assertIn("invstbot_write_file", [r[0] for r in audits])
        self.assertEqual([tuple(row) for row in charges], [(4300, 4100)])

    async def test_unavailable_or_invalid_brief_uses_the_original_request(self):
        invalid_responses = {
            "provider failure": (LLMError("private upstream URL"), 4000, 4000),
            "timeout": (TimeoutError(), 4000, 4000),
            "truncated brief": (brief_response(finish_reason="length"), 4300, 4100),
            "tool response": (brief_response(tool_calls=model_responses()[0]["tool_calls"]), 4300, 4100),
            "empty brief": (brief_response(content="", usage={"input_tokens": 300, "output_tokens": 0}), 4300, 4000),
            "missing usage": (brief_response(usage=None), 4000, 4000),
        }
        for reason, (response, inputs, outputs) in invalid_responses.items():
            with self.subTest(reason=reason):
                self.app = store.create_app(1, "行情", "查看600570价格", 1)
                self.run = store.create_run(1, self.app["id"])
                llm = AsyncMock(side_effect=[response, *model_responses()])
                with patch.object(generation, "chat_completion", llm), patch(
                    "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check),
                ):
                    result = await self.generate()
                self.assertEqual(result["status"], "passed", result.get("error"))
                self.assertEqual(llm.await_count, 3)
                self.assertEqual(llm.await_args_list[1].args[1][1]["content"], self.app["prompt"])
                self.assertEqual(result["usage"]["input_tokens"], inputs)
                self.assertEqual(result["usage"]["output_tokens"], outputs)

    async def test_model_failure_free_private_draft(self):
        responses = model_responses()
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[
            brief_response(), responses[0], RuntimeError("secret upstream url/token"),
        ])):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "generation_failed")
        self.assertEqual(result["usage"]["input_tokens"], 2300)
        self.assertEqual(self.balance(), 10000)
        self.assertEqual(result["billing"]["status"], "refunded")
        with self.assertRaises(Exception):
            store.save_run(1, self.app["id"], self.run["id"])

    async def test_red_tests_no_publish_and_bounded_repairs(self):
        replies = model_responses()
        limits = self.set_limits(max_repairs=1)
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=[brief_response(), replies[0]] + [replies[1]] * (limits.max_repairs + 1))) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": False, "errors": ["console_error"]})):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "self_test_failed")
        self.assertEqual(llm.await_count, 4)
        self.assertEqual(self.balance(), 10000)

    async def test_browser_pool_rejection_fails_retryably_without_repair_rounds(self):
        replies = model_responses()
        self.set_limits(max_repairs=3)
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=[brief_response(), *replies, replies[1], replies[1]])) as llm, patch(
            "app.micro_research_tools.run_browser_check",
            new=AsyncMock(return_value={"ok": False, "errors": ["browser_pool_exhausted"]})):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "browser_pool_exhausted")
        self.assertEqual(result["lifecycle"]["phase"], "failed_retryable")
        self.assertEqual(result["lifecycle"]["action"], "retry")
        self.assertEqual(llm.await_count, 3)
        self.assertEqual(self.balance(), 10000)

    async def test_byok_model_follows_bot_and_user_choice_and_charges_nothing(self):
        self.model.stop()
        byok = SimpleNamespace(key="byok:1:7:sig")
        with patch.object(generation, "resolve_mybot_model", return_value=byok) as resolve, patch.object(
                generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *model_responses()])) as llm, patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.model.start()
        resolve.assert_called_once_with(None, user_id=1, bot_id=1)
        self.assertEqual({call.args[0] for call in llm.await_args_list}, {"byok:1:7:sig"})
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["billing"]["points"], 0)
        self.assertEqual(self.balance(), 10000)

    async def test_new_budget_can_finish_beyond_old_token_limits(self):
        replies = model_responses()
        for response in replies:
            response["usage"] = {"input_tokens": 100000, "output_tokens": 30000}
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *replies])), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["usage"]["input_tokens"], 200300)
        self.assertEqual(result["usage"]["output_tokens"], 60100)
        self.assertEqual(result["progress"][0]["limits"], result["limits"])

    async def test_output_request_respects_model_and_remaining_run_budget(self):
        self.set_limits(max_total_tokens=10000, max_output_tokens=2048, max_reply_tokens=2048)
        replies = model_responses()
        replies[0]["usage"] = {"input_tokens": 200, "output_tokens": 1500}
        replies[1]["usage"] = {"input_tokens": 200, "output_tokens": 500}
        with patch("app.agent_runtime._resolve_max_tokens", return_value=1800), patch.object(
            generation, "chat_completion", new=AsyncMock(side_effect=replies)) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        # The second allowance is what remains after the system prompt, tool
        # schema and the first reply. A longer harness instruction lowers it.
        self.assertEqual([call.kwargs["max_tokens"] for call in llm.await_args_list], [1800, 27])

    async def test_next_request_reserves_prompt_and_schema_before_sending(self):
        self.set_limits(max_calls=2, max_total_tokens=10000, max_output_tokens=4096, max_reply_tokens=4096)
        first = model_responses()[0]
        first["usage"] = {"input_tokens": 9899, "output_tokens": 100}
        with patch.object(generation, "chat_completion", new=AsyncMock(return_value=first)) as llm:
            result = await self.generate()
        self.assertEqual(llm.await_count, 1)
        self.assertEqual(result["error"], "token_budget_exceeded")
        self.assertEqual(result["usage"]["input_tokens"], 9899)
        self.assertEqual(self.balance(), 10000)

    async def test_missing_second_reply_usage_never_marks_the_run_paid(self):
        replies = model_responses()
        replies[1]["usage"] = {"input_tokens": 1000}
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *replies])):
            result = await self.generate()
        self.assertEqual(result["error"], "model_usage_unavailable")
        self.assertEqual(result["usage"]["input_tokens"], 3300)
        self.assertEqual(self.balance(), 10000)

    async def test_paid_candidate_can_be_saved_or_used_as_incremental_base(self):
        self._publish_current()
        self.run = store.create_run(1, self.app["id"], "补充一个筛选条件")
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=model_responses())) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(llm.await_count, 2)
        self.assertNotIn("refining", [event["stage"] for event in result["progress"]])
        self.assertGreater(result["billing"]["net_points"], 0)
        saved = store.save_run(1, self.app["id"], self.run["id"])
        self.assertEqual(saved["latest_version"], 2)
        self.assertEqual(saved["published_version"], 1)
        self.assertEqual(store.create_run(1, self.app["id"])["status"], "queued")

    async def test_release_storage_is_checked_before_debit(self):
        self._publish_current()
        with get_conn() as conn:
            used = store._release_bytes_used(conn, self.app["id"])
        with patch.object(store, "MAX_APP_RELEASE_BYTES", used + 1):
            self.run = store.create_run(1, self.app["id"])
            with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=model_responses())), patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
                result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "release_storage_full")
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(self.balance(), 10000)
        self.assertEqual(store.get_runtime(1, self.app["id"])["version"], 1)

    async def test_configured_model_call_limit_stops_unfinished_work(self):
        self.set_limits(max_calls=2)
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=[model_responses()[0], model_responses()[0]])) as llm:
            result = await self.generate()
        self.assertEqual(llm.await_count, 2)
        self.assertEqual(result["error"], "generation_budget_exceeded")
        self.assertEqual(result["limits"]["max_calls"], 2)
        self.assertEqual(result["progress"][0]["limits"], result["limits"])
        self.assertEqual(self.balance(), 10000)

    async def test_configured_tool_batch_limit_is_enforced(self):
        self.set_limits(max_tool_calls=1)
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), model_responses()[0]])):
            result = await self.generate()
        self.assertEqual(result["error"], "tool_budget_exceeded")
        self.assertEqual(self.balance(), 10000)

    async def test_missing_browser_before_model_is_free(self):
        with patch("app.micro_research_validation.browser_preflight", return_value={"ok": False}), patch.object(
            generation, "chat_completion", new=AsyncMock()) as llm:
            result = await self.generate()
        llm.assert_not_awaited()
        self.assertEqual(result["error"], "browser_unavailable")

    async def test_transient_model_failure_retries_within_the_same_call_budget(self):
        self.set_limits(max_calls=4)
        replies = [brief_response(), LLMError("private provider endpoint", status_code=502), *model_responses()]
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(llm.await_count, 4)
        self.assertEqual(result["usage"]["input_tokens"], 4300)
        self.assertEqual([event["attempt"] for event in result["progress"] if event["stage"] == "retrying"], [1])
        self.assertNotIn("private provider", json.dumps(result))

    async def test_transient_retries_cannot_escape_the_model_call_limit(self):
        self.set_limits(max_calls=2)
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=LLMError("private", status_code=503))) as llm:
            result = await self.generate()
        self.assertEqual(llm.await_count, 2)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["billing"]["net_points"], 0)

    async def test_authentication_failure_is_not_retried(self):
        self.set_limits(max_calls=2)
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=LLMError("private", status_code=401))) as llm:
            result = await self.generate()
        self.assertEqual(llm.await_count, 1)
        self.assertEqual(result["status"], "failed")

    async def test_stop_interrupts_pending_model_and_preserves_the_stop_fence(self):
        self.set_limits(max_calls=2)
        entered, closed = asyncio.Event(), asyncio.Event()

        async def pending(*args, **kwargs):
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                closed.set()

        with patch.object(generation, "chat_completion", side_effect=pending):
            task = asyncio.create_task(self.generate())
            await asyncio.wait_for(entered.wait(), 3)
            stopped = await asyncio.to_thread(store.stop_run, 1, self.app["id"], self.run["id"],
                                             lambda: refund_generation(1, self.run["id"]))
            result = await asyncio.wait_for(task, 3)
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(result["status"], "stopped")
        self.assertTrue(closed.is_set())
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(self.balance(), 10000)

    async def test_missing_requirement_plan_cannot_write_or_pass(self):
        self.set_limits(max_calls=2, max_repairs=0)
        replies = model_responses()
        replies[0]["tool_calls"] = replies[0]["tool_calls"][1:]
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(list(self.active_workspace(self.run["id"]).iterdir()), [])

    async def test_unsupported_requirement_is_exposed_instead_of_passed(self):
        self.set_limits(max_calls=2, max_repairs=0)
        replies = model_responses()
        args = json.loads(replies[0]["tool_calls"][0]["function"]["arguments"])
        args["data_needs"].append({"id": "nav", "kind": "fund", "description": "基金净值"})
        replies[0]["tool_calls"][0]["function"]["arguments"] = json.dumps(args)
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        business = result["self_test"]["business_acceptance"]
        self.assertFalse(business["ok"])
        self.assertEqual(business["status"], "unverified")
        self.assertTrue(any(row["id"] == "nav" for row in business["unverified"]))
        self.assertEqual(result["billing"]["net_points"], 0)

    async def test_large_failure_evidence_does_not_prevent_refund(self):
        self.set_limits(max_calls=2, max_repairs=0)
        charged = settle_generation(1, "mybot_flash", self.run["id"], USAGE, success=True)
        self.assertGreater(charged["points"], 0)
        large = {"ok": False, "status": "failed", "errors": ["x" * 150_000], "unverified": []}
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=model_responses())), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_tools.MicroWorkspace.run_business_acceptance", new=AsyncMock(return_value=large)):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["self_test"]["evidence_truncated"])
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(self.balance(), 10000)

    async def test_turn_without_a_tool_call_does_not_run_acceptance_or_count_a_repair(self):
        self.set_limits(max_calls=4, max_repairs=0)
        replies = [brief_response(), model_responses()[0], {"content": "写好了。", "usage": USAGE}, seal_turn()]
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)) as llm, patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)) as browser:
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(llm.await_count, 4)
        self.assertEqual(browser.await_count, 2)
        self.assertIn("invstbot_business_acceptance", generation.SYSTEM_PROMPT)
        self.assertIn("invstbot_revise_acceptance", generation.SYSTEM_PROMPT)
        self.assertIn("没有调用工具的说明不会触发验收", generation.SYSTEM_PROMPT)

    async def test_plan_gate_refusals_do_not_stop_before_a_page_exists(self):
        refused = {"content": "", "usage": USAGE, "tool_calls": [
            {"id": "html", "type": "function", "function": {"name": "invstbot_write_file",
             "arguments": json.dumps({"path": "index.html", "content": HTML})}},
            {"id": "manifest", "type": "function", "function": {"name": "invstbot_write_file",
             "arguments": json.dumps({"path": "manifest.json", "content": json.dumps(MANIFEST)})}},
        ]}
        replies = [brief_response(), *[refused for _ in range(4)], *model_responses()]
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)), patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))

    async def test_repeating_an_ineffective_tool_call_is_stopped(self):
        self.set_limits(max_calls=10)
        invalid = {"content": "", "usage": USAGE, "tool_calls": [{"id": "bad", "type": "function", "function": {
            "name": "invstbot_unknown_tool", "arguments": "{}"}}]}
        replies = [brief_response(), *[invalid for _ in range(6)]]
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)) as llm:
            result = await self.generate()
        self.assertEqual(result["error"], "generation_no_progress")
        self.assertEqual(llm.await_count, 6)
        self.assertEqual(result["billing"]["net_points"], 0)

    async def test_same_unverified_gaps_stop_after_one_repair_despite_a_new_fingerprint(self):
        plan = requirements_plan()
        for case in plan["acceptance"]:
            if case["scenario"] == "slow":
                case["checks"] = [check for check in case["checks"] if check.get("phase") != "initial"]
        plan_tool = {"id": "requirements-plan", "type": "function", "function": {
            "name": "invstbot_plan_requirements", "arguments": json.dumps(plan, ensure_ascii=False)}}
        writes = [{"id": str(index), "type": "function", "function": {
            "name": "invstbot_write_file", "arguments": json.dumps({"path": name, "content": value})}}
            for index, (name, value) in enumerate((("manifest.json", json.dumps(MANIFEST)), ("index.html", HTML)))]
        edit = {"content": "", "usage": USAGE, "tool_calls": [{"id": "style-only", "type": "function", "function": {
            "name": "invstbot_edit_file", "arguments": json.dumps({
                "path": "index.html", "old_text": "<h1>公开行情</h1>", "new_text": "<h1>公开行情。</h1>"})}}]}
        done = seal_turn()
        replies = [brief_response(),
                   {"content": "", "usage": USAGE, "tool_calls": [plan_tool, *writes]},
                   done, edit, done, done]
        seen = []

        async def llm(model, messages, **kwargs):
            seen.append(json.loads(json.dumps(messages, ensure_ascii=False)))
            if len(seen) == 4:
                with get_conn() as conn:
                    state = json.loads(conn.execute(
                        "SELECT state FROM micro_research_session WHERE run_id=?", (self.run["id"],)).fetchone()[0])
                self.assertEqual(state["repairs"], 1)
                self.assertEqual(state["policy_repairs"], 0)
                self.assertEqual(state["obligation"]["acceptance_repairs"], 1)
                self.assertGreaterEqual(state["obligation"]["slots"]["acceptance"]["repeats"], 1)
            return replies.pop(0)

        self.set_limits(max_calls=8, max_repairs=12)
        with patch.object(generation, "chat_completion", side_effect=llm), patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["error"], "generation_no_progress")
        self.assertEqual(len(seen), 5)
        repair_prompts = [batch for batch in seen if any(
            message.get("role") == "user" and "服务器自测未通过" in (message.get("content") or "") for message in batch)]
        self.assertEqual(len(repair_prompts), 2)
        feedbacks = [message["content"] for message in repair_prompts[-1]
                     if message.get("role") == "user" and "服务器自测未通过" in (message.get("content") or "")]
        self.assertEqual(len(feedbacks), 1)
        feedback = feedbacks[0]
        self.assertIn("场景专属断言", feedback)
        self.assertIn("空数据、缺字段、上游失败各自要有自己的提示", feedback)
        self.assertIn("慢请求必须在初始阶段断言加载状态", feedback)
        self.assertIn("只改样式不算修复", feedback)
        self.assertIn("price_slow", feedback)
        self.assertNotIn("相同产物已连续验收失败", feedback)
        html = (self.active_workspace(self.run["id"]) / "index.html").read_text()
        self.assertIn("<h1>公开行情。</h1>", html)
        self.assertEqual(result["billing"]["net_points"], 0)
        with self.assertRaises(Exception):
            store.save_run(1, self.app["id"], self.run["id"])

    @unittest.skipUnless(os.getenv("MICRO_BROWSER_INTEGRATION") == "1", "requires real sandboxed Chromium")
    async def test_scripted_generation_runs_real_browser_business_gate_before_private_publish(self):
        self.set_limits(max_calls=4)
        replies = model_responses()
        safe_html = HTML.replace("Number(data.quote.price).toFixed(2)",
                                 "typeof data?.quote?.price === 'number' && Number.isFinite(data.quote.price) ? data.quote.price.toFixed(2) : '暂不可用'")
        args = json.loads(replies[0]["tool_calls"][2]["function"]["arguments"])
        args["content"] = safe_html
        replies[0]["tool_calls"][2]["function"]["arguments"] = json.dumps(args)
        interaction = {"content": "", "usage": USAGE, "tool_calls": [{"id": "exercise-refresh", "type": "function", "function": {
            "name": "invstbot_test", "arguments": json.dumps({"assertions": [{"selector": "#price", "text_contains": "40.10",
                "after": {"action": "click", "selector": "#refresh"}}]})}}]}
        # setUp stubs the business runner for transaction tests; restore the
        # actual runner here, including its isolated subprocess and Chromium.
        from app.micro_research_validation import run_business_acceptance
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), replies[0], interaction, replies[1]])), patch(
            "app.micro_research_tools.run_business_acceptance", run_business_acceptance):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("self_test"))
        business = result["self_test"]["business_acceptance"]
        self.assertEqual(len(business["results"]), 6)
        self.assertTrue(all(case["status"] == "passed" for case in business["results"]))
        candidate = store.get_candidate_runtime(1, self.app["id"], self.run["id"])
        self.assertEqual(candidate["source"], "candidate")
        saved = store.save_run(1, self.app["id"], self.run["id"])
        self.assertEqual(saved["published_version"], 0)
        with self.assertRaises(HTTPException):
            store.create_share(1, self.app["id"])
        store.publish_version(1, self.app["id"], saved["latest_version"])
        share = store.create_share(1, self.app["id"])
        self.assertEqual(store.public_runtime(share["token"])["version"], 1)

    async def test_service_shutdown_preserves_a_resumable_unpaid_session(self):
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await self.generate()
        stopped = store.get_run(1, self.app["id"], self.run["id"])
        self.assertEqual(stopped["status"], "running")
        self.assertTrue(stopped["recovery"]["resumable"])
        self.assertEqual(self.balance(), 10000)

    async def test_shutdown_restores_committed_files_and_context_without_resetting_calls_or_usage(self):
        self.set_limits(max_calls=6)
        entered = asyncio.Event()
        replies = [brief_response(), model_responses()[0]]

        async def original_worker(*args, **kwargs):
            if replies:
                return replies.pop(0)
            entered.set()
            await asyncio.Event().wait()

        with patch.object(generation, "chat_completion", side_effect=original_worker):
            task = asyncio.create_task(self.generate())
            await asyncio.wait_for(entered.wait(), 4)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        interrupted = store.get_run(1, self.app["id"], self.run["id"])
        self.assertTrue(interrupted["recovery"]["resumable"])
        self.assertEqual(interrupted["usage"]["input_tokens"], 2300)
        import shutil
        shutil.rmtree(self.run["workspace"])
        seen = []

        async def resumed_worker(model, messages, **kwargs):
            seen.append(messages)
            self.assertIn("公开行情", (self.active_workspace(self.run["id"]) / "index.html").read_text())
            return model_responses()[1]

        with patch.object(generation, "chat_completion", side_effect=resumed_worker), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            passed = await self.generate()
        self.assertEqual(passed["status"], "passed", passed.get("error"))
        self.assertEqual(len(seen), 1)
        self.assertTrue(any(item.get("tool_calls") for item in seen[0]))
        self.assertEqual(passed["usage"]["input_tokens"], 4300)
        with get_conn() as conn:
            state = json.loads(conn.execute("SELECT state FROM micro_research_session WHERE run_id=?", (self.run["id"],)).fetchone()[0])
            charges = conn.execute("SELECT COUNT(*) FROM user_point_transaction WHERE ref_id=? AND type='consume'",
                                   (f"micro-run:{self.run['id']}",)).fetchone()[0]
        self.assertEqual(state["calls_used"], 4)
        self.assertEqual(len(state["unknown_reservations"]), 1)
        self.assertEqual(charges, 1)
        self.assertIn("公开行情", store.get_candidate_runtime(1, self.app["id"], self.run["id"])["html"])

    async def test_reclaim_after_worker_lease_keeps_images_draft_and_gaps(self):
        """A later claim, after WORKER_LEASE_SECONDS, still has the submission head.

        The first in-process call can see images on the run it just claimed.
        Rewriting progress must keep those images, the failure draft, its gaps
        and the source hints, because the next worker reads only that row.
        """
        from datetime import timedelta

        from app.micro_research_requirements import normalize_requirements
        from app.micro_research_session import WORKER_LEASE_SECONDS
        from app.micro_research_tools import MicroWorkspace
        from app.time_semantics import format_utc_storage, utc_now
        from app.uploads import save_bytes

        draft_html = HTML.replace("<h1>公开行情</h1>", "<h1>公开行情</h1><p id=\"draft\">FAILURE-DRAFT</p>")
        requirements = normalize_requirements(requirements_plan(), original_request=self.app["prompt"])
        suite = {"schema_version": 1, "cases": requirements["acceptance"]}
        gaps = [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]
        report = {
            "status": "failed",
            "requirements": requirements,
            "acceptance_suite": suite,
            "business_acceptance": {"ok": False, "status": "unverified", "errors": [], "unverified": gaps},
        }
        hints = [{"url": "https://example.com/quote", "title": "行情说明"}]
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        claim = store.claim_coding_session(1, self.app["id"], self.run["id"])
        workspace = MicroWorkspace(Path(claim["workspace"]), run_id=self.run["id"])
        workspace._write("index.html", draft_html)
        workspace._write("manifest.json", json.dumps(MANIFEST, ensure_ascii=False))
        failed = store.fail_run_with_billing(
            1, self.app["id"], self.run["id"], lambda: {"status": "refunded", "points": 0},
            error="generation_no_progress", self_test=report, worker=claim["worker"])
        self.assertEqual(failed["self_test"]["continuation"]["kind"], "failure_baseline")
        upload_dir = Path(self.temp.name) / "uploads"
        with patch.object(config, "UPLOAD_DIR", upload_dir, create=True):
            saved = save_bytes(png, "参考.png", "image/png", 1)
            attachments = [{"id": saved["id"], "kind": "image", "name": "参考.png"}]
            follow = store.create_run(1, self.app["id"], self.app["prompt"], source_hints=hints, attachments=attachments)
            head = follow["progress"][0]
            self.assertEqual(head["attachments"], attachments)
            self.assertIs(head["failure_baseline"], True)
            self.assertEqual(head["gaps"][0]["id"], "price_slow")
            self.assertEqual(head["source_hints"], hints)
            self.assertIn("FAILURE-DRAFT", (Path(follow["workspace"]) / "index.html").read_text())
            calls = []
            entered, release = asyncio.Event(), asyncio.Event()

            async def llm(model, messages, **kwargs):
                calls.append(json.loads(json.dumps(messages)))
                entered.set()
                await release.wait()
                return {"content": "", "usage": USAGE}

            async def until_model_call():
                task = asyncio.create_task(generation.generate_app(1, self.app["id"], follow["id"]))
                waiter = asyncio.create_task(entered.wait())
                try:
                    done, _pending = await asyncio.wait(
                        {task, waiter}, timeout=8, return_when=asyncio.FIRST_COMPLETED)
                    if task in done:
                        result = task.result()
                        if not entered.is_set():
                            run = store.get_run(1, self.app["id"], follow["id"])
                            self.fail(f"generation finished before the model request: {result} {run.get('error')} {run.get('status')}")
                    if entered.is_set():
                        return task
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    run = store.get_run(1, self.app["id"], follow["id"])
                    self.fail(f"generation stopped before the model request: {run.get('status')} {run.get('error')}")
                finally:
                    if not waiter.done():
                        waiter.cancel()

            def image_urls(messages):
                urls = []
                for message in messages:
                    content = message.get("content")
                    if not isinstance(content, list):
                        continue
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "image_url":
                            urls.append(part["image_url"]["url"])
                return urls

            with patch.object(generation, "chat_completion", side_effect=llm):
                first = await until_model_call()
                try:
                    persisted = store.get_run(1, self.app["id"], follow["id"])["progress"][0]
                    self.assertEqual(persisted["attachments"], attachments)
                    self.assertIs(persisted["failure_baseline"], True)
                    self.assertEqual(persisted["gaps"][0]["id"], "price_slow")
                    self.assertEqual(persisted["gaps"][0]["description"], "行情状态 slow")
                    self.assertEqual(persisted["source_hints"], hints)
                    first_images = image_urls(calls[0])
                    self.assertEqual(len(first_images), 1)
                    self.assertTrue(first_images[0].startswith("data:image/png;base64,"))
                    self.assertIn("上次未通过、但仍可修改的草稿", json.dumps(calls[0], ensure_ascii=False))
                finally:
                    first.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await first

            expired = format_utc_storage(utc_now() - timedelta(seconds=WORKER_LEASE_SECONDS + 1))
            with get_conn() as conn:
                conn.execute("UPDATE micro_research_session SET lease_expires_at=? WHERE run_id=?", (expired, follow["id"]))
                conn.execute("UPDATE micro_research_run SET lease_expires_at=? WHERE id=?", (expired, follow["id"]))
            self.assertTrue(store.coding_session_resumable(1, self.app["id"], follow["id"]))

            entered, release = asyncio.Event(), asyncio.Event()
            with patch.object(generation, "chat_completion", side_effect=llm):
                second = await until_model_call()
                try:
                    reclaimed = store.get_run(1, self.app["id"], follow["id"])
                    head = reclaimed["progress"][0]
                    self.assertEqual(reclaimed["recovery"]["attempt"], 2)
                    self.assertEqual(head["attachments"], attachments)
                    self.assertIs(head["failure_baseline"], True)
                    self.assertEqual([(item["id"], item["description"]) for item in head["gaps"]],
                                     [("price_slow", "行情状态 slow")])
                    self.assertEqual(head["source_hints"], hints)
                    self.assertEqual(image_urls(calls[1]), image_urls(calls[0]))
                    self.assertIn("上次未通过、但仍可修改的草稿", json.dumps(calls[1], ensure_ascii=False))
                    self.assertIn("FAILURE-DRAFT", (self.active_workspace(follow["id"]) / "index.html").read_text())
                    with get_conn() as conn:
                        state = json.loads(conn.execute(
                            "SELECT state FROM micro_research_session WHERE run_id=?", (follow["id"],)).fetchone()[0])
                    self.assertNotIn("image_url", json.dumps(state["messages"]))
                finally:
                    second.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await second

    async def test_interrupted_check_is_not_an_implicit_seal(self):
        self.set_limits(max_calls=3)
        entered = asyncio.Event()

        async def interrupted_validation(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *model_responses()])), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_tools.MicroWorkspace.run_business_acceptance", side_effect=interrupted_validation):
            task = asyncio.create_task(self.generate())
            await asyncio.wait_for(entered.wait(), 4)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        with patch.object(generation, "chat_completion", new=AsyncMock()) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)) as browser:
            result = await self.generate()
        llm.assert_not_awaited()
        self.assertEqual(browser.await_count, 0)
        self.assertEqual(result["error"], "generation_budget_exceeded")
        with self.assertRaises(HTTPException):
            store.save_run(1, self.app["id"], self.run["id"])

    async def test_required_visual_review_uses_same_model_budget_and_private_image_evidence(self):
        from test_micro_research_vision import captures, response
        current = store.get_run(1, self.app["id"], self.run["id"])
        current["progress"][0]["quality"] = {"vision_mode": "required"}
        store.update_run(1, self.app["id"], self.run["id"], progress=current["progress"])
        images = captures()
        import hashlib
        images["html_hash"] = hashlib.sha256(HTML.encode()).hexdigest()
        reply = response()
        reply["usage"] = USAGE
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *model_responses(), reply])) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_vision.capture_screenshots", new=AsyncMock(return_value=images)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(result["usage"]["input_tokens"], 6300)
        self.assertEqual(llm.await_count, 4)
        visual = result["self_test"]["visual_review"]
        self.assertTrue(visual["ok"])
        self.assertEqual(len(visual["evidence"]), 2)
        serialized = json.dumps(result)
        self.assertNotIn("data:image/", serialized)
        self.assertNotIn("data_base64", serialized)
        store.save_run(1, self.app["id"], self.run["id"])
        store.publish_version(1, self.app["id"], 1)

    async def test_visual_model_retries_are_bounded_and_unknown_usage_is_not_billed(self):
        from test_micro_research_vision import captures, response
        import hashlib
        for errors, passed, expected_calls in [
            ([503], True, 5), ([503, 503, 503], False, 6), ([401], False, 4),
        ]:
            with self.subTest(errors=errors):
                if self.run["status"] != "queued":
                    self.run = store.create_run(1, self.app["id"])
                current = store.get_run(1, self.app["id"], self.run["id"])
                current["progress"][0]["quality"] = {"vision_mode": "required"}
                store.update_run(1, self.app["id"], self.run["id"], progress=current["progress"])
                images = captures()
                images["html_hash"] = hashlib.sha256(HTML.encode()).hexdigest()
                reply = response()
                reply["usage"] = USAGE
                failures = [LLMError("private provider response", status_code=status) for status in errors]
                with patch.object(generation, "chat_completion", new=AsyncMock(
                    side_effect=[brief_response(), *model_responses(), *failures, reply]
                )) as llm, patch("app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
                    "app.micro_research_vision.capture_screenshots", new=AsyncMock(return_value=images)):
                    result = await self.generate()
                self.run = result
                self.assertEqual(result["status"], "passed" if passed else "failed", result.get("error"))
                self.assertEqual(llm.await_count, expected_calls)
                self.assertEqual(result["recovery"]["unknown_calls"], len(errors))
                self.assertNotIn("private provider response", json.dumps(result))
                if passed:
                    self.assertEqual(result["usage"]["input_tokens"], 6300)
                    self.assertEqual(result["billing"]["net_points"], generation_billing(1, result["id"])["points"])
                    with get_conn() as conn:
                        debit = conn.execute("SELECT tokens_input FROM user_point_transaction WHERE ref_id=?",
                                             (f"micro-run:{result['id']}",)).fetchone()
                    self.assertEqual(debit["tokens_input"], 6300)
                else:
                    self.assertEqual(result["error"], "visual_review_unverified")
                    self.assertEqual(result["billing"]["net_points"], 0)

    async def test_visual_retry_limit_survives_service_shutdown(self):
        from test_micro_research_vision import captures
        import hashlib
        current = store.get_run(1, self.app["id"], self.run["id"])
        current["progress"][0]["quality"] = {"vision_mode": "required"}
        store.update_run(1, self.app["id"], self.run["id"], progress=current["progress"])
        images = captures()
        images["html_hash"] = hashlib.sha256(HTML.encode()).hexdigest()
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[
            brief_response(), *model_responses(), LLMError("busy", status_code=503), asyncio.CancelledError()
        ])), patch("app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_vision.capture_screenshots", new=AsyncMock(return_value=images)):
            with self.assertRaises(asyncio.CancelledError):
                await self.generate()
        with get_conn() as conn:
            state = json.loads(conn.execute("SELECT state FROM micro_research_session WHERE run_id=?", (self.run["id"],)).fetchone()[0])
        self.assertEqual(state["vision_retries"], 1)
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[
            LLMError("busy", status_code=503), LLMError("busy", status_code=503)
        ])) as llm, patch("app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_vision.capture_screenshots", new=AsyncMock(return_value=images)):
            result = await self.generate()
        self.assertEqual(llm.await_count, 2)
        self.assertEqual(result["error"], "visual_review_unverified")
        self.assertEqual(result["billing"]["net_points"], 0)

    async def test_required_visual_review_cannot_silently_publish_when_unverified(self):
        current = store.get_run(1, self.app["id"], self.run["id"])
        current["progress"][0]["quality"] = {"vision_mode": "required"}
        store.update_run(1, self.app["id"], self.run["id"], progress=current["progress"])
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *model_responses()])), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_vision.capture_screenshots", new=AsyncMock(return_value={"ok": False})):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "visual_review_unverified")
        self.assertEqual(result["self_test"]["visual_review"]["status"], "unverified")
        self.assertEqual(result["billing"]["net_points"], 0)
        with self.assertRaises(HTTPException):
            store.save_run(1, self.app["id"], self.run["id"])

    async def test_advisory_visual_issues_preserve_candidate_when_no_repair_budget_remains(self):
        from test_micro_research_vision import captures, response
        self.set_limits(max_calls=6, max_total_tokens=30000, max_output_tokens=8192, max_reply_tokens=2048)
        current = store.get_run(1, self.app["id"], self.run["id"])
        current["progress"][0]["quality"] = {"vision_mode": "advisory"}
        store.update_run(1, self.app["id"], self.run["id"], progress=current["progress"])
        images = captures()
        import hashlib
        images["html_hash"] = hashlib.sha256(HTML.encode()).hexdigest()
        reply = response(status="failed", issues=[{"severity": "major", "viewport": "narrow", "category": "layout",
            "description": "Controls are crowded.", "suggestion": "Stack the controls."}])
        reply["usage"] = {"input_tokens": 16000, "output_tokens": 2048}
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *model_responses(), reply])) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch(
            "app.micro_research_vision.capture_screenshots", new=AsyncMock(return_value=images)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(result["self_test"]["visual_review"]["status"], "failed")
        self.assertEqual(llm.await_count, 4)
        self.assertIn("公开行情", store.get_candidate_runtime(1, self.app["id"], self.run["id"])["html"])

    async def test_long_session_compacts_semantic_history_and_keeps_accepted_contract(self):
        from app.micro_research_context import SUMMARY_SYSTEM
        self.set_limits(max_context_chars=18000, max_calls=40)
        turns, summaries = 0, 0

        async def coding(model, messages, **kwargs):
            nonlocal turns, summaries
            if not kwargs.get("tools"):
                if messages[0]["content"] == SUMMARY_SYSTEM:
                    summaries += 1
                    return {"content": json.dumps({"decisions": ["保留公开行情"], "completed": ["创建页面"],
                        "pending": ["继续检查"], "cautions": ["缺失值不补零"]}), "usage": USAGE}
                return brief_response()
            turns += 1
            if turns == 1:
                return model_responses()[0]
            if turns < 24:
                return {"content": "正在核对当前状态和展示逻辑。" * 30, "usage": USAGE, "tool_calls": [{
                    "id": f"read-{turns}", "type": "function", "function": {"name": "invstbot_read_file",
                    "arguments": json.dumps({"path": "index.html", "limit": 200})}}]}
            return model_responses()[1]

        with patch.object(generation, "chat_completion", side_effect=coding), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertGreater(summaries, 0)
        self.assertGreater(result["progress"][0]["compaction_count"], 0)
        self.assertEqual(result["self_test"]["requirements"]["original_request"], self.app["prompt"])
        self.assertEqual(len(result["self_test"]["acceptance_suite"]["cases"]), 6)

    async def test_duplicate_worker_does_not_call_model(self):
        store.claim_run(1, self.app["id"], self.run["id"])
        with patch.object(generation, "chat_completion", new=AsyncMock()) as llm:
            await self.generate()
        llm.assert_not_awaited()

    def test_ordinary_chat_does_not_mount_coding_tools(self):
        from app.mybot_local import bot_chat_tool_allowlist
        for allow_writes in (False, True):
            names = bot_chat_tool_allowlist(allow_task_writes=allow_writes)
            self.assertFalse(any(name.startswith("invstbot_") for name in names))

    def test_exact_formula_idempotent_charge_and_refund(self):
        rid = self.run["id"]
        billing = settle_generation(1, "mybot_flash", rid, USAGE, success=True)
        consumed = 10000 - self.balance()
        self.assertGreater(consumed, 0)
        self.assertEqual(billing["points"], consumed)
        settle_generation(1, "mybot_flash", rid, USAGE, success=True)
        self.assertEqual(10000 - self.balance(), consumed)
        consume_points(1, "mybot_flash", 2000, 2000, "comparison", cached_input_tokens=500)
        self.assertEqual(10000 - self.balance(), consumed * 2)
        self.assertEqual(refund_generation(1, rid)["refunded_points"], consumed)
        self.assertEqual(refund_generation(1, rid)["refunded_points"], consumed)
        self.assertEqual(self.balance(), 10000 - consumed)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT total_granted FROM user_point_account WHERE user_id=1").fetchone()[0], 10000)
            note = conn.execute("SELECT note FROM user_point_transaction WHERE ref_id=?",
                                (f"micro-run:{rid}:refund",)).fetchone()[0]
            self.assertIn("已退还", note)
        with self.assertRaises(RuntimeError):
            settle_generation(1, "mybot_flash", rid, USAGE, success=True)

    async def test_repeated_html_rewrites_do_not_exhaust_context_chars(self):
        old_html = HTML.replace("</body>", "<!--" + ("O" * 12_000) + "--></body>")
        new_html = HTML.replace("</body>", "<!--" + ("N" * 12_000) + "--></body>")
        manifest_args = json.dumps({"path": "manifest.json", "content": json.dumps(MANIFEST)})
        old_args = json.dumps({"path": "index.html", "content": old_html})
        new_args = json.dumps({"path": "index.html", "content": new_html})
        receipt = json.dumps({"ok": True, "path": "index.html", "bytes": 1, "self_tests_invalidated": True})

        def assistant(pairs):
            return {"role": "assistant", "content": "", "reasoning_content": "preserved protocol",
                    "tool_calls": [{"id": str(i), "type": "function", "function": {
                        "name": "invstbot_write_file", "arguments": args}} for i, args in pairs]}

        from app.micro_research_requirements import capability_catalog, normalize_requirements
        spec = normalize_requirements(requirements_plan(), original_request=self.app["prompt"])
        plan_receipt = json.dumps({"ok": True, "requirements_registered": True, "goal": spec["goal"],
                                  "acceptance_case_count": len(spec["acceptance"]), "capability_gaps": [],
                                  "message": "验收计划已登记，未验证或不支持的数据需求不能算作通过。"}, ensure_ascii=False)
        base = [{"role": "system", "content": generation.SYSTEM_PROMPT + "\n数据能力目录：" + json.dumps(capability_catalog(), ensure_ascii=False)},
                {"role": "user", "content": self.app["prompt"]}]
        round1 = [assistant([("0", manifest_args), ("1", old_args)]),
                  {"role": "tool", "tool_call_id": "requirements-plan", "content": plan_receipt},
                  {"role": "tool", "tool_call_id": "0", "content": receipt},
                  {"role": "tool", "tool_call_id": "1", "content": receipt}]
        round1[0]["tool_calls"].insert(0, plan_call())
        round2 = [assistant([("2", new_args)]),
                  {"role": "tool", "tool_call_id": "2", "content": receipt}]
        call2 = len(json.dumps(base + round1, ensure_ascii=False))
        call3 = len(json.dumps(base + round1 + round2, ensure_ascii=False))
        elided = len(json.dumps(generation.elide_stale_tool_payloads(base + round1 + round2), ensure_ascii=False))
        budget = call2 + 2_500
        self.assertLess(call2, budget)
        self.assertGreater(call3, budget)
        self.assertLess(elided, budget)
        self.set_limits(max_context_chars=budget)
        calls = []

        async def llm(model, messages, **kwargs):
            if not kwargs.get("tools"):
                return brief_response()
            calls.append(json.loads(json.dumps(messages)))
            if len(calls) == 1:
                return {"content": "", "usage": USAGE, "reasoning_content": "preserved protocol",
                        "tool_calls": [plan_call(), *[{"id": str(i), "type": "function", "function": {
                            "name": "invstbot_write_file", "arguments": args}}
                            for i, args in enumerate((manifest_args, old_args))]]}
            if len(calls) == 2:
                return {"content": "", "usage": USAGE, "reasoning_content": "preserved protocol",
                        "tool_calls": [{"id": "2", "type": "function", "function": {
                            "name": "invstbot_write_file", "arguments": new_args}}]}
            return seal_turn()

        with patch.object(generation, "chat_completion", side_effect=llm), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(len(calls), 3)
        third = json.dumps(calls[2], ensure_ascii=False)
        self.assertNotIn("O" * 200, third)
        self.assertIn("N" * 200, third)
        self.assertLessEqual(len(third), budget)
        historical = json.loads(calls[2][2]["tool_calls"][2]["function"]["arguments"])
        self.assertEqual(historical["path"], "index.html")
        self.assertIn(f"chars={len(old_html)}", historical["content"])
        manifest = json.loads(json.loads(calls[2][2]["tool_calls"][1]["function"]["arguments"])["content"])
        self.assertEqual(manifest["title"], "公开行情")
        self.assertNotIn("[elided", calls[2][2]["tool_calls"][1]["function"]["arguments"])
        self.assertIn("reasoning_content", calls[2][2])
        self.assertIn("N" * 200, calls[2][6]["tool_calls"][0]["function"]["arguments"])

    def _publish_current(self, html=None):
        from app.micro_research_tools import MicroWorkspace
        path = Path(self.run["workspace"])
        (path / "manifest.json").write_text(json.dumps(MANIFEST, ensure_ascii=False, separators=(",", ":")))
        (path / "index.html").write_text(html or HTML)
        fingerprint = MicroWorkspace(path).fingerprint()
        report = green_report(fingerprint, original_request=self.app["prompt"])
        self.assertTrue(store.claim_run(1, self.app["id"], self.run["id"]))
        store.finish_run(1, self.app["id"], self.run["id"], "passed", self_test=report, artifact_hash=fingerprint)
        saved = store.save_run(1, self.app["id"], self.run["id"])
        return store.publish_version(1, self.app["id"], saved["latest_version"])

    def test_continue_prompt_names_the_saved_version_without_inlining_html(self):
        run = {"prompt": "增加市净率", "progress": [{"stage": "prepare", "mode": "continue", "base_version": 3}]}
        text = generation.opening_user_message("查看600570价格\n" + ("H" * 50), run)
        self.assertIn("版本 3", text)
        self.assertIn("查看600570价格", text)
        self.assertIn("本次修改：\n增加市净率", text)
        self.assertNotIn("H" * 50, text[:80])
        self.assertNotIn("<html", text)
        self.assertNotIn("KEEP-MARKER", text)
        scratch = {"prompt": "查看600570价格", "progress": [{"stage": "prepare"}]}
        self.assertEqual(generation.opening_user_message("ignored", scratch), "查看600570价格")
        self.assertEqual(generation.opening_system_message(scratch), generation.SYSTEM_PROMPT)
        self.assertTrue(generation.opening_system_message(run).startswith(generation.SYSTEM_PROMPT))
        self.assertIn(generation.CONTINUE_SYSTEM, generation.opening_system_message(run))

    def test_regenerate_replaces_prompt_and_starts_from_an_empty_workspace(self):
        store.finish_run(1, self.app["id"], self.run["id"], "failed", error="stop")
        regenerated = store.create_run(1, self.app["id"], "全新需求")
        self.assertEqual(store.get_app(1, self.app["id"])["prompt"], "全新需求")
        self.assertEqual(list(Path(regenerated["workspace"]).iterdir()), [])
        self.assertNotIn("mode", regenerated["progress"][0])

    def test_continue_edit_requires_a_saved_version_and_rejects_a_mixed_request(self):
        store.finish_run(1, self.app["id"], self.run["id"], "failed", error="stop")
        with self.assertRaises(HTTPException) as missing:
            store.create_run(1, self.app["id"], instruction="增加市净率")
        self.assertEqual(missing.exception.status_code, 409)
        self.assertIn("保存", missing.exception.detail)
        self.assertEqual(store.get_app(1, self.app["id"])["prompt"], "查看600570价格")
        with self.assertRaises(HTTPException) as mixed:
            store.create_run(1, self.app["id"], "全新需求", instruction="增加市净率")
        self.assertEqual(mixed.exception.status_code, 422)

    def test_continue_edit_rejects_saved_bytes_that_cannot_be_edited(self):
        self._publish_current()
        with get_conn() as conn:
            conn.execute("UPDATE micro_research_version SET html=? WHERE app_id=?", ("<main>broken</main>", self.app["id"]))
        with self.assertRaises(HTTPException) as caught:
            store.create_run(1, self.app["id"], instruction="改一下")
        self.assertEqual(caught.exception.status_code, 409)
        latest = store.get_app(1, self.app["id"])
        self.assertEqual(latest["latest_version"], 1)
        self.assertEqual(latest["latest_run"]["status"], "published")
        self.assertEqual(latest["prompt"], "查看600570价格")

    async def test_continue_edit_unchanged_workspace_does_not_charge_or_create_a_version(self):
        self._publish_current()
        self.run = store.create_run(1, self.app["id"], instruction="微调面板标题")
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=[{"content": "", "usage": USAGE, "tool_calls": [plan_call()]}, seal_turn("已修改")])), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(result["error"], "no_changes")
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(self.balance(), 10000)
        self.assertEqual(store.get_runtime(1, self.app["id"])["version"], 1)

    async def test_continue_edit_resume_before_first_checkpoint_rejects_unchanged_code_without_charge(self):
        self._publish_current()
        self.run = store.create_run(1, self.app["id"], instruction="微调面板标题")
        with patch("app.micro_research_validation.browser_preflight", side_effect=asyncio.CancelledError), patch.object(
            generation, "chat_completion", new=AsyncMock()
        ) as model:
            with self.assertRaises(asyncio.CancelledError):
                await self.generate()
        model.assert_not_awaited()
        interrupted = store.get_run(1, self.app["id"], self.run["id"])
        self.assertTrue(interrupted["recovery"]["resumable"])
        self.assertEqual(interrupted["recovery"]["checkpoint_revision"], 0)
        with get_conn() as conn:
            state = json.loads(conn.execute("SELECT state FROM micro_research_session WHERE run_id=?",
                                            (self.run["id"],)).fetchone()[0])
        self.assertNotIn("base_hashes", state)
        self.assertNotIn("messages", state)

        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[
            {"content": "", "usage": USAGE, "tool_calls": [plan_call()]},
            seal_turn("已修改"),
        ])) as model, patch("app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            result = await self.generate()
        self.assertEqual(model.await_count, 2)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "no_changes")
        self.assertEqual(result["usage"]["input_tokens"], 4000)
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(self.balance(), 10000)
        with get_conn() as conn:
            charges = conn.execute("SELECT COUNT(*) FROM user_point_transaction WHERE ref_id=? AND type='consume'",
                                   (f"micro-run:{self.run['id']}",)).fetchone()[0]
            versions = conn.execute("SELECT COUNT(*) FROM micro_research_version WHERE app_id=?",
                                    (self.app["id"],)).fetchone()[0]
        self.assertEqual(charges, 0)
        self.assertEqual(versions, 1)
        self.assertEqual(store.get_runtime(1, self.app["id"])["version"], 1)

    async def test_continue_edit_revises_the_saved_app_instead_of_creating_another(self):
        seeded = HTML.replace("<h1>公开行情</h1>", "<h1>公开行情</h1><p id=\"keep\">KEEP-MARKER</p>")
        published = self._publish_current(seeded)
        self.assertEqual(published["latest_version"], 1)
        self.assertEqual(published["prompt"], "查看600570价格")
        follow = store.create_run(1, self.app["id"], instruction="把标题改成韭菜数据监控台")
        self.assertEqual(follow["app_id"], self.app["id"])
        self.assertEqual(follow["prompt"], "把标题改成韭菜数据监控台")
        self.assertEqual(follow["progress"][0]["mode"], "continue")
        self.assertEqual(follow["progress"][0]["base_version"], 1)
        self.assertEqual(store.get_app(1, self.app["id"])["prompt"], "查看600570价格")
        self.assertEqual(len(store.list_apps(1)), 1)
        workspace = Path(follow["workspace"])
        self.assertIn("KEEP-MARKER", (workspace / "index.html").read_text())
        manifest = json.loads((workspace / "manifest.json").read_text())
        self.assertNotIn("app_id", manifest)
        self.assertNotIn("version", manifest)
        calls = []
        edit = {"path": "index.html", "old_text": "<h1>公开行情</h1>", "new_text": "<h1>韭菜数据监控台</h1>"}
        plan = {"diagnosis": "现有标题位于 index.html 的 h1，行情读取与标题分开。",
                "steps": ["局部修改 h1 文案", "复测行情及标题"]}

        def call(call_id, name, arguments):
            return {"id": call_id, "type": "function", "function": {
                "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}

        async def llm(model, messages, **kwargs):
            workspace = self.active_workspace(follow["id"])
            calls.append(json.loads(json.dumps(messages)))
            if len(calls) == 1:
                self.assertIn("KEEP-MARKER", (workspace / "index.html").read_text())
                names = {tool["function"]["name"] for tool in kwargs["tools"]}
                self.assertNotIn("invstbot_write_file", names)
                self.assertIn("invstbot_edit_history", names)
                self.assertIn("invstbot_plan_edit", names)
                return {"content": "", "usage": USAGE, "tool_calls": [
                    plan_call(),
                    call("read-1", "invstbot_read_file", {"path": "index.html"}),
                    call("read-2", "invstbot_read_file", {"path": "manifest.json"}),
                    call("plan-early", "invstbot_plan_edit", plan),
                    call("overwrite-1", "invstbot_write_file", {"path": "index.html", "content": "replacement"}),
                ]}
            if len(calls) == 2:
                self.assertIn("KEEP-MARKER", json.loads(messages[-4]["content"])["content"])
                self.assertEqual(json.loads(messages[-2]["content"])["error"],
                                 "read_saved_files_and_wait_for_results_before_planning")
                self.assertFalse(json.loads(messages[-1]["content"])["ok"])
                return {"content": "", "usage": USAGE, "tool_calls": [
                    call("plan-1", "invstbot_plan_edit", plan),
                    call("edit-early", "invstbot_edit_file", edit),
                ]}
            if len(calls) == 3:
                self.assertTrue(json.loads(messages[-2]["content"])["plan_accepted"])
                self.assertEqual(json.loads(messages[-1]["content"])["error"],
                                 "submit_edit_plan_and_wait_for_acceptance_before_editing")
                self.assertEqual((workspace / "index.html").read_text(), seeded)
                return {"content": "", "usage": USAGE, "tool_calls": [
                    call("edit-1", "invstbot_edit_file", edit),
                ]}
            return seal_turn("已按要求改好。")

        with patch.object(generation, "chat_completion", side_effect=llm), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            await generation.generate_app(1, self.app["id"], follow["id"])
        result = store.get_run(1, self.app["id"], follow["id"])
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(len(calls), 4)
        self.assertIn(generation.CONTINUE_SYSTEM, calls[0][0]["content"])
        user = calls[0][1]["content"]
        self.assertIn("原需求：\n查看600570价格", user)
        self.assertIn("本次修改：\n把标题改成韭菜数据监控台", user)
        self.assertIn("版本 1", user)
        self.assertNotIn("KEEP-MARKER", user)
        revised = (self.active_workspace(follow["id"]) / "index.html").read_text()
        self.assertIn("<h1>韭菜数据监控台</h1>", revised)
        self.assertIn("KEEP-MARKER", revised)
        self.assertEqual(result["progress"][0]["mode"], "continue")
        self.assertEqual(result["progress"][0]["edit_plan"], plan)
        saved = store.save_run(1, self.app["id"], follow["id"])
        self.assertEqual(saved["id"], self.app["id"])
        self.assertEqual(saved["latest_version"], 2)
        self.assertEqual(saved["prompt"], "查看600570价格")
        self.assertEqual(len(store.list_apps(1)), 1)
        runtime = store.get_runtime(1, self.app["id"])
        self.assertEqual(runtime["version"], 2)
        self.assertIn("韭菜数据监控台", runtime["html"])
        self.assertIn("KEEP-MARKER", runtime["html"])
        history = generation._edit_history(1, self.app["id"], {"limit": 3})
        self.assertEqual(history["items"][0]["instruction"], "把标题改成韭菜数据监控台")
        self.assertEqual(history["items"][0]["changed_files"], ["index.html"])
        self.assertEqual(history["items"][0]["summary"], "已按要求改好。")
        next_run = store.create_run(1, self.app["id"], instruction="把字体调大")
        self.assertIn("韭菜数据监控台", (Path(next_run["workspace"]) / "index.html").read_text())
        next_prompt = generation.opening_user_message(saved["prompt"], next_run, history=history["items"])
        self.assertIn("把标题改成韭菜数据监控台", next_prompt)
        self.assertTrue(next_prompt.endswith("本次修改：\n把字体调大"))
        with get_conn() as conn:
            rows = conn.execute("SELECT version, html FROM micro_research_version WHERE app_id=? ORDER BY version", (self.app["id"],)).fetchall()
        self.assertEqual([row["version"] for row in rows], [1, 2])
        self.assertIn("<h1>公开行情</h1>", rows[0]["html"])
        self.assertNotIn("韭菜数据监控台", rows[0]["html"])

    async def test_sweeper_resumes_same_run_without_new_budget_or_double_charge(self):
        rid = self.run["id"]
        claim = store.claim_coding_session(1, self.app["id"], rid)
        self.assertTrue(store.release_coding_session(1, self.app["id"], rid, claim["worker"]))
        scheduled = []

        def schedule(awaitable, **kwargs):
            task = asyncio.create_task(awaitable)
            scheduled.append(task)
            return task

        with patch("app.background_tasks.spawn_background_task", side_effect=schedule), patch.object(
            generation, "chat_completion", new=AsyncMock(side_effect=model_responses())
        ) as model, patch("app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)):
            self.assertEqual(await generation.recover_expired_generations(), 1)
            await asyncio.gather(*scheduled)
            self.assertEqual(await generation.recover_expired_generations(), 0)

        result = store.get_run(1, self.app["id"], rid)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["recovery"]["attempt"], 2)
        self.assertEqual(model.await_count, 2)  # takeover does not repeat refinement
        self.assertEqual(result["usage"]["input_tokens"], 4000)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM micro_research_run WHERE app_id=?",
                                          (self.app["id"],)).fetchone()[0], 1)
            debits = conn.execute("SELECT delta FROM user_point_transaction WHERE ref_id=?",
                                 (f"micro-run:{rid}",)).fetchall()
        self.assertEqual(len(debits), 1)
        self.assertLess(debits[0]["delta"], 0)

    async def test_dead_worker_recovers_settled_debit(self):
        rid = self.run["id"]
        settle_generation(1, "mybot_flash", rid, USAGE, success=True)
        with get_conn() as conn:
            conn.execute("UPDATE micro_research_run SET lease_expires_at='2000-01-01 00:00:00' WHERE id=?", (rid,))
        self.assertEqual(await generation.recover_expired_generations(), 1)
        self.assertEqual(self.balance(), 10000)
        self.assertEqual(generation_billing(1, rid)["net_points"], 0)


if __name__ == "__main__":
    unittest.main()
