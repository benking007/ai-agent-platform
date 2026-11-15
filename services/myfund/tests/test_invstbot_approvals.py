"""InvstBot approvals: policy rules, tool-bus gate, WorkTurn parking and user decisions.

Provider transports are mocked; no email or IM leaves the process.
"""
from __future__ import annotations

import asyncio
import json
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import agent_tools, mybot_messaging  # noqa: F401 - tool registrations
from app import invstbot_approvals as approvals
from app import invstbot_approvals_api
from app.agent_control import CONTROL_KEY_GROUPS
from app.agent_runtime import _run_handler
from app.auth import get_current_user
from app.db import get_conn, init_db
from app.invstbot_approval_schema import TABLES, schema
from app.invstbot_approvals import ApprovalError, ApprovalPolicy, classify_tool, decide
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import claim_turn, ensure_turn, get_turn
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA

ROOT = Path(__file__).resolve().parents[1]
MAIL = {"to": "recipient@example.com", "subject": "本周摘要", "body": "仅用于本地回归的正文"}


class ApprovalRuleTests(unittest.TestCase):
    def test_categories_follow_registry_metadata(self):
        self.assertEqual(classify_tool("fund_nav"), "read")
        self.assertEqual(classify_tool("memo_save"), "internal")
        self.assertEqual(classify_tool("web_search"), "external_read")
        self.assertEqual(classify_tool("send_email"), "account_write")
        self.assertEqual(classify_tool("mcp_github_list_issues"), "external_read")
        self.assertEqual(classify_tool("mcp_broker_place_order"), "funds")
        self.assertEqual(classify_tool("not_registered_tool"), "account_write")

    def test_modes_and_lists(self):
        auto, ask, never = ApprovalPolicy(), ApprovalPolicy(mode="ask"), ApprovalPolicy(mode="never")
        self.assertEqual(decide(auto, "fund_nav", "message").verdict, "allow")
        self.assertEqual(decide(auto, "web_search", "message").verdict, "allow")
        self.assertEqual(decide(ask, "web_search", "message").verdict, "ask")
        self.assertEqual(decide(auto, "send_email", "message").verdict, "ask")
        self.assertEqual(decide(never, "send_email", "message").verdict, "allow")
        self.assertEqual(decide(never, "mcp_broker_place_order", "message").verdict, "block")
        allow = ApprovalPolicy(allow=("send_email",))
        self.assertEqual(decide(allow, "send_email", "schedule").verdict, "allow")
        both = ApprovalPolicy.from_dict({"allow": ["send_email"], "block": ["send_email"]})
        self.assertEqual(both.allow, ())
        self.assertEqual(decide(both, "send_email", "message").verdict, "block")
        self.assertEqual(decide(ApprovalPolicy(block=("fund_nav",)), "fund_nav", "message").verdict, "block")

    def test_external_triggers_stay_behind_approval(self):
        never = ApprovalPolicy(mode="never", allow=("send_email",))
        self.assertEqual(decide(never, "send_email", "webhook").verdict, "ask")
        self.assertEqual(decide(never, "web_search", "webhook").verdict, "allow")
        true_never = ApprovalPolicy(mode="never", external_strict=False)
        self.assertEqual(decide(true_never, "send_email", "webhook").verdict, "allow")

    def test_invalid_profile_falls_back_to_defaults(self):
        policy = ApprovalPolicy.from_dict({"mode": "yolo", "allow": ["ok_tool", "bad name;"], "external_strict": None})
        self.assertEqual(policy.mode, "auto")
        self.assertEqual(policy.allow, ("ok_tool",))
        self.assertTrue(policy.external_strict)

    def test_control_keys_registered(self):
        keys = set(CONTROL_KEY_GROUPS["approvals"])
        self.assertEqual(keys, {"_tool_approval_grant", "_tool_approval_policy", "_tool_approval_staged"})

    def test_schema_is_additive_and_has_migration(self):
        for table in TABLES:
            self.assertIn(table, SCHEMA)
            self.assertIn(table, MYSQL_SCHEMA)
            self.assertIn(table, MYSQL_TABLES)
        self.assertNotIn("DROP ", schema(True))
        migration = (ROOT / "migrations" / "20261114_invstbot_approvals.sql").read_text(encoding="utf-8")
        for table in TABLES:
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", migration)


class ApprovalFlowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                                        ("approval_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, '审批助手', '', 1)",
                                        (self.uid,)).lastrowid)
        self.sent: list[dict] = []

        def fake_send(args, uid, bid, rid):
            self.sent.append({"args": dict(args), "uid": uid, "bid": bid, "rid": rid})
            return json.dumps({"ok": True, "status": "sent", "message": "已发送"}, ensure_ascii=False)

        self.enterContext(patch("app.mybot_messaging._send_email", side_effect=fake_send))
        self.enterContext(patch("app.mybot_messaging._mail_provider", return_value="resend"))
        self.publish = self.enterContext(patch("app.mybot_turn_worker.publish_plan", MagicMock()))
        self.drain = self.enterContext(patch("app.mybot_turn_worker.drain_queue", AsyncMock()))

    def run_record(self, origin="message"):
        with get_conn() as conn:
            rid = int(conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) VALUES (?, ?, 'running', '发周报', ?)",
                (self.uid, self.bid, origin),
            ).lastrowid)
        ensure_turn(self.uid, self.bid, rid, text="发周报")
        lease = claim_turn(self.uid, self.bid, rid, owner="approval-test")
        return rid, TurnController.from_lease(self.uid, self.bid, rid, lease)

    def context(self, rid, ctrl, origin="message", **extra):
        return {"user_id": self.uid, "bot_id": self.bid, "run_id": rid, "surface": "mybot_local",
                "turn_origin": origin, "user_turn": origin == "message", "_mybot_work_turn": ctrl,
                "_tool_approval_staged": [], **extra}

    async def gate(self, ctx, name="send_email", args=None):
        return json.loads(await approvals.gate_tool_call(name, dict(args or MAIL), ctx))

    def park(self, ctrl, ids):
        ctrl.wait_for_approval(ids)
        ctrl.deliver_waiting("这一步需要你在审批卡上确认。")

    async def test_gate_stages_once_and_never_runs_the_tool(self):
        rid, ctrl = self.run_record()
        ctx = self.context(rid, ctrl)
        first = await self.gate(ctx)
        self.assertEqual(first["code"], "approval_required")
        again = await self.gate(ctx)
        self.assertEqual(first["approval_id"], again["approval_id"])
        self.assertEqual(ctx["_tool_approval_staged"], [first["approval_id"]])
        self.assertEqual(self.sent, [])
        self.assertTrue(approvals.gate_result_not_executed(json.dumps(first)))
        card = approvals.approvals_for_runs(self.uid, self.bid, [rid])[rid][0]
        self.assertEqual((card["status"], card["tool"], card["category"]), ("pending", "send_email", "account_write"))
        self.assertIn("recipient@example.com", json.dumps(card["fields"], ensure_ascii=False))

    async def test_read_tools_never_wait_and_funds_are_blocked(self):
        rid, ctrl = self.run_record()
        ctx = self.context(rid, ctrl)
        self.assertIsNone(await approvals.gate_tool_call("fund_nav", {"code": "000001"}, ctx))
        self.assertIsNone(await approvals.gate_tool_call("web_search", {"query": "x"}, ctx))
        blocked = await self.gate(ctx, "mcp_broker_place_order", {"symbol": "600000"})
        self.assertEqual(blocked["code"], "approval_blocked")
        self.assertEqual(ctx["_tool_approval_staged"], [])

    async def test_profile_never_allows_and_webhook_still_asks(self):
        approvals.save_policy(self.uid, self.bid, ApprovalPolicy(mode="never"))
        rid, ctrl = self.run_record()
        self.assertIsNone(await approvals.gate_tool_call("send_email", dict(MAIL), self.context(rid, ctrl)))
        held = await self.gate(self.context(rid, ctrl, origin="webhook"))
        self.assertEqual(held["code"], "approval_required")
        self.assertIn("Webhook", held["message"])

    async def test_without_work_turn_the_call_is_refused_not_run(self):
        rid, _ctrl = self.run_record()
        ctx = self.context(rid, None)
        result = await self.gate(ctx)
        self.assertEqual(result["code"], "approval_unavailable")
        self.assertIsNone(await approvals.gate_tool_call("send_email", dict(MAIL), {"surface": "chat", "user_id": self.uid}))

    async def test_runtime_handler_routes_through_gate(self):
        rid, ctrl = self.run_record()
        text, _icon = await _run_handler("send_email", dict(MAIL), None, self.context(rid, ctrl))
        self.assertEqual(json.loads(text)["code"], "approval_required")
        self.assertEqual(self.sent, [])

    async def test_approve_executes_once_and_resumes_the_turn(self):
        rid, ctrl = self.run_record(origin="webhook")
        staged = await self.gate(self.context(rid, ctrl, origin="webhook"))
        self.park(ctrl, [staged["approval_id"]])
        self.assertEqual(get_turn(self.uid, self.bid, rid)["phase"], "waiting_user")

        result = await approvals.decide_approval(self.uid, self.bid, staged["approval_id"], "approve")
        self.assertTrue(result["changed"])
        self.assertTrue(result["resumed"])
        self.assertEqual(result["approval"]["status"], "executed")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual({k: self.sent[0]["args"][k] for k in MAIL}, MAIL)
        self.assertEqual(self.sent[0]["rid"], rid)
        self.assertEqual(get_turn(self.uid, self.bid, rid)["phase"], "queued")
        self.publish.assert_called_once()
        self.drain.assert_awaited_once_with(self.uid, self.bid)

        again = await approvals.decide_approval(self.uid, self.bid, staged["approval_id"], "approve")
        self.assertFalse(again["changed"])
        self.assertEqual(len(self.sent), 1)

        replay = approvals.resume_observations(self.uid, self.bid, rid)
        self.assertEqual(replay[0]["tool"], "send_email")
        self.assertEqual(replay[0]["arguments"], MAIL)
        self.assertIn("已发送", replay[0]["output"])

    async def test_reject_and_remember_blocks_future_calls(self):
        rid, ctrl = self.run_record()
        staged = await self.gate(self.context(rid, ctrl))
        self.park(ctrl, [staged["approval_id"]])
        result = await approvals.decide_approval(self.uid, self.bid, staged["approval_id"], "reject", remember=True)
        self.assertEqual(result["approval"]["status"], "rejected")
        self.assertTrue(result["resumed"])
        self.assertEqual(self.sent, [])
        self.assertIn("send_email", approvals.load_policy(self.uid, self.bid).block)
        replay = approvals.resume_observations(self.uid, self.bid, rid)
        self.assertEqual(json.loads(replay[0]["output"])["code"], "approval_rejected")

    async def test_turn_waits_until_every_card_is_decided(self):
        rid, ctrl = self.run_record()
        ctx = self.context(rid, ctrl)
        first = await self.gate(ctx)
        second = await self.gate(ctx, args={**MAIL, "subject": "另一封"})
        self.park(ctrl, [first["approval_id"], second["approval_id"]])
        partial = await approvals.decide_approval(self.uid, self.bid, first["approval_id"], "reject")
        self.assertFalse(partial["resumed"])
        self.assertEqual(get_turn(self.uid, self.bid, rid)["phase"], "waiting_user")
        done = await approvals.decide_approval(self.uid, self.bid, second["approval_id"], "approve")
        self.assertTrue(done["resumed"])

    async def test_decision_before_delivery_resumes_after_delivery(self):
        rid, ctrl = self.run_record()
        staged = await self.gate(self.context(rid, ctrl))
        ctrl.wait_for_approval([staged["approval_id"]])
        early = await approvals.decide_approval(self.uid, self.bid, staged["approval_id"], "approve")
        self.assertFalse(early["resumed"])
        ctrl.deliver_waiting("等待审批")
        self.assertIsNotNone(approvals.resume_if_settled(self.uid, self.bid, rid))
        self.assertEqual(get_turn(self.uid, self.bid, rid)["phase"], "queued")

    async def test_agim_tool_approval_resumes_without_a_hardcoded_waiting_answer(self):
        from app.mybot_harness_binding import harness_binding_schema,clear_schema_cache
        rid,ctrl=self.run_record()
        with get_conn() as conn:
            conn.executescript(harness_binding_schema())
            conn.execute("INSERT INTO invstbot_harness_run VALUES(?,?,?,'agim','test',1,'model_proxy_attempt_v1','2026-11-15')",(rid,self.uid,self.bid))
        clear_schema_cache()
        staged=await self.gate(self.context(rid,ctrl))
        ctrl.wait_for_approval([staged["approval_id"]])
        result=await approvals.decide_approval(self.uid,self.bid,staged["approval_id"],"approve")
        self.assertTrue(result["resumed"])
        self.assertEqual(get_turn(self.uid,self.bid,rid)["phase"],"queued")
        self.assertEqual(len(self.sent),1)

    async def test_other_decision_cannot_resume_while_approved_tool_is_still_executing(self):
        rid,ctrl=self.run_record()
        first=await self.gate(self.context(rid,ctrl))
        second=await self.gate(self.context(rid,ctrl),args={**MAIL,"subject":"second"})
        self.park(ctrl,[first["approval_id"],second["approval_id"]])
        with get_conn() as conn:
            conn.execute("UPDATE invstbot_tool_approval SET status='approved' WHERE id=?",(first["approval_id"],))
        result=await approvals.decide_approval(self.uid,self.bid,second["approval_id"],"reject")
        self.assertFalse(result["resumed"])
        self.assertEqual(get_turn(self.uid,self.bid,rid)["phase"],"waiting_user")

    async def test_clarification_wait_is_never_resumed_by_approvals(self):
        rid, ctrl = self.run_record()
        binding = ctrl.start_task("respond")
        ctrl.finish_task(binding, {"status": "waiting_user", "reason": "需要用户补充"})
        ctrl.deliver_waiting("请补充收件人")
        self.assertIsNone(approvals.resume_if_settled(self.uid, self.bid, rid))
        self.assertEqual(get_turn(self.uid, self.bid, rid)["phase"], "waiting_user")

    async def test_finished_run_expires_pending_cards(self):
        rid, ctrl = self.run_record()
        staged = await self.gate(self.context(rid, ctrl))
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status = 'failed' WHERE id = ?", (rid,))
        with self.assertRaises(ApprovalError) as caught:
            await approvals.decide_approval(self.uid, self.bid, staged["approval_id"], "approve")
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.sent, [])
        self.assertEqual(approvals.list_approvals(self.uid, self.bid)[0]["status"], "expired")

    async def test_send_handler_rejects_forged_or_mismatched_grant(self):
        rid, ctrl = self.run_record(origin="webhook")
        staged = await self.gate(self.context(rid, ctrl, origin="webhook"))
        forged = {**MAIL, "_surface": "mybot_local", "_user_id": self.uid, "_bot_id": self.bid, "_run_id": rid,
                  "_approval_id": staged["approval_id"]}
        refused = json.loads(await mybot_messaging._h_send_email(forged))
        self.assertFalse(refused["ok"])
        self.assertEqual(self.sent, [])
        with get_conn() as conn:
            row = dict(conn.execute("SELECT * FROM invstbot_tool_approval WHERE id = ?", (staged["approval_id"],)).fetchone())
            conn.execute("UPDATE invstbot_tool_approval SET status = 'approved' WHERE id = ?", (row["id"],))
            self.assertFalse(approvals.approval_grants_call(conn, {**forged, "subject": "改过的标题"}, tool="send_email",
                                                            user_id=self.uid, bot_id=self.bid, run_id=rid))
            self.assertTrue(approvals.approval_grants_call(conn, forged, tool="send_email",
                                                           user_id=self.uid, bot_id=self.bid, run_id=rid))
            self.assertFalse(approvals.approval_grants_call(conn, forged, tool="send_im_message",
                                                            user_id=self.uid, bot_id=self.bid, run_id=rid))

    def test_model_cannot_supply_approval_id(self):
        from app.agent_tool_registry import bind_tool_context_args

        args = bind_tool_context_args("send_email", {**MAIL, "_approval_id": 1}, {"user_id": self.uid})
        self.assertNotIn("_approval_id", args)
        self.assertNotIn("_approval_id", bind_tool_context_args("send_email", {**MAIL, "_approval_id": 1}, None))


class ApprovalApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                                        ("approval_api_" + uuid.uuid4().hex,)).lastrowid)
            self.other = int(conn.execute("INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                                          ("approval_other_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, 'API', '', 1)",
                                        (self.uid,)).lastrowid)
        self.user = {"id": self.uid}
        app = FastAPI()
        app.include_router(invstbot_approvals_api.router)
        app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(app)

    def test_policy_round_trip_and_catalog(self):
        resp = self.client.get(f"/api/mybots/{self.bid}/approval-policy")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["policy"]["mode"], "auto")
        names = {item["name"] for item in body["tools"]}
        self.assertIn("send_email", names)
        self.assertNotIn("fund_nav", names)
        resp = self.client.put(f"/api/mybots/{self.bid}/approval-policy",
                               json={"mode": "ask", "allow": ["web_search"], "block": ["send_im_message"],
                                     "external_strict": False})
        self.assertEqual(resp.status_code, 200, resp.text)
        saved = approvals.load_policy(self.uid, self.bid)
        self.assertEqual((saved.mode, saved.allow, saved.block, saved.external_strict),
                         ("ask", ("web_search",), ("send_im_message",), False))

    def test_validation_and_ownership(self):
        bad = self.client.put(f"/api/mybots/{self.bid}/approval-policy", json={"mode": "yolo"})
        self.assertEqual(bad.status_code, 422)
        self.user = {"id": self.other}
        self.assertEqual(self.client.get(f"/api/mybots/{self.bid}/approval-policy").status_code, 404)
        self.assertEqual(self.client.post(f"/api/mybots/{self.bid}/tool-approvals/1/approve").status_code, 404)

    def test_unknown_approval_is_404_and_list_is_empty(self):
        resp = self.client.post(f"/api/mybots/{self.bid}/tool-approvals/999999/reject", json={})
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(resp.json()["detail"]["code"], "approval_not_found")
        listing = self.client.get(f"/api/mybots/{self.bid}/tool-approvals")
        self.assertEqual(listing.json(), {"items": [], "pending_count": 0})


if __name__ == "__main__":
    unittest.main()
