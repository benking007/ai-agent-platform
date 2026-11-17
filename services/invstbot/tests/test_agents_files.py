"""AGENTS 约束文件管理员 API 契约测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
_prev_agim = os.environ.get("MYFUND_AGIM_ENABLED")
os.environ["DB_PATH"] = _db_path
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_AGIM_ENABLED"] = "0"

from fastapi.testclient import TestClient

from app import agents_files
from app.db import get_conn, init_db
from app.main import app


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched
    if _prev_agim is None:
        os.environ.pop("MYFUND_AGIM_ENABLED", None)
    else:
        os.environ["MYFUND_AGIM_ENABLED"] = _prev_agim


class AgentsFilesApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.agents_dir = Path(tempfile.mkdtemp(prefix="myfund-agents-test-"))
        for role, filename in agents_files.FILES.items():
            (cls.agents_dir / filename).write_text(
                f"# {role}\n初始约束 {role}\n", encoding="utf-8"
            )
        cls.dir_patch = patch.object(agents_files, "AGENTS_DIR", cls.agents_dir)
        cls.dir_patch.start()
        cls.client = TestClient(app)

        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "agents_admin", "password": "pass1234"},
        )
        cls.assert_status(admin, 201)
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        user = cls.client.post(
            "/api/auth/register",
            json={"username": "agents_user", "password": "pass1234"},
        )
        cls.assert_status(user, 201)
        cls.user_headers = {"Authorization": f"Bearer {user.json()['token']}"}
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("agents_admin",),
            )

    @classmethod
    def tearDownClass(cls):
        cls.dir_patch.stop()

    @staticmethod
    def assert_status(response, expected):
        if response.status_code != expected:
            raise AssertionError(
                f"expected {expected}, got {response.status_code}: {response.text}"
            )

    def test_01_list_returns_all_files_and_content(self):
        response = self.client.get(
            "/api/admin/agents-files", headers=self.admin_headers
        )
        self.assert_status(response, 200)
        items = response.json()["items"]
        self.assertEqual([item["role"] for item in items], list(agents_files.FILES))
        self.assertTrue(all(item["exists"] for item in items))
        self.assertTrue(all(item["content"] for item in items))

    def test_02_get_update_and_missing_file(self):
        fetched = self.client.get(
            "/api/admin/agents-files/creator", headers=self.admin_headers
        )
        self.assert_status(fetched, 200)
        self.assertEqual(fetched.json()["file"], "AGENTS.creator.md")
        self.assertIn("初始约束 creator", fetched.json()["content"])

        updated_content = "# 已更新\n\n新的约束内容\n"
        updated = self.client.put(
            "/api/admin/agents-files/creator",
            headers=self.admin_headers,
            json={"content": updated_content},
        )
        self.assert_status(updated, 200)
        self.assertEqual(updated.json()["content"], updated_content)
        self.assertEqual(
            (self.agents_dir / "AGENTS.creator.md").read_text(encoding="utf-8"),
            updated_content,
        )

        (self.agents_dir / "AGENTS.executor.md").unlink()
        missing = self.client.get(
            "/api/admin/agents-files/executor", headers=self.admin_headers
        )
        self.assert_status(missing, 404)
        self.assertIn("不存在", missing.json()["detail"])
        listed = self.client.get("/api/admin/agents-files", headers=self.admin_headers)
        self.assert_status(listed, 200)
        executor_item = next(
            item for item in listed.json()["items"] if item["role"] == "executor"
        )
        self.assertFalse(executor_item["exists"])
        self.assertIsNone(executor_item["content"])

    def test_03_admin_guard_and_role_validation(self):
        denied = self.client.get("/api/admin/agents-files", headers=self.user_headers)
        self.assert_status(denied, 403)

        invalid = self.client.get(
            "/api/admin/agents-files/not-a-role", headers=self.admin_headers
        )
        self.assert_status(invalid, 404)
        self.assertIn("角色", invalid.json()["detail"])

        denied_update = self.client.put(
            "/api/admin/agents-files/invest",
            headers=self.user_headers,
            json={"content": "越权"},
        )
        self.assert_status(denied_update, 403)

    def test_04_automation_read_write_and_prompt_hot_reload(self):
        from app import agent_prompts

        url = "/api/admin/agents-files/automation"
        fetched = self.client.get(url, headers=self.admin_headers)
        self.assert_status(fetched, 200)
        self.assertEqual(fetched.json()["file"], "AGENTS.automation.md")
        for content in (
            "# 自动化\n禁止内部细节。\n",
            "# 自动化\n直接陈述，保留时点。\n",
        ):
            updated = self.client.put(
                url, headers=self.admin_headers, json={"content": content}
            )
            self.assert_status(updated, 200)
            self.assertEqual(
                self.client.get(url, headers=self.admin_headers).json()["content"],
                content,
            )
            with patch.object(agent_prompts, "SERVICE_DIR", self.agents_dir):
                for stage in ("plan", "verdict", "synthesis"):
                    self.assertTrue(
                        agent_prompts.automation_parent_prompt(stage).startswith(
                            content.strip()
                        )
                    )
                self.assertTrue(
                    agent_prompts.resolve_system_prompt(
                        "summarize", mode="automation_notification"
                    ).startswith(content.strip())
                )
        denied = self.client.put(
            url, headers=self.user_headers, json={"content": "越权"}
        )
        self.assert_status(denied, 403)
