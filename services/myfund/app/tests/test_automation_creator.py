# -*- coding: utf-8 -*-
"""任务创建者：自由提示词、失败降级、generate API。"""
from __future__ import annotations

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


FOUR = (
    "## 目标\n监测茅台异动\n"
    "## 标的\n600519\n"
    "## 参数\n盘中异动；每30分钟；通知未设定\n"
    "## 完成判据\n明确异动是否发生及关键证据\n"
)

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

    def test_extract_keeps_preamble_when_four_headings(self):
        raw = "好的，以下是任务提示词：\n" + FOUR
        self.assertEqual(extract_four_sections(raw), raw.strip())

    def test_extract_accepts_text_without_headings(self):
        self.assertEqual(extract_four_sections("随便写点"), "随便写点")


class GenerateTaskPromptTests(unittest.TestCase):
    @patch("app.automation_runner.invoke_agent")
    def test_success_four_sections_and_role(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": FOUR, "error": ""}
        out = generate_task_prompt(REQ)
        self.assertIn("目标", out)
        self.assertIn("标的", out)
        self.assertIn("参数", out)
        self.assertIn("完成判据", out)
        self.assertIn("监测茅台异动", out)
        self.assertEqual(mock_ask.call_args.kwargs.get("role"), "creator")
        self.assertIsNone(mock_ask.call_args.kwargs.get("backend"))

    @patch("app.automation_runner.invoke_agent")
    def test_free_form_and_over_400_chars_are_not_rejected(self, mock_ask):
        answer = "直接执行这项自由任务：" + ("保留上下文" * 100)
        mock_ask.return_value = {"ok": True, "answer": answer, "error": ""}
        out = generate_task_prompt(REQ)
        self.assertEqual(out, answer)
        self.assertGreater(len(out), 400)

    @patch("app.automation_runner.invoke_agent")
    def test_timeout_falls_back_to_template(self, mock_ask):
        mock_ask.side_effect = RuntimeError("timeout")
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("目标", out)
        self.assertIn("标的", out)
        self.assertIn("参数", out)
        self.assertIn("完成判据", out)
        self.assertIn("600519", out)

    @patch("app.automation_runner.invoke_agent")
    def test_nonzero_exit_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "exit=2"}
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("目标", out)
        self.assertIn("完成判据", out)

    @patch("app.automation_runner.invoke_agent")
    def test_ok_false_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": False, "answer": "", "error": "model down"}
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("参数", out)

    @patch("app.automation_runner.invoke_agent")
    def test_empty_answer_falls_back(self, mock_ask):
        mock_ask.return_value = {"ok": True, "answer": "   ", "error": ""}
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("标的", out)
        self.assertIn("完成判据", out)

    def test_fallback_never_empty(self):
        text = fallback_task_prompt({"name": "x"})
        self.assertTrue(text.strip())
        self.assertIn("目标", text)
        self.assertIn("标的", text)
        self.assertIn("参数", text)
        self.assertIn("完成判据", text)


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
        mock_ask.return_value = {"ok": True, "answer": FOUR, "error": ""}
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
        self.assertIn("目标", prompt)
        self.assertIn("标的", prompt)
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
        prompt = res.json()["prompt"]
        self.assertTrue(prompt)
        self.assertIn("目标", prompt)
        self.assertIn("完成判据", prompt)

    @patch("app.automation_runner.invoke_agent")
    def test_generate_api_accepts_arbitrary_task_type(self, mock_ask):
        mock_ask.return_value = {
            "ok": True,
            "answer": "每周汇总我关心的开源项目变化",
            "error": "",
        }
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={"name": "开源周报", "task_type": "CUSTOM_GITHUB_DIGEST"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["prompt"], "每周汇总我关心的开源项目变化")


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
