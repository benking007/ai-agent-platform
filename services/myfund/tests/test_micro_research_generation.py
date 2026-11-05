"""End-to-end generation contracts with a scripted model and isolated SQLite.

Browser execution is covered by the separate Chromium tests. These checks
exercise real workspaces, persisted self-test gates, versions and point ledger.
"""
import asyncio
import json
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


def model_responses():
    return [{"content": "", "usage": USAGE, "reasoning_content": "preserved protocol",
             "tool_calls": [{"id": str(i), "type": "function", "function": {
                 "name": "invstbot_write_file", "arguments": json.dumps({"path": name, "content": value})}}
                 for i, (name, value) in enumerate((('manifest.json', json.dumps(MANIFEST)), ('index.html', HTML)))]},
            {"content": "已完成。", "usage": USAGE}]


class GenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True)]
        for item in self.patches:
            item.start()
        reset_reserved_column_cache()
        with get_conn() as conn:
            conn.executescript('''CREATE TABLE user(id INTEGER PRIMARY KEY);
              INSERT INTO user VALUES(1); INSERT INTO user VALUES(2);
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
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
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
        self.assertEqual([m["role"] for m in calls[2][0][-3:]], ["assistant", "tool", "tool"])
        self.assertEqual([event["stage"] for event in result["progress"]][:3], ["prepare", "refining", "generating"])
        self.assertNotIn(BRIEF, json.dumps(result["progress"], ensure_ascii=False))
        before_save = self.balance()
        saved = store.save_run(1, self.app["id"], self.run["id"])
        self.assertEqual(saved["latest_version"], 1)
        self.assertEqual(saved["prompt"], self.app["prompt"])
        history = store.list_version_history(1, self.app["id"])
        self.assertEqual(history["items"][0]["instruction"], self.app["prompt"])
        self.assertEqual(self.balance(), before_save)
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
                    "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []}),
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

    async def test_new_budget_can_finish_beyond_old_token_limits(self):
        replies = model_responses()
        for response in replies:
            response["usage"] = {"input_tokens": 100000, "output_tokens": 30000}
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[brief_response(), *replies])), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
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
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual([call.kwargs["max_tokens"] for call in llm.await_args_list], [1800, 548])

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

    async def test_paid_passed_draft_cannot_be_replaced_before_save(self):
        self._publish_current()
        self.run = store.create_run(1, self.app["id"], "补充一个筛选条件")
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=model_responses())) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(llm.await_count, 2)
        self.assertNotIn("refining", [event["stage"] for event in result["progress"]])
        self.assertGreater(result["billing"]["net_points"], 0)
        with self.assertRaises(HTTPException) as caught:
            store.create_run(1, self.app["id"], "重新生成")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(store.save_run(1, self.app["id"], self.run["id"])["latest_version"], 2)
        self.assertEqual(store.create_run(1, self.app["id"])["status"], "queued")

    async def test_release_storage_is_checked_before_debit(self):
        self._publish_current()
        with get_conn() as conn:
            used = store._release_bytes_used(conn, self.app["id"])
        with patch.object(store, "MAX_APP_RELEASE_BYTES", used + 1):
            self.run = store.create_run(1, self.app["id"])
            with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=model_responses())), patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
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

    async def test_cancelled_generation_refunds_and_marks_failed(self):
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await self.generate()
        self.assertEqual(store.get_run(1, self.app["id"], self.run["id"])["status"], "failed")
        self.assertEqual(self.balance(), 10000)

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

        base = [{"role": "system", "content": generation.SYSTEM_PROMPT},
                {"role": "user", "content": self.app["prompt"]}]
        round1 = [assistant([("0", manifest_args), ("1", old_args)]),
                  {"role": "tool", "tool_call_id": "0", "content": receipt},
                  {"role": "tool", "tool_call_id": "1", "content": receipt}]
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
                        "tool_calls": [{"id": str(i), "type": "function", "function": {
                            "name": "invstbot_write_file", "arguments": args}}
                            for i, args in enumerate((manifest_args, old_args))]}
            if len(calls) == 2:
                return {"content": "", "usage": USAGE, "reasoning_content": "preserved protocol",
                        "tool_calls": [{"id": "2", "type": "function", "function": {
                            "name": "invstbot_write_file", "arguments": new_args}}]}
            return {"content": "已完成。", "usage": USAGE}

        with patch.object(generation, "chat_completion", side_effect=llm), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
            result = await self.generate()
        self.assertEqual(result["status"], "passed", result.get("error"))
        self.assertEqual(len(calls), 3)
        third = json.dumps(calls[2], ensure_ascii=False)
        self.assertNotIn("O" * 200, third)
        self.assertIn("N" * 200, third)
        self.assertLessEqual(len(third), budget)
        historical = json.loads(calls[2][2]["tool_calls"][1]["function"]["arguments"])
        self.assertEqual(historical["path"], "index.html")
        self.assertIn(f"chars={len(old_html)}", historical["content"])
        manifest = json.loads(json.loads(calls[2][2]["tool_calls"][0]["function"]["arguments"])["content"])
        self.assertEqual(manifest["title"], "公开行情")
        self.assertNotIn("[elided", calls[2][2]["tool_calls"][0]["function"]["arguments"])
        self.assertIn("reasoning_content", calls[2][2])
        self.assertIn("N" * 200, calls[2][5]["tool_calls"][0]["function"]["arguments"])

    def _publish_current(self, html=None):
        from app.micro_research_tools import MicroWorkspace
        path = Path(self.run["workspace"])
        (path / "manifest.json").write_text(json.dumps(MANIFEST, ensure_ascii=False, separators=(",", ":")))
        (path / "index.html").write_text(html or HTML)
        fingerprint = MicroWorkspace(path).fingerprint()
        report = {"status": "passed", "fingerprint": fingerprint,
                  "test": {"ok": True, "fingerprint": fingerprint},
                  "visual_qa": {"ok": True, "fingerprint": fingerprint}}
        self.assertTrue(store.claim_run(1, self.app["id"], self.run["id"]))
        store.finish_run(1, self.app["id"], self.run["id"], "passed", self_test=report, artifact_hash=fingerprint)
        return store.save_run(1, self.app["id"], self.run["id"])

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
            return_value={"content": "已修改", "usage": USAGE})), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
            result = await self.generate()
        self.assertEqual(result["error"], "no_changes")
        self.assertEqual(result["billing"]["net_points"], 0)
        self.assertEqual(self.balance(), 10000)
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
            calls.append(json.loads(json.dumps(messages)))
            if len(calls) == 1:
                self.assertIn("KEEP-MARKER", (workspace / "index.html").read_text())
                names = {tool["function"]["name"] for tool in kwargs["tools"]}
                self.assertNotIn("invstbot_write_file", names)
                self.assertIn("invstbot_edit_history", names)
                self.assertIn("invstbot_plan_edit", names)
                return {"content": "", "usage": USAGE, "tool_calls": [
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
            return {"content": "已按要求改好。", "usage": USAGE}

        with patch.object(generation, "chat_completion", side_effect=llm), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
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
        revised = (workspace / "index.html").read_text()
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
