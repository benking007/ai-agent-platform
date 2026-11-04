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

from app import config, micro_research_generation as generation
from app import micro_research_store as store
from app.db import get_conn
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
        calls = []
        responses = model_responses()

        async def llm(model, messages, **kwargs):
            calls.append(json.loads(json.dumps(messages)))
            return responses.pop(0)

        with patch.object(generation, "chat_completion", side_effect=llm), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["usage"]["input_tokens"], 4000)
        self.assertTrue(result["self_test"]["test"]["ok"])
        self.assertIn("reasoning_content", calls[1][2])
        self.assertEqual([m["role"] for m in calls[1][-3:]], ["assistant", "tool", "tool"])
        before_save = self.balance()
        saved = store.save_run(1, self.app["id"], self.run["id"])
        self.assertEqual(saved["latest_version"], 1)
        self.assertEqual(self.balance(), before_save)
        share = store.create_share(1, self.app["id"])
        public = store.public_runtime(share["token"])
        self.assertEqual(public["version"], 1)
        self.assertNotIn("prompt", public)
        self.assertNotIn("owner_user_id", public["manifest"])
        with get_conn() as conn:
            audits = conn.execute("SELECT event FROM micro_research_audit WHERE run_id=?", (self.run["id"],)).fetchall()
        self.assertIn("invstbot_write_file", [r[0] for r in audits])

    async def test_model_failure_free_private_draft(self):
        responses = model_responses()
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=[responses[0], RuntimeError("secret upstream url/token")] )):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "generation_failed")
        self.assertEqual(result["usage"]["input_tokens"], 2000)
        self.assertEqual(self.balance(), 10000)
        self.assertEqual(result["billing"]["status"], "refunded")
        with self.assertRaises(Exception):
            store.save_run(1, self.app["id"], self.run["id"])

    async def test_red_tests_no_publish_and_bounded_repairs(self):
        replies = model_responses()
        limits = self.set_limits(max_repairs=1)
        with patch.object(generation, "chat_completion", new=AsyncMock(
            side_effect=[replies[0]] + [replies[1]] * (limits.max_repairs + 1))) as llm, patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": False, "errors": ["console_error"]})):
            result = await self.generate()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "self_test_failed")
        self.assertEqual(llm.await_count, 3)
        self.assertEqual(self.balance(), 10000)

    async def test_new_budget_can_finish_beyond_old_token_limits(self):
        replies = model_responses()
        for response in replies:
            response["usage"] = {"input_tokens": 100000, "output_tokens": 30000}
        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=replies)), patch(
            "app.micro_research_tools.run_browser_check", new=AsyncMock(return_value={"ok": True, "errors": []})):
            result = await self.generate()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["usage"]["input_tokens"], 200000)
        self.assertEqual(result["usage"]["output_tokens"], 60000)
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
        with patch.object(generation, "chat_completion", new=AsyncMock(return_value=model_responses()[0])):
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
