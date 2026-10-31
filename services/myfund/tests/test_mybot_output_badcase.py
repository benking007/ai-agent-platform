"""Private output telemetry uses the existing platform table, without I/O."""
from __future__ import annotations

import concurrent.futures
import json
import os
import unittest
import uuid
from unittest.mock import patch

from app import mybot_output_badcase as output
from app.db import get_conn, init_db
from app.screen_badcase_store import list_screen_badcases


class OutputBadcaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        disabled = patch.dict(os.environ, {"MYFUND_BADCASE_DISABLE_WRITE": "0"})
        disabled.start(); self.addCleanup(disabled.stop)
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                                       ("output_case_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'test',1)",
                                       (self.uid,)).lastrowid)
        self.addCleanup(self.remove_test_rows)

    def remove_test_rows(self):
        # Some cases intentionally create queued/running fixtures. Do not leave
        # them visible to the shared offline runner's later global sweep tests.
        with get_conn() as conn:
            conn.execute("DELETE FROM screen_badcase WHERE user_id=?", (self.uid,))
            conn.execute("DELETE FROM mybot_run WHERE user_id=? AND bot_id=?", (self.uid, self.bid))
            conn.execute("DELETE FROM mybot WHERE id=? AND user_id=?", (self.bid, self.uid))
            conn.execute("DELETE FROM user WHERE id=?", (self.uid,))

    def run_row(self, status="partial", scheduled_task=None):
        with get_conn() as conn:
            return int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,schedule_task_id) VALUES(?,?,?,?,?)",
                                    (self.uid, self.bid, status, "DO NOT STORE PRIVATE QUERY", scheduled_task)).lastrowid)

    def record(self, rid, **kwargs):
        return output.record_mybot_output_badcase(user_id=self.uid, bot_id=self.bid, run_id=rid, **kwargs)

    def row(self, badcase_id):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM screen_badcase WHERE id=?", (badcase_id,)).fetchone())

    def test_records_actual_run_and_existing_closed_enums_with_admin_visibility(self):
        rid = self.run_row()
        bid = self.record(rid, diagnostics=[{"kind": "evidence_gap", "message": "核验缺口", "tool": "fin_data_query"}],
                          finish_reason="mybot_research_partial", status="partial")
        self.assertIsInstance(bid, int)
        row = self.row(bid)
        self.assertEqual(row["trace_id"], f"mybot:run:{rid}")
        self.assertEqual(row["call_id"], f"mybot-output-v1:{rid}")
        self.assertEqual(row["stage"], "executor_route")
        self.assertEqual(row["fail_code"], "semantic_mismatch")
        self.assertEqual(row["fail_category"], "semantic_mismatch")
        self.assertEqual(row["tool"], "mybot_output")
        self.assertEqual(row["user_id"], self.uid)
        self.assertIsNone(row["upstream_response"])
        meta = json.loads(row["parsed_contract"])
        self.assertEqual(meta["run_id"], rid)
        self.assertEqual(meta["bot_id"], self.bid)
        self.assertEqual(meta["status"], "partial")
        self.assertEqual(meta["finish_reason"], "mybot_research_partial")
        self.assertNotIn("PRIVATE QUERY", json.dumps(row))
        self.assertIn(bid, [item["id"] for item in list_screen_badcases(tool="mybot_output")["items"]])

    def test_dedup_persists_after_in_memory_store_dedup_expires(self):
        rid = self.run_row()
        self.assertIsNotNone(self.record(rid, status="partial"))
        with patch("app.screen_badcase_store._is_duplicate_badcase_event", return_value=False):
            self.assertIsNone(self.record(rid, diagnostics="接口异常 HTTP 404", status="failed"))
        with get_conn() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM screen_badcase WHERE trace_id=?",
                                 (f"mybot:run:{rid}",)).fetchone()["n"]
        self.assertEqual(count, 1)

    def test_concurrent_retries_insert_once(self):
        rid = self.run_row()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            result = list(executor.map(lambda _: self.record(rid, status="partial"), range(8)))
        self.assertEqual(sum(value is not None for value in result), 1)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM screen_badcase WHERE trace_id=?",
                                          (f"mybot:run:{rid}",)).fetchone()["n"], 1)

    def test_recovered_success_with_diagnostics_is_recorded(self):
        rid = self.run_row("succeeded")
        bid = self.record(rid, diagnostics=[{"kind": "provider_error", "message": "HTTP 429"}], status="succeeded")
        self.assertEqual(self.row(bid)["fail_code"], "upstream_http_error")
        self.assertEqual(json.loads(self.row(bid)["parsed_contract"])["status"], "succeeded")

    def test_timeout_budget_and_incomplete_map_to_valid_existing_codes(self):
        for diagnostic, expected in (({"kind": "wall_timeout"}, "upstream_timeout"),
                                     ({"kind": "platform_timeout"}, "upstream_timeout"),
                                     ({"kind": "platform_configuration"}, "policy_blocked"),
                                     ({"kind": "input_budget"}, "policy_blocked"),
                                     ({"kind": "structured_findings_missing"}, "semantic_mismatch"),
                                     ({"kind": "tool_failure"}, "tool_exception")):
            with self.subTest(diagnostic=diagnostic):
                rid = self.run_row()
                self.assertEqual(self.row(self.record(rid, diagnostics=[diagnostic]))["fail_code"], expected)

    def test_no_private_arbitrary_payload_or_secret_in_saved_diagnostics(self):
        rid = self.run_row()
        secret = "sk-fake1234567890abcdefghijk"
        oauth = "oauth_access_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        message = (f"接口异常 HTTP 401 Authorization: Bearer {oauth}\n"
                   f"api_key={secret}; password='secret pass'; https://user:pw@example.com/private/owner-secret?token=hidden#x "
                   "owner@example.com Cookie: session=private-cookie; other=private-cookie-two")
        bid = self.record(rid, diagnostics=[{"kind": "api_error", "message": message, "tool": "fin_data_query",
                                            "body": "PRIVATE TOOL BODY", "context": {"private": "PRIVATE CONTEXT"},
                                            "api_key": secret}], finish_reason=secret)
        raw = json.dumps(self.row(bid), ensure_ascii=False)
        for private in (secret, oauth, "secret pass", "user:pw", "owner-secret", "token=hidden", "owner@example.com",
                        "private-cookie", "PRIVATE TOOL BODY", "PRIVATE CONTEXT"):
            self.assertNotIn(private, raw)
        self.assertNotIn("finish_reason", json.loads(self.row(bid)["parsed_contract"]))

    def test_diagnostics_are_bounded_and_deduplicated(self):
        rid = self.run_row()
        repeated = {"kind": "data_gap", "message": "数据缺口" + "a" * 10000}
        diagnostics = [repeated, repeated] + [{"kind": "api_error", "message": "接口异常 HTTP " + str(400 + n)} for n in range(40)]
        meta = json.loads(self.row(self.record(rid, diagnostics=diagnostics))["parsed_contract"])
        self.assertEqual(len(meta["diagnostics"]), 8)
        self.assertTrue(all(len(item.get("message", "")) <= 240 for item in meta["diagnostics"]))
        self.assertLess(len(json.dumps(meta)), 4500)

    def test_even_direct_future_callers_cannot_persist_prompt_or_tool_body(self):
        rid = self.run_row()
        private = "客户张三的私有投资组合为贵州茅台100股，委托说明仅内部可见"
        bid = self.record(rid, diagnostics=[{"kind": "tool_failure", "message": "LLMError HTTP 503 " + private}])
        meta = json.loads(self.row(bid)["parsed_contract"])
        self.assertNotIn(private, json.dumps(meta, ensure_ascii=False))
        self.assertEqual(meta["diagnostics"][0]["message"], "LLMError; HTTP 503")

    def test_different_raw_bodies_with_same_fault_marker_are_deduplicated(self):
        rid = self.run_row()
        cases = [{"kind": "tool_failure", "tool": "web_fetch", "message": f"LLMError HTTP 503 private body {n}"}
                 for n in range(20)]
        meta = json.loads(self.row(self.record(rid, diagnostics=cases))["parsed_contract"])
        self.assertEqual(meta["diagnostics"], [{"kind": "interface_error", "tool": "web_fetch", "message": "LLMError; HTTP 503"}])

    def test_no_normal_market_risk_or_uncertainty_badcase(self):
        rid = self.run_row("succeeded")
        for diagnostic in ("估值存在不确定性，投资需要控制风险。", {"kind": "market_risk", "message": "证据不足以证明股价会上涨"},
                           {"kind": "valuation_uncertainty", "message": "盈利增速不确定"},
                           {"kind": "financial_risk", "message": "公司公告的数据缺口可能提示财报风险"}):
            self.assertIsNone(self.record(rid, diagnostics=[diagnostic], status="succeeded"))

    def test_ownership_terminal_state_and_task_are_authoritative(self):
        for status in ("running", "queued", "cancelled", "paused", "waiting_user"):
            self.assertIsNone(self.record(self.run_row(status), diagnostics="数据缺口", status="partial"))
        rid = self.run_row()
        for uid, bid, run in ((self.uid + 10000, self.bid, rid), (self.uid, self.bid + 10000, rid),
                              (self.uid, self.bid, rid + 10000)):
            self.assertIsNone(output.record_mybot_output_badcase(user_id=uid, bot_id=bid, run_id=run, status="failed"))
        unscoped = self.row(self.record(rid, status="partial", task_id=987654))
        self.assertEqual(unscoped["surface"], "chat")
        self.assertIsNone(unscoped["task_id"])
        scheduled = self.row(self.record(self.run_row(scheduled_task=123456), status="partial", task_id=987654))
        self.assertEqual(scheduled["surface"], "automation")
        self.assertEqual(scheduled["task_id"], 123456)

    def test_noop_on_clean_success_or_disabled_telemetry_without_database_work(self):
        with patch.object(output, "transaction_scope", side_effect=AssertionError("no DB")):
            self.assertIsNone(self.record(123, diagnostics=[], finish_reason="stop", status="succeeded"))
            with patch.dict(os.environ, {"MYFUND_BADCASE_DISABLE_WRITE": "1"}):
                self.assertIsNone(self.record(123, diagnostics="接口异常", status="failed"))

    def test_telemetry_failure_never_changes_analysis_result(self):
        with patch.object(output, "transaction_scope", side_effect=RuntimeError("telemetry unavailable")):
            self.assertIsNone(self.record(123, status="partial"))


if __name__ == "__main__":
    unittest.main()
