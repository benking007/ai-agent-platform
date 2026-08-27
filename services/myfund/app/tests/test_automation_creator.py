# -*- coding: utf-8 -*-
"""任务创建者：subprocess 参数、成功四段、失败降级、generate API 走 creator。"""
from __future__ import annotations

import json
import os
import subprocess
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
    ASK_TIMEOUT_SEC,
    assemble_user_need,
    build_creator_argv,
    extract_four_sections,
    fallback_task_prompt,
    generate_task_prompt,
)
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402


class _Proc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def _ok_json(answer: str) -> str:
    return json.dumps({"ok": True, "answer": answer, "tookMs": 12}, ensure_ascii=False)


FOUR = (
    "## 目标\n监测茅台异动\n"
    "## 任务内容\n拉行情与新闻，逐步核对\n"
    "## 自检方式\n对照涨跌与公告\n"
    "## 输出约束\n中文 Markdown，禁止买卖建议\n"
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

    def test_extract_empty_without_headings(self):
        self.assertEqual(extract_four_sections("随便写点"), "")


class CreatorArgvTests(unittest.TestCase):
    def test_argv_contains_role_creator(self):
        argv = build_creator_argv("写一个监测茅台异动的任务")
        self.assertIn("--role", argv)
        self.assertEqual(argv[argv.index("--role") + 1], "creator")
        self.assertIn("--json", argv)
        self.assertIn("--prompt", argv)
        self.assertEqual(argv[argv.index("--timeout") + 1], str(ASK_TIMEOUT_SEC))


class GenerateTaskPromptTests(unittest.TestCase):
    @patch("app.automation_creator.subprocess.run")
    def test_success_four_sections_and_role(self, mock_run):
        mock_run.return_value = _Proc(_ok_json(FOUR))
        out = generate_task_prompt(REQ)
        self.assertIn("目标", out)
        self.assertIn("任务内容", out)
        self.assertIn("自检方式", out)
        self.assertIn("输出约束", out)
        self.assertIn("监测茅台异动", out)
        argv = mock_run.call_args[0][0]
        self.assertIn("--role", argv)
        self.assertEqual(argv[argv.index("--role") + 1], "creator")
        self.assertIn("--json", argv)

    @patch("app.automation_creator.subprocess.run")
    def test_timeout_falls_back_to_template(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="x", timeout=180)
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("目标", out)
        self.assertIn("任务内容", out)
        self.assertIn("自检方式", out)
        self.assertIn("输出约束", out)
        self.assertIn("600519", out)

    @patch("app.automation_creator.subprocess.run")
    def test_nonzero_exit_falls_back(self, mock_run):
        mock_run.return_value = _Proc("", returncode=2)
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("目标", out)
        self.assertIn("输出约束", out)

    @patch("app.automation_creator.subprocess.run")
    def test_ok_false_falls_back(self, mock_run):
        mock_run.return_value = _Proc(
            json.dumps({"ok": False, "error": "model down"}), returncode=0
        )
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("任务内容", out)

    @patch("app.automation_creator.subprocess.run")
    def test_empty_answer_falls_back(self, mock_run):
        mock_run.return_value = _Proc(_ok_json("   "))
        out = generate_task_prompt(REQ)
        self.assertTrue(out)
        self.assertIn("自检方式", out)
        self.assertIn("输出约束", out)

    def test_fallback_never_empty(self):
        text = fallback_task_prompt({"name": "x"})
        self.assertTrue(text.strip())
        self.assertIn("目标", text)
        self.assertIn("任务内容", text)
        self.assertIn("自检方式", text)
        self.assertIn("输出约束", text)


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

    @patch("app.automation_creator.subprocess.run")
    def test_generate_api_invokes_creator_role(self, mock_run):
        mock_run.return_value = _Proc(_ok_json(FOUR))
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
        self.assertIn("任务内容", prompt)
        argv = mock_run.call_args[0][0]
        self.assertIn("--role", argv)
        self.assertEqual(argv[argv.index("--role") + 1], "creator")
        listed = self.client.get("/api/automations", headers=self.headers).json()
        self.assertFalse(any(r.get("name") == "监测茅台异动" for r in listed))

    @patch("app.automation_creator.subprocess.run")
    def test_generate_api_never_500_on_failure(self, mock_run):
        mock_run.side_effect = RuntimeError("boom")
        res = self.client.post(
            "/api/automations/generate",
            headers=self.headers,
            json={"name": "永不500", "task_type": "W6_SCHEDULED_REPORT"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        prompt = res.json()["prompt"]
        self.assertTrue(prompt)
        self.assertIn("目标", prompt)
        self.assertIn("输出约束", prompt)


if __name__ == "__main__":
    unittest.main()


def test_create_fallback_generates_prompt(monkeypatch):
    """create 兜底：请求不带 prompt 时自动调任务创建者生成（保证任务必有提示词）。"""
    from unittest.mock import MagicMock, patch
    import sys
    sys.path.insert(0, ".")
    from app.automation import create_automation, AutomationCreate

    calls = {}

    def fake_generate(req):
        calls["req"] = req
        return "## 目标\n兜底生成\n## 任务内容\n\n## 自检方式\n\n## 输出约束\n"

    fake_user = {"id": 9999}

    # 直接调用 create_automation 需要注入依赖，用 TestClient 走 API 更稳；此处仅验证函数级调用
    import app.automation as auto_mod
    with patch.object(auto_mod, "Depends", lambda x: fake_user), \
         patch.object(auto_mod, "insert_automation", MagicMock(return_value={"id": 1})), \
         patch("app.automation_creator.generate_task_prompt", fake_generate):
        body = AutomationCreate(
            name="兜底测试",
            description="无 prompt 创建",
            task_type="W3_CONDITION",
            schedule_type="interval",
            schedule_value="30m",
            prompt="",
        )
        result = auto_mod.create_automation(body, fake_user)
        assert calls.get("req", {}).get("name") == "兜底测试"
        assert result["id"] == 1
