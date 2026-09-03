# -*- coding: utf-8 -*-
"""Task Creator JSON contract, deterministic fallback, and generate API."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from fastapi.testclient import TestClient  # noqa: E402

from app.automation_creator import (  # noqa: E402
    assemble_user_need,
    extract_four_sections,
    fallback_task_prompt,
    generate_task_prompt,
)
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402

def _sv(value, source="user", confidence=1.0):
    return {"value": value, "source": source, "confidence": confidence}


TASK_DRAFT = {
    "schema_version": 1,
    "contract": "TaskDraft",
    "objective": _sv("判断茅台盘中是否发生值得关注的异动"),
    "scope": {
        "included": _sv(["盘中价格与成交异动"]),
        "excluded": _sv(["长期估值"]),
    },
    "universe": {
        "symbols": _sv(["600519"]),
        "semantics": _sv("仅分析该固定标的列表", "inferred", 0.95),
    },
    "schedule": {
        "type": _sv("interval"),
        "value": _sv("30m"),
        "timezone": _sv("Asia/Shanghai", "system_default", 1.0),
    },
    "dimensions": {
        "required": [
            {
                "question": "当前是否发生足以改变关注结论的盘中异动？",
                "source": "inferred",
                "confidence": 0.8,
            }
        ],
        "optional": [],
    },
    "completion_criteria": [_sv("明确异动是否发生及关键证据", "inferred", 0.8)],
    "output_contract": {
        "format": _sv("markdown", "system_default", 1.0),
        "skeleton": [
            _sv("核心结论", "system_default", 1.0),
            _sv("关键依据", "system_default", 1.0),
            _sv("推断及置信度", "system_default", 1.0),
            _sv("缺口与下一观察点", "system_default", 1.0),
        ],
    },
    "data_requirements": [_sv("盘中行情须注明时间、口径、单位与证据")],
    "parameters": [
        {
            "name": "通知渠道",
            "operator": None,
            "value": None,
            "unit": None,
            "source": None,
            "confidence": 0.0,
        }
    ],
    "thresholds": [],
    "unresolved": [
        {"field": "parameters.通知渠道", "reason": "用户未提供", "blocking": False}
    ],
    "clarification": None,
}
TASK_DRAFT_JSON = json.dumps(TASK_DRAFT, ensure_ascii=False)

REQ = {
    "name": "监测茅台异动",
    "description": "盘中异动解读",
    "task_type": "W1_WATCH_TIME",
    "symbols": ["600519"],
}


class AssembleAndExtractTests(unittest.TestCase):
    def test_assemble_covers_fields(self):
        text = assemble_user_need(REQ)
        self.assertIn("监测茅台异动", text)
        self.assertIn("盘中异动解读", text)
        self.assertIn("W1_WATCH_TIME", text)
        self.assertIn("600519", text)

        self.assertNotIn("工具目录", text)

    def test_extract_validates_and_canonicalizes_task_draft(self):
        parsed = json.loads(extract_four_sections(TASK_DRAFT_JSON))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["objective"]["value"], TASK_DRAFT["objective"]["value"])
        self.assertIsNone(parsed["clarification"])

    def test_extract_malformed_marks_unresolved_instead_of_silent_pass(self):
        parsed = json.loads(extract_four_sections("好的，以下是任务提示词：\n{}"))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertTrue(any(item["field"] == "$" for item in parsed["unresolved"]))
        self.assertEqual(parsed["clarification"]["field"], "objective")

    def test_extract_missing_required_fields_become_unresolved(self):
        parsed = json.loads(
            extract_four_sections(
                json.dumps(
                    {
                        "schema_version": 1,
                        "contract": "TaskDraft",
                        "objective": _sv("生成日报"),
                        "schedule": {
                            "type": _sv("daily"),
                            "value": _sv("18:00"),
                            "timezone": _sv("Asia/Shanghai", "system_default"),
                        },
                    },
                    ensure_ascii=False,
                )
            )
        )
        fields = {item["field"] for item in parsed["unresolved"]}
        self.assertIn("dimensions", fields)
        self.assertIn("completion_criteria", fields)
        self.assertIsNone(parsed["clarification"])

    def test_dimension_must_be_a_report_question(self):
        draft = json.loads(TASK_DRAFT_JSON)
        draft["dimensions"]["required"] = [
            {"question": "price", "source": "user", "confidence": 1.0}
        ]
        parsed = json.loads(extract_four_sections(json.dumps(draft, ensure_ascii=False)))

        self.assertEqual(parsed["dimensions"]["required"], [])
        self.assertTrue(
            any(
                item["field"] == "dimensions.required[0]"
                for item in parsed["unresolved"]
            )
        )


class GenerateTaskPromptTests(unittest.TestCase):
    @patch("app.automation_runner.invoke_agent")
    def test_success_task_draft_and_role(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": TASK_DRAFT_JSON, "error": ""}
        parsed = json.loads(generate_task_prompt(REQ))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["universe"]["symbols"]["value"], ["600519"])
        self.assertIn("异动", parsed["objective"]["value"])
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "creator")
        self.assertIsNone(mock_ask.call_args.kwargs.get("backend"))

    @patch("app.automation_runner.invoke_agent")
    def test_free_form_is_rejected_into_unresolved_contract(self, mock_ask):
        answer = "直接执行这项自由任务：" + ("保留上下文" * 100)
        mock_ask.return_value = {"ok": True, "answer": answer, "error": ""}
        parsed = json.loads(generate_task_prompt(REQ))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["objective"]["value"], REQ["description"])
        self.assertTrue(any(item["field"] == "$" for item in parsed["unresolved"]))

    @patch("app.automation_runner.invoke_agent")
    def test_timeout_falls_back_to_template(self, mock_ask):
        mock_ask.side_effect = RuntimeError("timeout")
        parsed = json.loads(generate_task_prompt(REQ))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["universe"]["symbols"]["value"], ["600519"])
        self.assertEqual(parsed["objective"]["source"], "user")
        self.assertEqual(parsed["clarification"]["field"], "schedule")

    @patch("app.automation_runner.invoke_agent")
    def test_nonzero_exit_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "exit=2"}
        parsed = json.loads(generate_task_prompt(REQ))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertTrue(parsed["completion_criteria"])

    @patch("app.automation_runner.invoke_agent")
    def test_ok_false_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "model down"}
        parsed = json.loads(generate_task_prompt(REQ))
        self.assertTrue(any(item["name"] == "通知渠道" for item in parsed["parameters"]))

    @patch("app.automation_runner.invoke_agent")
    def test_empty_answer_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": "   ", "error": ""}
        parsed = json.loads(generate_task_prompt(REQ))
        self.assertEqual(parsed["universe"]["symbols"]["value"], ["600519"])
        self.assertTrue(parsed["completion_criteria"])

    def test_fallback_never_empty(self):
        parsed = json.loads(fallback_task_prompt({"name": "x"}))
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["objective"]["source"], "inferred")
        self.assertTrue(parsed["unresolved"])

    def test_fallback_provenance_priority_is_explicit(self):
        parsed = json.loads(
            fallback_task_prompt(
                {
                    "name": "日报",
                    "description": "回答用户关心的风险变化",
                    "template_prompt": "只覆盖组合风险",
                    "schedule_type": "daily",
                    "schedule_value": "18:00",
                    "timezone": "Asia/Shanghai",
                }
            )
        )
        self.assertEqual(parsed["objective"]["source"], "user")
        self.assertEqual(parsed["data_requirements"][0]["source"], "template")
        self.assertEqual(parsed["schedule"]["timezone"]["source"], "system_default")
        self.assertEqual(
            parsed["output_contract"]["skeleton"][0]["source"], "system_default"
        )


class GenerateApiUsesCreatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "creator_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"username": "creator_owner", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_invokes_creator_role(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": TASK_DRAFT_JSON, "error": ""}
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={
                "name": "监测茅台异动",
                "description": "盘中异动",
                "task_type": "W1_WATCH_TIME",
                "symbols": ["600519"],
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        prompt = res.json()["prompt"]
        parsed = json.loads(prompt)
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertEqual(parsed["universe"]["symbols"]["value"], ["600519"])
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "creator")
        listed = self.client.get("/api/automations", headers=self.headers).json()
        self.assertFalse(any(r.get("name") == "监测茅台异动" for r in listed))

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_never_500_on_failure(self, mock_ask):
        mock_ask.side_effect = RuntimeError("boom")
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={"name": "永不500", "task_type": "W6_SCHEDULED_REPORT"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        parsed = json.loads(res.json()["prompt"])
        self.assertEqual(parsed["contract"], "TaskDraft")
        self.assertTrue(parsed["completion_criteria"])

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_accepts_arbitrary_task_type(self, mock_ask):
        custom = json.loads(TASK_DRAFT_JSON)
        custom["objective"] = _sv("每周汇总我关心的开源项目变化")
        mock_ask.return_value = {
            "ok": True,
            "answer": json.dumps(custom, ensure_ascii=False),
            "error": "",
        }
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={"name": "开源周报", "task_type": "CUSTOM_GITHUB_DIGEST"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        parsed = json.loads(res.json()["prompt"])
        self.assertEqual(parsed["objective"]["value"], "每周汇总我关心的开源项目变化")


if __name__ == "__main__":
    unittest.main()


def test_create_no_longer_calls_generate(monkeypatch):
    """create 不再同步 generate；无 prompt 也直接落库 building。"""
    from unittest.mock import MagicMock, patch
    import sys
    sys.path.insert(0, ".")
    from app.automation import AutomationCreate

    fake_user = {"id": 9999}

    import app.automation as auto_mod
    with patch.object(auto_mod, "Depends", lambda x: fake_user), \
         patch.object(
             auto_mod,
             "insert_automation",
             MagicMock(return_value={"id": 1, "status": "building"}),
         ), \
         patch("app.build_service.submit_build") as mock_submit, \
         patch("app.automation_creator.generate_task_prompt") as mock_gen:
        body = AutomationCreate(
            name="兜底测试",
            description="无 prompt 创建",
            task_type="W3_CONDITION",
            schedule_type="interval",
            schedule_value="30m",
            prompt="",
        )
        result = auto_mod.create_automation(body, fake_user)
        mock_gen.assert_not_called()
        mock_submit.assert_called_once_with(1)
        assert result["id"] == 1
