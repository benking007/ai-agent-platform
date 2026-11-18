"""Cancellation/finalization races with real transactions and a scripted model."""
import asyncio
import json
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import config, micro_research_generation as generation, micro_research_store as store
from app.db import get_conn
from app.micro_research_billing import generation_billing, refund_generation, settle_generation
from app.points import reset_reserved_column_cache
from app.time_semantics import format_utc_storage, utc_now
from tests.micro_p1_fixtures import browser_check, green_report, plan_call


class GenerationAtomicityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True),
                        patch.object(generation, "resolve_mybot_model", return_value=SimpleNamespace(key="mybot_flash")),
                        patch("app.micro_research_validation.browser_preflight", return_value={"ok": True}),
                        patch("app.micro_research_tools.run_business_acceptance", new=AsyncMock(side_effect=browser_check)),
                        patch.object(generation, "gate_generation"),
                        patch("app.micro_research_quality_config.get_micro_research_quality", return_value={"vision_mode": "off"})]
        for item in self.patches:
            item.start()
        reset_reserved_column_cache()
        with get_conn() as conn:
            conn.executescript('''CREATE TABLE user(id INTEGER PRIMARY KEY,enabled INTEGER NOT NULL DEFAULT 1); INSERT INTO user(id) VALUES(1);
              CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER); INSERT INTO mybot VALUES(1,1);
              CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER NOT NULL,total_granted INTEGER NOT NULL,reserved INTEGER NOT NULL,updated_at TEXT);
              INSERT INTO user_point_account VALUES(1,10000,10000,0,'');
              CREATE TABLE user_point_transaction(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,delta INTEGER,type TEXT,model_key TEXT,tokens_input INTEGER,tokens_output INTEGER,points INTEGER,ref_id TEXT,note TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,UNIQUE(user_id,type,ref_id));
              CREATE TABLE model(key TEXT PRIMARY KEY,price_per_1k_input REAL,price_per_1k_output REAL);
              INSERT INTO model VALUES('mybot_flash',0.57,2.30);''')
        self.app = store.create_app(1, "观察", "显示600570行情", 1)
        self.run = store.create_run(1, self.app["id"])
        manifest = {"schema_version": 1, "title": "观察", "summary": "行情", "entry": "index.html", "permissions": ["quote"], "layout": "adaptive"}
        html = '<!doctype html><html><head><title>观察</title></head><body><main><h1>行情</h1></main></body></html>'
        self.package = {"manifest": manifest, "html": html, "fingerprint": "abc"}
        usage = {"input_tokens": 2000, "output_tokens": 2000}
        self.responses = [{"content": "展示 600570 的最新行情。", "usage": {"input_tokens": 300, "output_tokens": 100}},
                          {"content": "", "usage": usage, "tool_calls": [plan_call()]},
                          {"content": "", "usage": usage, "tool_calls": [{"id": str(i), "type": "function", "function": {"name": "invstbot_write_file", "arguments": json.dumps({"path": name, "content": value})}}
                          for i, (name, value) in enumerate((("manifest.json", json.dumps(manifest)), ("index.html", html)))]},
                          {"content": "完成", "usage": usage, "tool_calls": [
                              {"id": f"seal-{index}", "type": "function", "function": {"name": name, "arguments": "{}"}}
                              for index, name in enumerate(("invstbot_test", "invstbot_visual_qa", "invstbot_business_acceptance", "invstbot_micro_candidate"))]}]

    def tearDown(self):
        reset_reserved_column_cache()
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    async def _cancel_at_completion(self):
        entered, release = threading.Event(), threading.Event()
        original = store.complete_run_with_billing

        def blocked_complete(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test release timeout")
            return original(*args, **kwargs)

        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=self.responses)), patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch.object(
                store, "complete_run_with_billing", side_effect=blocked_complete):
            task = asyncio.create_task(generation.generate_app(1, self.app["id"], self.run["id"]))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                task.cancel()
                await asyncio.sleep(0)
                release.set()
                await asyncio.wait_for(task, 5)
            finally:
                release.set()
                if not task.done():
                    await task
        return store.get_run(1, self.app["id"], self.run["id"])

    async def test_cancel_during_successful_settlement_waits_and_does_not_refund(self):
        result = await self._cancel_at_completion()
        self.assertEqual(result["status"], "passed")
        billing = generation_billing(1, self.run["id"])
        self.assertGreater(billing["points"], 0)
        self.assertEqual(billing["refunded_points"], 0)
        self.assertEqual(store.save_run(1, self.app["id"], self.run["id"])["latest_version"], 1)

    async def test_finish_failure_rolls_back_debit_and_leaves_failed_free_draft(self):
        finish = store.finish_run

        def reject_passed(*args, **kwargs):
            if args[3] == "passed":
                raise RuntimeError("simulated write failure after debit")
            return finish(*args, **kwargs)

        with patch.object(generation, "chat_completion", new=AsyncMock(side_effect=self.responses)), patch(
                "app.micro_research_tools.run_browser_check", new=AsyncMock(side_effect=browser_check)), patch.object(
                store, "finish_run", side_effect=reject_passed):
            await generation.generate_app(1, self.app["id"], self.run["id"])
        result = store.get_run(1, self.app["id"], self.run["id"])
        self.assertEqual(result["status"], "failed")
        billing = generation_billing(1, self.run["id"])
        self.assertEqual(billing["points"], 0)
        self.assertEqual(billing["net_points"], 0)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT balance FROM user_point_account WHERE user_id=1").fetchone()[0], 10000)

    async def test_sweeper_with_stale_running_observation_cannot_refund_concurrent_green(self):
        store.claim_run(1, self.app["id"], self.run["id"])
        entered, release = threading.Event(), threading.Event()

        def charge_and_pause():
            result = settle_generation(1, "mybot_flash", self.run["id"], {"input_tokens": 4000, "output_tokens": 4000},
                                       success=True, cache_discount_percent=0)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test release timeout")
            return result

        refund = unittest.mock.Mock(side_effect=lambda: refund_generation(1, self.run["id"]))
        completed = asyncio.create_task(asyncio.to_thread(store.complete_run_with_billing, 1, self.app["id"], self.run["id"],
                                        charge_and_pause, self_test=green_report("abc"), package=self.package))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            failed = asyncio.create_task(asyncio.to_thread(store.fail_run_with_billing, 1, self.app["id"], self.run["id"],
                                         refund, error="generation_interrupted"))
            await asyncio.sleep(0)
            release.set()
            good, recovered = await asyncio.wait_for(asyncio.gather(completed, failed), 5)
        finally:
            release.set()
        self.assertEqual(good["status"], "passed")
        self.assertEqual(recovered["status"], "passed")
        refund.assert_not_called()
        self.assertGreater(generation_billing(1, self.run["id"])["net_points"], 0)

    async def test_failure_fence_prevents_late_worker_charge_and_keeps_private_usage(self):
        store.claim_run(1, self.app["id"], self.run["id"])
        store.update_run(1, self.app["id"], self.run["id"], usage={"input_tokens": 123}, self_test={"test": {"ok": False}})
        failed = store.fail_run_with_billing(1, self.app["id"], self.run["id"],
                    lambda: refund_generation(1, self.run["id"]), error="generation_interrupted")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["usage"]["input_tokens"], 123)
        self.assertFalse(failed["self_test"]["test"]["ok"])
        finalizer = unittest.mock.Mock()
        with self.assertRaises(Exception):
            store.complete_run_with_billing(1, self.app["id"], self.run["id"], finalizer,
                                            self_test={}, package=self.package)
        finalizer.assert_not_called()
        self.assertEqual(generation_billing(1, self.run["id"])["net_points"], 0)

    async def test_user_stop_fences_late_billing_and_metadata_with_real_refund(self):
        store.claim_run(1, self.app["id"], self.run["id"])
        store.update_run(1, self.app["id"], self.run["id"], usage={"input_tokens": 123})
        stopped = store.stop_run(1, self.app["id"], self.run["id"], lambda: refund_generation(1, self.run["id"]))
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(generation_billing(1, self.run["id"])["net_points"], 0)
        charge = unittest.mock.Mock(side_effect=lambda: settle_generation(1, "mybot_flash", self.run["id"],
                                        {"input_tokens": 4000, "output_tokens": 4000}, success=True, cache_discount_percent=0))
        with self.assertRaises(Exception):
            store.complete_run_with_billing(1, self.app["id"], self.run["id"], charge,
                                           self_test=green_report("abc"), package=self.package)
        charge.assert_not_called()
        with self.assertRaises(Exception):
            store.update_run(1, self.app["id"], self.run["id"], usage={"input_tokens": 999})
        unchanged = store.get_run(1, self.app["id"], self.run["id"])
        self.assertEqual(unchanged["usage"], {"input_tokens": 123})

    async def test_successful_settlement_wins_concurrent_user_stop_without_refund(self):
        store.claim_run(1, self.app["id"], self.run["id"])
        entered, release = threading.Event(), threading.Event()

        def charge_and_pause():
            result = settle_generation(1, "mybot_flash", self.run["id"], {"input_tokens": 4000, "output_tokens": 4000},
                                       success=True, cache_discount_percent=0)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test release timeout")
            return result

        refund = unittest.mock.Mock(side_effect=lambda: refund_generation(1, self.run["id"]))
        complete = asyncio.create_task(asyncio.to_thread(store.complete_run_with_billing, 1, self.app["id"], self.run["id"],
                                                       charge_and_pause, self_test=green_report("abc"), package=self.package))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            stopping = asyncio.create_task(asyncio.to_thread(store.stop_run, 1, self.app["id"], self.run["id"], refund))
            await asyncio.sleep(0)
            release.set()
            passed, stopped = await asyncio.wait_for(asyncio.gather(complete, stopping), 5)
        finally:
            release.set()
        self.assertEqual((passed["status"], stopped["status"]), ("passed", "passed"))
        refund.assert_not_called()
        self.assertGreater(generation_billing(1, self.run["id"])["net_points"], 0)

    async def test_sweepers_refund_abandoned_legacy_queue_once_and_release_slot(self):
        uid, app_id, run_id = 1, self.app["id"], self.run["id"]
        now = utc_now()
        with get_conn() as conn:
            # Old queued records used the full worker lease before claim.
            conn.execute("UPDATE micro_research_run SET created_at=?,lease_expires_at=? WHERE id=?",
                         (format_utc_storage(now - timedelta(seconds=121)),
                          format_utc_storage(now + timedelta(minutes=60)), run_id))
        charged = settle_generation(uid, "mybot_flash", run_id, {"input_tokens": 4000, "output_tokens": 4000},
                                    success=True, cache_discount_percent=0)
        self.assertGreater(charged["net_points"], 0)
        with patch.object(store, "utc_now", return_value=now), patch.object(
            generation, "refund_generation", wraps=refund_generation,
        ) as refund:
            await asyncio.gather(generation.recover_expired_generations(), generation.recover_expired_generations())
        refund.assert_called_once_with(uid, run_id)
        failed = store.get_run(uid, app_id, run_id)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["billing"]["refunded_points"], charged["points"])
        self.assertEqual(generation_billing(uid, run_id)["net_points"], 0)
        self.assertFalse(store.claim_run(uid, app_id, run_id))
        self.assertNotEqual(store.create_run(uid, app_id)["id"], run_id)
