"""Crash recovery preserves committed bytes, protocol and cumulative budgets."""
import copy
import concurrent.futures
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException

from app import config, micro_research_store as store, micro_research_session as sessions
from app.db import get_conn
from app.micro_research_config import MicroResearchLimits
from app.micro_research_tools import MicroWorkspace
from tests.micro_p1_fixtures import green_report


def messages():
    return [{"role": "system", "content": "trusted"}, {"role": "user", "content": "original request"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "call_0", "type": "function",
             "function": {"name": "invstbot_write_file", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_0", "content": "accepted"}]


class CodingSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.now = datetime(2026, 11, 5, tzinfo=timezone.utc)
        self.patches = [patch.object(config, "DB_ENGINE", "sqlite"),
                        patch.object(config, "DB_PATH", str(Path(self.temp.name) / "test.db")),
                        patch.object(config, "MICRO_RESEARCH_DIR", Path(self.temp.name) / "work", create=True),
                        patch.object(sessions, "utc_now", side_effect=lambda: self.now),
                        patch.object(store, "utc_now", side_effect=lambda: self.now),
                        patch("app.time_semantics.utc_now", side_effect=lambda: self.now)]
        for item in self.patches:
            item.start()
        with get_conn() as conn:
            conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY);INSERT INTO user VALUES(1);INSERT INTO user VALUES(2);")
        self.app = store.create_app(1, "观察", "显示600570行情")
        self.run = store.create_run(1, self.app["id"])
        self.claim = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.worker = self.claim["worker"]
        self.workspace = MicroWorkspace(Path(self.claim["workspace"]), run_id=self.run["id"])

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def reserve(self, **changes):
        return store.reserve_model_call(1, self.app["id"], self.run["id"], self.worker,
                                        {"input_estimate": 100, "max_output_tokens": 1000, "kind": "coding",
                                         "model_key": "model-fixed", **changes})

    def checkpoint(self, **changes):
        return store.checkpoint_coding_session(1, self.app["id"], self.run["id"], self.worker,
                                               state={"schema_version": 1, "messages": messages(),
                                                      "workspace_state": {"edit_plan": {"diagnosis": "known plan"}},
                                                      "repairs": 2, **changes}, workspace=self.workspace)

    def test_takeover_restores_committed_files_and_complete_protocol_in_new_epoch(self):
        self.workspace._write("index.html", "committed")
        saved = self.checkpoint()
        self.workspace._write("index.html", "uncommitted later write")
        self.assertIsNone(store.claim_coding_session(1, self.app["id"], self.run["id"]))
        self.now += timedelta(seconds=61)
        resumed = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["deadline"], self.claim["deadline"])
        self.assertLess(resumed["remaining_seconds"], self.claim["remaining_seconds"])
        self.assertNotEqual(resumed["workspace"], self.claim["workspace"])
        self.assertEqual(Path(resumed["workspace"], "index.html").read_text(), "committed")
        self.assertEqual(resumed["state"]["messages"], messages())
        self.assertEqual(resumed["revision"], saved["revision"])
        self.assertEqual(resumed["state"]["repairs"], 2)
        self.workspace._write("index.html", "late old worker")
        self.assertEqual(Path(resumed["workspace"], "index.html").read_text(), "committed")
        self.assertFalse(store.coding_session_is_active(1, self.app["id"], self.run["id"], self.worker))
        with self.assertRaises(HTTPException):
            store.update_run(1, self.app["id"], self.run["id"], worker=self.worker, usage={})
        with self.assertRaises(HTTPException):
            self.checkpoint()
        with self.assertRaises(HTTPException):
            store.append_audit(1, self.app["id"], self.run["id"], "old-worker", {}, worker=self.worker)
        no_refund = Mock()
        unchanged = store.fail_run_with_billing(1, self.app["id"], self.run["id"], no_refund, error="old worker", worker=self.worker)
        self.assertEqual(unchanged["status"], "running")
        no_refund.assert_not_called()

    def test_unknown_inflight_cost_remains_reserved_and_counters_never_reset(self):
        first = self.reserve()
        done = store.complete_model_call(1, self.app["id"], self.run["id"], self.worker, first["call_index"],
                                         {"input_tokens": 100, "output_tokens": 50, "cached_input_tokens": 10})
        store.update_run(1, self.app["id"], self.run["id"], worker=self.worker, usage={"input_tokens": 0})
        self.assertEqual(store.get_run(1, self.app["id"], self.run["id"])["usage"], done["usage"])
        # An older checkpoint cannot reset the independently committed ledger.
        self.checkpoint(usage={"input_tokens": 0}, calls_used=0)
        second = self.reserve()
        self.now += timedelta(seconds=61)
        resumed = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.assertEqual(resumed["state"]["usage"], done["usage"])
        self.assertEqual(resumed["state"]["calls_used"], 2)
        self.assertEqual(resumed["reserved"], {"input_tokens": 100, "output_tokens": 1000})
        self.assertIsNone(resumed["state"]["inflight"])
        self.assertEqual(resumed["state"]["unknown_reservations"][0]["call_index"], second["call_index"])
        self.assertEqual(store.get_run(1, self.app["id"], self.run["id"])["usage"], done["usage"])
        with self.assertRaises(HTTPException):
            store.complete_model_call(1, self.app["id"], self.run["id"], self.worker, second["call_index"],
                                      {"input_tokens": 10, "output_tokens": 20})

    def test_heartbeat_and_deadline_do_not_revive_a_stopped_or_expired_run(self):
        self.now += timedelta(seconds=30)
        self.assertTrue(store.heartbeat_coding_session(1, self.app["id"], self.run["id"], self.worker))
        self.assertFalse(store.coding_session_is_active(2, self.app["id"], self.run["id"], self.worker))
        self.assertFalse(store.coding_session_is_active(1, self.app["id"], self.run["id"], {"token": "wrong", "epoch": 1}))
        stopped = store.stop_run(1, self.app["id"], self.run["id"], lambda: {"status": "refunded"})
        self.assertEqual(stopped["status"], "stopped")
        self.now += timedelta(seconds=61)
        self.assertIsNone(store.claim_coding_session(1, self.app["id"], self.run["id"]))
        self.assertFalse(store.heartbeat_coding_session(1, self.app["id"], self.run["id"], self.worker))
        no_charge = Mock()
        with self.assertRaises(HTTPException):
            store.complete_run_with_billing(1, self.app["id"], self.run["id"], no_charge,
                                           self_test={}, package={}, usage={}, worker=self.worker)
        no_charge.assert_not_called()

    def test_checkpoint_protocol_capacity_and_no_green_evidence(self):
        repeated = messages() + messages()[2:]
        self.checkpoint(messages=repeated)
        for invalid in (messages()[:-1], [{"role": "tool", "tool_call_id": "missing", "content": "x"}],
                        [{"role": "user", "content": [{"type": "image_url", "image_url": "data:image/png;base64,a"}]}]):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    self.checkpoint(messages=invalid)
        with self.assertRaises(ValueError):
            self.checkpoint(self_test={"status": "passed"})
        with self.assertRaises(ValueError):
            self.checkpoint(messages=[{"role": "user", "content": "x" * sessions.MAX_STATE_BYTES}])

    def test_model_budget_is_authoritative_even_after_unknown_response(self):
        limits = MicroResearchLimits(max_calls=1)
        with patch.object(store, "run_limits", return_value=limits):
            reserved = self.reserve()
            done = store.complete_model_call(1, self.app["id"], self.run["id"], self.worker, reserved["call_index"], None)
            self.assertEqual(done["usage"], {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0})
            self.assertEqual(done["reserved"]["output_tokens"], 1000)
            with self.assertRaises(ValueError):
                self.reserve()

    def test_shutdown_release_preserves_inflight_and_resumes_same_run(self):
        self.workspace._write("index.html", "checkpointed")
        self.checkpoint()
        self.reserve()
        self.assertTrue(store.release_coding_session(1, self.app["id"], self.run["id"], self.worker))
        self.assertTrue(store.coding_session_resumable(1, self.app["id"], self.run["id"]))
        resumed = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.assertEqual(resumed["run"]["id"], self.run["id"])
        self.assertEqual(resumed["state"]["calls_used"], 1)
        self.assertEqual(resumed["reserved"]["output_tokens"], 1000)
        self.assertEqual(Path(resumed["workspace"], "index.html").read_text(), "checkpointed")
        self.assertEqual(store.get_run(1, self.app["id"], self.run["id"])["recovery"]["attempt"], 2)
        self.assertFalse(store.release_coding_session(1, self.app["id"], self.run["id"], self.worker))

    def test_partial_usage_is_retained_and_only_unreported_allowance_reserved(self):
        reserved = self.reserve()
        done = store.complete_model_call(1, self.app["id"], self.run["id"], self.worker, reserved["call_index"],
                                         {"input_tokens": 300, "output_tokens": 0, "cached_input_tokens": 100})
        self.assertEqual(done["usage"], {"input_tokens": 300, "output_tokens": 0, "cached_input_tokens": 100})
        self.assertEqual(done["reserved"], {"input_tokens": 0, "output_tokens": 1000})
        self.checkpoint()
        self.now += timedelta(seconds=61)
        resumed = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.assertEqual(resumed["state"]["usage"], done["usage"])
        self.assertEqual(resumed["reserved"], done["reserved"])

    def test_session_cannot_bypass_fences_and_same_run_only_settles_once(self):
        manifest = '{"schema_version":1,"title":"观察","summary":"行情","entry":"index.html","layout":"adaptive","permissions":["quote"]}'
        self.workspace._write("manifest.json", manifest)
        self.workspace._write("index.html", "<!doctype html><html><head><title>观察</title></head><body><h1>行情</h1></body></html>")
        package = self.workspace.read_package()
        reserved = self.reserve()
        done = store.complete_model_call(1, self.app["id"], self.run["id"], self.worker, reserved["call_index"],
                                         {"input_tokens": 100, "output_tokens": 50, "cached_input_tokens": 0})
        charge = Mock(return_value={"status": "charged", "points": 5})
        with self.assertRaises(HTTPException):
            store.complete_run_with_billing(1, self.app["id"], self.run["id"], charge,
                                           self_test=green_report(package["fingerprint"]), package=package, usage=done["usage"])
        charge.assert_not_called()
        result = store.complete_run_with_billing(1, self.app["id"], self.run["id"], charge, worker=self.worker,
                                                self_test=green_report(package["fingerprint"]), package=package, usage=done["usage"])
        self.assertEqual(result["status"], "passed")
        charge.assert_called_once_with()
        self.now += timedelta(seconds=61)
        self.assertIsNone(store.claim_coding_session(1, self.app["id"], self.run["id"]))
        with self.assertRaises(HTTPException):
            store.complete_run_with_billing(1, self.app["id"], self.run["id"], charge, worker=self.worker,
                                           self_test=green_report(package["fingerprint"]), package=package, usage=done["usage"])
        charge.assert_called_once_with()

    def test_worker_expiry_is_resumable_but_hard_deadline_is_not(self):
        self.checkpoint()
        self.now += timedelta(seconds=61)
        self.assertTrue(store.coding_session_resumable(1, self.app["id"], self.run["id"]))
        self.assertEqual(store.recoverable_coding_sessions()[0]["run_id"], self.run["id"])
        refund = Mock(return_value={"status": "refunded"})
        result = store.fail_run_with_billing(1, self.app["id"], self.run["id"], refund, error="interrupted", only_if_expired=True)
        self.assertEqual(result["status"], "running")
        refund.assert_not_called()
        self.now += timedelta(hours=2)
        self.assertFalse(store.coding_session_resumable(1, self.app["id"], self.run["id"]))
        self.assertIsNone(store.claim_coding_session(1, self.app["id"], self.run["id"]))
        result = store.fail_run_with_billing(1, self.app["id"], self.run["id"], refund, error="interrupted", only_if_expired=True)
        self.assertEqual(result["status"], "failed")
        refund.assert_called_once_with()

    def test_two_instances_only_claim_one_successor_epoch(self):
        self.checkpoint()
        self.now += timedelta(seconds=61)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda _: store.claim_coding_session(1, self.app["id"], self.run["id"]), range(2)))
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        self.assertEqual(next(claim for claim in claims if claim)["worker"]["epoch"], 2)

    def test_current_epoch_can_fail_at_deadline_but_stale_epoch_cannot(self):
        self.now += timedelta(hours=2)
        refund = Mock(return_value={"status": "refunded"})
        failed = store.fail_run_with_billing(1, self.app["id"], self.run["id"], refund,
                                            error="generation_timeout", worker=self.worker)
        self.assertEqual((failed["status"], failed["error"]), ("failed", "generation_timeout"))
        refund.assert_called_once_with()
        with get_conn() as conn:
            row = conn.execute("SELECT state,files,worker_token FROM micro_research_session WHERE run_id=?", (self.run["id"],)).fetchone()
        import json
        self.assertEqual(json.loads(row["files"]), {})
        self.assertNotIn("messages", json.loads(row["state"]))
        self.assertIsNone(row["worker_token"])

    def test_repeated_takeovers_keep_only_current_and_previous_workspace(self):
        self.checkpoint()
        first = Path(self.claim["workspace"])
        self.now += timedelta(seconds=61)
        second = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.now += timedelta(seconds=61)
        third = store.claim_coding_session(1, self.app["id"], self.run["id"])
        self.assertFalse(first.exists())
        self.assertTrue(Path(second["workspace"]).exists())
        self.assertTrue(Path(third["workspace"]).exists())
        self.assertEqual(len(list(first.parent.iterdir())), 2)

    def test_resume_api_requires_owner_and_a_released_checkpoint(self):
        from fastapi import FastAPI, Header
        from fastapi.testclient import TestClient
        from app import micro_research as api
        from app.auth import get_current_user
        app = FastAPI()
        app.include_router(api.router)

        def owner(x_user: int | None = Header(default=None)):
            if x_user is None:
                raise HTTPException(401)
            return {"id": x_user}

        app.dependency_overrides[get_current_user] = owner
        path = f"/api/mybot/micro-apps/{self.app['id']}/runs/{self.run['id']}/resume"
        spawned = []

        def capture(coro, *, name):
            spawned.append(name)
            coro.close()

        with TestClient(app) as client, patch("app.background_tasks.spawn_background_task", side_effect=capture):
            self.assertEqual(client.post(path).status_code, 401)
            self.assertEqual(client.post(path, headers={"X-User": "2"}).status_code, 404)
            self.assertEqual(client.post(path, headers={"X-User": "1"}).status_code, 409)
            self.checkpoint()
            self.reserve()
            store.release_coding_session(1, self.app["id"], self.run["id"], self.worker)
            response = client.post(path, headers={"X-User": "1"})
            self.assertEqual(response.status_code, 202, response.text)
            run = response.json()["run"]
            self.assertEqual(run["id"], self.run["id"])
            self.assertEqual(run["recovery"]["unknown_calls"], 1)
            self.assertNotIn("workspace", response.text)
            self.assertNotIn(self.worker["token"], response.text)
            self.assertNotIn("messages", response.text)
            self.assertEqual(spawned, [f"micro-research-resume:{self.run['id']}"])

    def test_obligation_checkpoint_survives_a_new_worker(self):
        from app.micro_research_recovery import ObligationLedger, obligation_identity
        gaps = [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]
        ledger = ObligationLedger()
        ledger.begin_turn()
        ledger.observe(obligation_identity(slot="acceptance", fingerprint="page-a", unverified=gaps))
        ledger.note_seal_failure(["acceptance"])
        self.checkpoint(obligation=ledger.export(), repairs=ledger.acceptance_repairs, policy_repairs=ledger.policy_repairs)
        self.now += timedelta(seconds=61)
        resumed = store.claim_coding_session(1, self.app["id"], self.run["id"])
        restored = ObligationLedger(resumed["state"]["obligation"])
        self.assertEqual(restored.acceptance_repairs, 1)
        self.assertEqual(restored.policy_repairs, 0)
        restored.begin_turn()
        restored.observe(obligation_identity(slot="tool", tool="invstbot_edit_file", error="edit_failed"))
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            restored.observe(obligation_identity(slot="acceptance", fingerprint="page-b", unverified=gaps))

    def test_quality_failure_seeds_the_next_run_and_cannot_be_saved_or_published(self):
        from test_micro_research_generation import HTML, MANIFEST
        store.stop_run(1, self.app["id"], self.run["id"], lambda: {"status": "refunded"})
        for code in ("self_test_failed", "generation_no_progress"):
            app = store.create_app(1, "失败基线", "显示600570行情")
            run = store.create_run(1, app["id"])
            claim = store.claim_coding_session(1, app["id"], run["id"])
            workspace = MicroWorkspace(Path(claim["workspace"]), run_id=run["id"])
            workspace._write("index.html", HTML)
            workspace._write("manifest.json", json.dumps(MANIFEST, ensure_ascii=False))
            store.checkpoint_coding_session(1, app["id"], run["id"], claim["worker"],
                                            state={"schema_version": 1, "messages": messages(), "workspace_state": {}},
                                            workspace=workspace)
            report = {"status": "failed", "business_acceptance": {
                "ok": False, "status": "unverified", "errors": [],
                "unverified": [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]}}
            failed = store.fail_run_with_billing(1, app["id"], run["id"], lambda: {"status": "refunded", "points": 0},
                                                 error=code, self_test=report, worker=claim["worker"])
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["error"], code)
            self.assertFalse(failed["self_test"]["continuation"]["passed"])
            self.assertEqual(failed["self_test"]["continuation"]["gaps"][0]["id"], "price_slow")
            with self.assertRaises(HTTPException):
                store.save_run(1, app["id"], run["id"])
            with self.assertRaises(HTTPException):
                store.publish_version(1, app["id"], 1)
            with get_conn() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM micro_research_candidate WHERE app_id=?",
                                              (app["id"],)).fetchone()[0], 0)
            nxt = store.create_run(1, app["id"], instruction="补上慢请求的初始加载断言", base_run_id=run["id"])
            self.assertEqual(nxt["status"], "queued")
            self.assertTrue(nxt["progress"][0]["failure_baseline"])
            self.assertEqual(nxt["progress"][0]["gaps"][0]["id"], "price_slow")
            self.assertIn("公开行情", (Path(nxt["workspace"]) / "index.html").read_text())

    def _fail_from_disk(self, title, prompt, code, *, html, manifest, checkpoint_first=False):
        app = store.create_app(1, title, prompt)
        run = store.create_run(1, app["id"])
        claim = store.claim_coding_session(1, app["id"], run["id"])
        workspace = MicroWorkspace(Path(claim["workspace"]), run_id=run["id"])
        if checkpoint_first:
            store.checkpoint_coding_session(1, app["id"], run["id"], claim["worker"],
                                            state={"schema_version": 1, "messages": messages(), "workspace_state": {}},
                                            workspace=workspace)
        if manifest is not None:
            workspace._write("manifest.json", json.dumps(manifest, ensure_ascii=False))
        if html is not None:
            workspace._write("index.html", html)
        failed = store.fail_run_with_billing(1, app["id"], run["id"], lambda: {"status": "refunded", "points": 0},
                                             error=code, self_test={"status": "failed", "business_acceptance": {
                                                 "ok": False, "unverified": [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]}},
                                             worker=claim["worker"])
        return app, failed

    def test_uncheckpointed_disk_package_reloads_on_the_same_prompt(self):
        from test_micro_research_generation import HTML, MANIFEST
        store.stop_run(1, self.app["id"], self.run["id"], lambda: {"status": "refunded"})
        for code in ("self_test_failed", "generation_no_progress"):
            app, failed = self._fail_from_disk("未落盘草稿", "显示600570行情", code, html=HTML, manifest=MANIFEST, checkpoint_first=True)
            self.assertEqual(failed["self_test"]["continuation"]["kind"], "failure_baseline")
            self.assertFalse(failed["self_test"]["continuation"]["passed"])
            with self.assertRaises(HTTPException):
                store.save_run(1, app["id"], failed["id"])
            with self.assertRaises(HTTPException):
                store.publish_version(1, app["id"], 1)
            same = store.create_run(1, app["id"], "显示600570行情")
            self.assertEqual(same["progress"][0]["message"], "准备继续修改")
            self.assertTrue(same["progress"][0]["failure_baseline"])
            self.assertIn("公开行情", (Path(same["workspace"]) / "index.html").read_text())
            self.assertEqual(store.get_app(1, app["id"])["prompt"], "显示600570行情")
            store.stop_run(1, app["id"], same["id"], lambda: {"status": "refunded"})

    def test_different_sentence_edits_the_draft_and_restart_starts_empty(self):
        from test_micro_research_generation import HTML, MANIFEST
        store.stop_run(1, self.app["id"], self.run["id"], lambda: {"status": "refunded"})
        edited_app, _failed = self._fail_from_disk("换一句", "显示600570行情", "self_test_failed", html=HTML, manifest=MANIFEST, checkpoint_first=True)
        edited = store.create_run(1, edited_app["id"], "改成显示市盈率")
        self.assertEqual(edited["progress"][0]["message"], "准备继续修改")
        self.assertEqual(edited["prompt"], "改成显示市盈率")
        self.assertEqual(store.get_app(1, edited_app["id"])["prompt"], "显示600570行情")
        self.assertIn("公开行情", (Path(edited["workspace"]) / "index.html").read_text())
        store.stop_run(1, edited_app["id"], edited["id"], lambda: {"status": "refunded"})
        restart_app, _failed = self._fail_from_disk("重新生成", "显示600570行情", "self_test_failed", html=HTML, manifest=MANIFEST, checkpoint_first=True)
        fresh = store.create_run(1, restart_app["id"], "显示600570行情", restart=True)
        self.assertEqual(fresh["progress"][0]["message"], "准备生成")
        self.assertNotIn("mode", fresh["progress"][0])
        self.assertEqual(list(Path(fresh["workspace"]).iterdir()), [])
        with self.assertRaises(HTTPException) as blocked:
            store.create_run(1, restart_app["id"], instruction="继续", restart=True)
        self.assertEqual(blocked.exception.status_code, 422)

    def test_partial_or_invalid_package_does_not_invent_a_draft(self):
        from test_micro_research_generation import HTML, MANIFEST
        store.stop_run(1, self.app["id"], self.run["id"], lambda: {"status": "refunded"})
        half_app, half_failed = self._fail_from_disk("半包", "只要一半", "self_test_failed", html=HTML, manifest=None, checkpoint_first=True)
        self.assertNotIn("continuation", half_failed["self_test"])
        empty = store.create_run(1, half_app["id"], "只要一半")
        self.assertEqual(empty["progress"][0]["message"], "准备生成")
        store.stop_run(1, half_app["id"], empty["id"], lambda: {"status": "refunded"})
        broken_app, broken_failed = self._fail_from_disk("坏包", "坏页面", "generation_no_progress", html="<html></html>", manifest=MANIFEST, checkpoint_first=True)
        self.assertNotIn("continuation", broken_failed["self_test"])
