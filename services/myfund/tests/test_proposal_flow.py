# -*- coding: utf-8 -*-
"""提案闭环单测：解析 / 落库 / 审批状态机 / 门禁放行「未设定」。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "1"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from unittest.mock import patch  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from app.chat import (  # noqa: E402
    check_input_gate,
    extract_ask_user,
    extract_proposal,
    persist_proposal_from_answer,
    strip_ask_user_json,
    strip_display_json,
    strip_proposal_json,
)
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402

SAMPLE_PROPOSAL = (
    "已对照现有自动化，没有重复任务。\n"
    "提案：Apple 下一次财报事件监控。每 30 分钟检查，无变化静默，"
    "每周五 18:00 回执。\n"
    '{"proposal":{"name":"Apple 下一次财报事件监控",'
    '"task_type":"W1_WATCH_TIME","schedule_type":"interval",'
    '"schedule_value":"30m","description":"每 30 分钟检查、无变化静默、每周五 18:00 回执",'
    '"symbols":["AAPL"],"timezone":"Asia/Shanghai"}}'
)


class ProposalParseTests(unittest.TestCase):
    def test_extract_last_proposal_block(self):
        parsed = extract_proposal(SAMPLE_PROPOSAL)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["name"], "Apple 下一次财报事件监控")
        self.assertEqual(parsed["task_type"], "W1_WATCH_TIME")
        self.assertEqual(parsed["schedule_type"], "interval")
        self.assertEqual(parsed["schedule_value"], "30m")
        self.assertEqual(parsed["symbols"], ["AAPL"])
        self.assertEqual(parsed["timezone"], "Asia/Shanghai")

    def test_normal_answer_has_no_proposal(self):
        self.assertIsNone(extract_proposal("今天茅台怎么样？估值偏贵但现金流稳健。"))

    def test_arbitrary_task_type_is_accepted(self):
        raw = '{"proposal":{"name":"x","task_type":"NOPE","schedule_type":"daily","schedule_value":"18:00"}}'
        parsed = extract_proposal(raw)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["task_type"], "NOPE")

    def test_extracts_task_draft_semantics_without_dropping_them(self):
        raw = (
            '{"proposal":{"name":"语义提案","task_type":"W3_CONDITION",'
            '"schedule_type":"daily","schedule_value":"09:00",'
            '"params":{"threshold":10},'
            '"conditions":{"logic":"AND","preset":["rsi30"]},'
            '"universe":{"mode":"screening","asset_type":"stock",'
            '"filters":{"market":"A"}},'
            '"required_dimensions":["price","signal"],'
            '"optional_dimensions":["news"],'
            '"metrics":[{"key":"rsi","period":14}],'
            '"output_contract":{"format":"brief"}}}'
        )
        parsed = extract_proposal(raw)
        self.assertEqual(parsed["params"], {"threshold": 10})
        self.assertEqual(parsed["conditions"]["preset"], ["rsi30"])
        self.assertEqual(parsed["universe"]["mode"], "screening")
        self.assertEqual(parsed["required_dimensions"], ["price", "signal"])
        self.assertEqual(parsed["metrics"][0]["key"], "rsi")
        self.assertEqual(parsed["output_contract"], {"format": "brief"})

    def test_strip_json_keeps_prose(self):
        text = strip_proposal_json(SAMPLE_PROPOSAL)
        self.assertIn("Apple 下一次财报事件监控", text)
        self.assertNotIn('"proposal"', text)

    def test_gate_allows_unset(self):
        self.assertIsNone(check_input_gate("未设定"))
        self.assertIsNone(check_input_gate("目标事件未设定，频率每 30 分钟"))

    def test_extract_ask_user_block(self):
        answer = (
            "我会按默认方案生成监控提案，先确认目标事件。\n"
            '{"ask_user":{"question":"目标事件是什么？",'
            '"choices":["下一次财报","产品发布","「未设定」"],'
            '"allow_custom":true}}'
        )
        parsed = extract_ask_user(answer)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["question"], "目标事件是什么？")
        self.assertEqual(parsed["choices"], ["下一次财报", "产品发布", "「未设定」"])
        self.assertTrue(parsed["allow_custom"])
        self.assertIsNone(extract_proposal(answer))

    def test_ask_user_missing_question_ignored(self):
        self.assertIsNone(extract_ask_user('{"ask_user":{"choices":["A","B"]}}'))

    def test_strip_ask_user_keeps_prose(self):
        answer = '先确认目标。\n{"ask_user":{"question":"目标事件是什么？","choices":["A"],"allow_custom":true}}'
        text = strip_ask_user_json(answer)
        self.assertIn("先确认目标", text)
        self.assertNotIn("ask_user", text)
        self.assertEqual(strip_display_json(SAMPLE_PROPOSAL + "\n" + answer).count("proposal"), 0)


class ProposalApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "prop_tester", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "prop_tester", "password": "pass1234"},
            )
        cls.token = res.json()["token"]
        cls.headers = {"Authorization": f"Bearer {cls.token}"}

    def test_create_pending_list_contains_status(self):
        res = self.client.post(
            "/api/automations",
            headers=self.headers,
            json={
                "name": "待批监控",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "interval",
                "schedule_value": "30m",
                "symbols": ["AAPL"],
                "status": "pending_approval",
                "enabled": False,
            },
        )
        self.assertEqual(res.status_code, 201, res.text)
        body = res.json()
        self.assertEqual(body["status"], "pending_approval")
        self.assertFalse(body["enabled"])

        listed = self.client.get("/api/automations", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        ids = [r["id"] for r in listed.json()]
        self.assertIn(body["id"], ids)
        found = next(r for r in listed.json() if r["id"] == body["id"])
        self.assertEqual(found["status"], "pending_approval")
        self.assertIn("proposal", found)

    def test_approve_then_reject_conflict(self):
        created = self.client.post(
            "/api/automations",
            headers=self.headers,
            json={
                "name": "批准链路",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "18:00",
                "status": "pending_approval",
            },
        ).json()
        task_id = created["id"]

        with patch("app.build_service.submit_build") as mock_submit:
            ok = self.client.post(
                f"/api/automations/{task_id}/approve", headers=self.headers
            )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["status"], "building")
        self.assertTrue(ok.json()["approved_at"])
        mock_submit.assert_called_once_with(task_id)

        again = self.client.post(f"/api/automations/{task_id}/approve", headers=self.headers)
        self.assertIn(again.status_code, (400, 409))

        rejected = self.client.post(
            f"/api/automations/{task_id}/reject",
            headers=self.headers,
            json={"reason": "too late"},
        )
        self.assertIn(rejected.status_code, (400, 409))

    def test_reject_pending(self):
        created = self.client.post(
            "/api/automations",
            headers=self.headers,
            json={
                "name": "拒绝链路",
                "task_type": "W2_WATCH_REASON",
                "schedule_type": "interval",
                "schedule_value": "30m",
                "status": "pending_approval",
            },
        ).json()
        res = self.client.post(
            f"/api/automations/{created['id']}/reject",
            headers=self.headers,
            json={"reason": "先不盯了"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["status"], "rejected")
        self.assertFalse(res.json()["enabled"])
        self.assertEqual(res.json()["rejected_reason"], "先不盯了")

    def test_persist_proposal_from_fake_answer(self):
        me = self.client.get("/api/user/me", headers=self.headers)
        if me.status_code != 200:
            # fallback: list will confirm insert
            user_id = 1
        else:
            user_id = me.json()["id"]
        before = self.client.get("/api/automations", headers=self.headers).json()
        row = persist_proposal_from_answer(user_id, SAMPLE_PROPOSAL, session_id=None)
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "pending_approval")
        self.assertEqual(row["name"], "Apple 下一次财报事件监控")
        self.assertEqual(row["source"], "proposal")
        after = self.client.get("/api/automations", headers=self.headers).json()
        self.assertEqual(len(after), len(before) + 1)

    def test_auto_meta_and_proposal_semantics_survive_approval_draft(self):
        me = self.client.get("/api/user/me", headers=self.headers)
        user_id = me.json()["id"] if me.status_code == 200 else 1
        answer = (
            '{"proposal":{"name":"自动语义提案",'
            '"task_type":"W3_CONDITION","schedule_type":"daily",'
            '"schedule_value":"09:00","params":{"threshold":12.5},'
            '"required_dimensions":["price","signal"],'
            '"metrics":[{"key":"rsi","period":14}],'
            '"output_contract":{"format":"brief"}}}'
        )
        created = persist_proposal_from_answer(
            user_id,
            answer,
            auto_meta={
                "task_type": "W3_CONDITION",
                "schedule_type": "daily",
                "schedule_value": "09:00",
                "timezone": "Asia/Shanghai",
                "template_id": "W3",
                "plan_type": "once",
                "universe": {
                    "mode": "snapshot",
                    "asset_type": "stock",
                    "symbols": ["600519"],
                },
            },
        )
        self.assertIsNotNone(created)
        self.assertEqual(created["status"], "pending_approval")
        self.assertEqual(created["source"], "auto")
        self.assertEqual(created["template_id"], "W3")
        self.assertEqual(created["plan_type"], "once")
        self.assertEqual(created["params"], {"threshold": 12.5})
        self.assertEqual(created["universe"]["mode"], "snapshot")
        self.assertEqual(created["required_dimensions"], ["price", "signal"])
        self.assertEqual(created["output_contract"], {"format": "brief"})

    def test_auto_arbitrary_type_proposal_approves_and_builds_active(self):
        """@auto 产出的自由类型 proposal 沿原审批链进入 active。"""
        from app.build_service import run_build

        me = self.client.get("/api/user/me", headers=self.headers)
        user_id = me.json()["id"] if me.status_code == 200 else 1
        answer = (
            '{"proposal":{"name":"开源项目周报",'
            '"task_type":"CUSTOM_GITHUB_DIGEST",'
            '"schedule_type":"daily","schedule_value":"18:00",'
            '"description":"汇总关注项目变化","symbols":[]}}'
        )
        created = persist_proposal_from_answer(user_id, answer, session_id=None)
        self.assertIsNotNone(created)
        self.assertEqual(created["status"], "pending_approval")
        self.assertEqual(created["task_type"], "CUSTOM_GITHUB_DIGEST")

        with patch("app.build_service.submit_build") as mock_submit:
            approved = self.client.post(
                f"/api/automations/{created['id']}/approve",
                headers=self.headers,
            )
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["status"], "building")
        mock_submit.assert_called_once_with(created["id"])

        def fake_generate(_task, template_prompt=None):
            return template_prompt or "汇总关注项目变化"

        def fake_plan(_task):
            return {"planned": True, "reason": None, "package_path": "/tmp/task"}

        with patch(
            "app.build_service._load_planner",
            return_value=(fake_generate, fake_plan),
        ):
            run_build(created["id"])

        listed = self.client.get("/api/automations", headers=self.headers).json()
        found = next(row for row in listed if row["id"] == created["id"])
        self.assertEqual(found["status"], "active")

    def test_plain_answer_does_not_create(self):
        me = self.client.get("/api/user/me", headers=self.headers)
        user_id = me.json()["id"] if me.status_code == 200 else 1
        before = self.client.get("/api/automations", headers=self.headers).json()
        row = persist_proposal_from_answer(user_id, "贵州茅台今天震荡，没有新建监控。")
        self.assertIsNone(row)
        after = self.client.get("/api/automations", headers=self.headers).json()
        self.assertEqual(len(after), len(before))

    def test_ask_user_answer_does_not_create_proposal(self):
        me = self.client.get("/api/user/me", headers=self.headers)
        user_id = me.json()["id"] if me.status_code == 200 else 1
        before = self.client.get("/api/automations", headers=self.headers).json()
        answer = (
            '先确认目标事件。\n'
            '{"ask_user":{"question":"目标事件是什么？",'
            '"choices":["下一次财报","产品发布"],"allow_custom":true}}'
        )
        self.assertIsNotNone(extract_ask_user(answer))
        row = persist_proposal_from_answer(user_id, answer)
        self.assertIsNone(row)
        after = self.client.get("/api/automations", headers=self.headers).json()
        self.assertEqual(len(after), len(before))


if __name__ == "__main__":
    unittest.main()
