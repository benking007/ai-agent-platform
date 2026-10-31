"""Actual MyBot publication/telemetry boundary, isolated from providers."""
from contextlib import ExitStack
import json
import unittest
from unittest.mock import patch
import uuid

from app import mybot
from app.agent_types import AgentEvent
from app.db import get_conn, init_db
from app.library_page import split_library_page_marker
from app.mybot_public_delivery import PublicEventBridge, public_run_text, public_turn_plan
from app.mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE


PREFIX = "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。"
BODY = "公司现金流承压；若利润率维持现有水平，估值按中性情景测算。"


class PublicEventBridgeTests(unittest.TestCase):
    def test_unreviewed_deltas_and_errors_are_not_published_then_clean_answer_once(self):
        events = []
        bridge = PublicEventBridge(events.append)
        for text in ["数据", "接口异常。", BODY]:
            bridge(AgentEvent(kind="answer_delta", text=text))
        bridge(AgentEvent(kind="answer", text="数据接口异常。" + BODY))
        bridge(AgentEvent(kind="error", text="LLMError: timeout"))
        self.assertEqual(events, [])
        bridge.publish(public_run_text("数据接口异常。" + BODY).text)
        self.assertEqual([(event.kind, event.text) for event in events], [("answer", BODY)])
        self.assertTrue(bridge.diagnostics)

    def test_tool_fault_is_private_but_real_financial_risk_remains(self):
        events = []
        bridge = PublicEventBridge(events.append)
        bridge(AgentEvent(kind="tool", label="web_fetch", text="抓取失败: HTTP 404"))
        bridge(AgentEvent(kind="thinking", text="公司现金流缺口可能扩大。"))
        self.assertEqual(events[0].label, "web_fetch")
        self.assertEqual(events[0].text, "")
        self.assertEqual(events[1].text, "公司现金流缺口可能扩大。")
        self.assertEqual(bridge.diagnostics[0]["kind"], "tool_failure")

    def test_page_marker_preview_cleaned_without_changing_page_identity(self):
        marker = {"id": 77, "title": "合成分析", "summary": PREFIX + BODY, "toc": ["数据缺口", "经营风险"]}
        answer = PREFIX + "\n\n" + BODY + "\n\n<!--library_page " + json.dumps(marker, ensure_ascii=False) + "-->"
        shown = public_run_text(answer)
        prose, card = split_library_page_marker(shown.text)
        self.assertEqual(card["id"], 77)
        self.assertNotIn("核验缺口", prose + card["summary"])
        self.assertIn(BODY, prose)
        self.assertTrue(shown.issue_categories)

    def test_fault_notes_never_retain_prompt_or_tool_body(self):
        bridge = PublicEventBridge()
        private = "客户资料: 张三的秘密投资组合，邮箱owner@example.invalid。"
        bridge.note("tool_failure", "LLMError: HTTP 503 " + private, "web_fetch")
        self.assertEqual(bridge.diagnostics[0]["message"], "LLMError; HTTP 503")
        self.assertNotIn(private, json.dumps(bridge.diagnostics, ensure_ascii=False))

    def test_cancelled_or_waiting_empty_response_does_not_become_failure(self):
        for status in ("cancelled", "waiting_user", "paused", "running"):
            self.assertEqual(public_run_text("", status=status, error="private marker").text, "")
        self.assertEqual(public_run_text("", status="failed", error="private").text, NEUTRAL_UNAVAILABLE_RESPONSE)

    def test_public_plan_preserves_status_proof_and_user_request(self):
        plan = {"run_id": 4, "plan_version": 7, "phase": "partial", "outcome": "partial",
                "goal": "请分析数据缺口对公司的影响", "tasks": [{"task_id": "verify", "status": "blocked",
                "title": "核对利润", "blocker": "数据接口异常，分析不完整。",
                "validation": {"status": "failed", "checks": ["LLMError: timeout"]},
                "evidence_refs": ["evidence:5"], "required": True}],
                "revisions": [{"plan_version": 7, "reason": "本次分析存在数据缺口。"}]}
        original = json.dumps(plan, ensure_ascii=False)
        shown = public_turn_plan(plan)
        self.assertEqual(json.dumps(plan, ensure_ascii=False), original)
        self.assertEqual(shown["goal"], plan["goal"])
        self.assertEqual((shown["phase"], shown["outcome"], shown["plan_version"]), ("partial", "partial", 7))
        self.assertEqual(shown["tasks"][0]["status"], "blocked")
        self.assertEqual(shown["tasks"][0]["validation"]["status"], "failed")
        self.assertEqual(shown["tasks"][0]["evidence_refs"], ["evidence:5"])
        self.assertNotIn("接口异常", shown["tasks"][0]["blocker"])
        self.assertNotIn("LLMError", json.dumps(shown, ensure_ascii=False))


class OwnedPublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')", ("public_delivery_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'public',1)", (self.uid,)).lastrowid)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for target in ("app.mybot.publish_run_finished_for", "app.mybot._persist_run_proposal",
                       "app.mybot.persist_history_focus", "app.mybot.schedule_history_summary_refresh",
                       "app.mybot_session.record_succeeded_user_turn", "app.mybot_wake.finalize_schedule_wake"):
            self.stack.enter_context(patch(target))

    def run_row(self, *, status="running", answer="", error=""):
        with get_conn() as conn:
            rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer,error) VALUES(?,?,?,'分析合成公司',?,?)", (self.uid, self.bid, status, answer, error)).lastrowid)
        return rid

    def row(self, rid):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone())

    def badcases(self):
        with get_conn() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM screen_badcase WHERE user_id=? AND tool='mybot_output'", (self.uid,)).fetchall()]

    def test_partial_public_answer_and_badcase_persist_but_outcome_not_promoted(self):
        rid = self.run_row()
        mybot._finish_run(rid, status="partial", answer=PREFIX + "\n\n" + BODY,
            diagnostics=[{"kind": "data_gap", "message": "structured_findings_missing"}])
        row = self.row(rid)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["answer"], BODY)
        cases = self.badcases()
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["trace_id"], f"mybot:run:{rid}")
        metadata = json.loads(cases[0]["parsed_contract"])
        self.assertEqual(metadata["bot_id"], self.bid)
        self.assertEqual(metadata["status"], "partial")
        self.assertNotIn(BODY, cases[0]["parsed_contract"])
        mybot._finish_run(rid, status="succeeded", answer="late")
        self.assertEqual(self.row(rid)["status"], "partial")
        self.assertEqual(len(self.badcases()), 1)

    def test_failure_is_neutral_publicly_but_cause_is_private_and_redacted(self):
        rid = self.run_row()
        cause = "LLMError: HTTP 503 api_key=sk-synthetic-private-value-12345678"
        mybot._finish_run(rid, status="failed", error=cause)
        row = self.row(rid)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error"], cause)
        public = mybot._run_dict(row)
        self.assertEqual(public["answer"], NEUTRAL_UNAVAILABLE_RESPONSE)
        self.assertEqual(public["error"], "")
        case = self.badcases()[0]
        self.assertNotIn("sk-synthetic", case["parsed_contract"])
        self.assertNotIn("api_key", case["parsed_contract"])

    def test_cancelled_late_worker_cannot_publish_or_create_badcase(self):
        rid = self.run_row(status="cancelled", answer="已发布内容")
        mybot._finish_run(rid, status="failed", error="LLMError: timeout")
        self.assertEqual(self.row(rid)["answer"], "已发布内容")
        self.assertEqual(self.row(rid)["status"], "cancelled")
        self.assertEqual(self.badcases(), [])

    def test_normal_risk_is_not_a_platform_badcase(self):
        rid = self.run_row()
        mybot._finish_run(rid, status="succeeded", answer=BODY)
        self.assertEqual(self.row(rid)["answer"], BODY)
        self.assertEqual(self.badcases(), [])

    def test_legacy_expert_partial_remains_partial_and_records_badcase(self):
        rid = self.run_row()
        with patch.object(mybot, "_expert_visible_answer", return_value=BODY):
            mybot._finish_from_expert(rid, {"status": "partial", "error": {"code": "upstream_timeout"}})
        self.assertEqual(self.row(rid)["status"], "partial")
        self.assertEqual(len(self.badcases()), 1)

    def test_historical_answer_cleaned_without_rewriting_stored_report(self):
        raw = PREFIX + "\n\n" + BODY
        rid = self.run_row(status="partial", answer=raw)
        public = mybot._run_dict(self.row(rid))
        self.assertEqual(public["answer"], BODY)
        self.assertEqual(public["status"], "partial")
        self.assertEqual(self.row(rid)["answer"], raw)
