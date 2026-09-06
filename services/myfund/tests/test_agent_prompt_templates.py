"""Persistence, rendering, administration, and hot-dispatch prompt tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

_db_fd, _db_path = tempfile.mkstemp(suffix=".db")
os.close(_db_fd)
_env_names = (
    "DB_ENGINE",
    "DB_PATH",
    "MYFUND_AGIM_ENABLED",
    "MYFUND_SCHEDULER_ENABLED",
    "MYFUND_ALLOW_DEV_SECRET",
    "MYFUND_ALLOW_LEGACY_REGISTER",
)
_previous = {name: os.environ.get(name) for name in _env_names}
os.environ.update(
    {
        "DB_ENGINE": "sqlite",
        "DB_PATH": _db_path,
        "MYFUND_AGIM_ENABLED": "0",
        "MYFUND_SCHEDULER_ENABLED": "0",
        "MYFUND_ALLOW_DEV_SECRET": "1",
        "MYFUND_ALLOW_LEGACY_REGISTER": "1",
    }
)

from fastapi.testclient import TestClient

from app.agent_orchestrator import _child_research_prompt, _research_prompt
from app.agent_prompt_templates import (
    ANALYSIS_TASK_TYPE,
    DEFAULT_ANALYSIS_TEMPLATE,
    GENERAL_ANALYSIS_TEMPLATE_KEY,
    MISSING_VARIABLE_TEXT,
    build_analysis_subagent_prompt,
    render_template_body,
    seed_default_agent_prompt_templates,
)
from app.db import get_conn, init_db
from app.main import app


def tearDownModule():
    for name, value in _previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    try:
        os.unlink(_db_path)
    except OSError:
        pass


class AgentPromptTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        admin = cls.client.post(
            "/api/auth/register",
            json={"username": "prompt_admin", "password": "pass1234"},
        )
        if admin.status_code != 201:
            raise AssertionError(admin.text)
        cls.admin_id = int(admin.json()["id"])
        cls.admin_headers = {"Authorization": f"Bearer {admin.json()['token']}"}
        regular = cls.client.post(
            "/api/auth/register",
            json={"username": "prompt_user", "password": "pass1234"},
        )
        if regular.status_code != 201:
            raise AssertionError(regular.text)
        cls.user_headers = {"Authorization": f"Bearer {regular.json()['token']}"}
        with get_conn() as conn:
            conn.execute("UPDATE user SET role = 'admin' WHERE id = ?", (cls.admin_id,))

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def setUp(self):
        with get_conn() as conn:
            conn.execute(
                "UPDATE agent_prompt_templates SET name = ?, applicable_types = ?, "
                "template_body = ?, enabled = 1, version = 1, updated_by = NULL "
                "WHERE `key` = ?",
                (
                    "通用分析任务",
                    '["analysis"]',
                    DEFAULT_ANALYSIS_TEMPLATE,
                    GENERAL_ANALYSIS_TEMPLATE_KEY,
                ),
            )

    def test_migration_and_seed_are_idempotent_and_complete(self):
        with get_conn() as conn:
            seed_default_agent_prompt_templates(conn)
            columns = {
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(agent_prompt_templates)"
                ).fetchall()
            }
            row = conn.execute(
                "SELECT applicable_types, template_body, version "
                "FROM agent_prompt_templates WHERE `key` = ?",
                (GENERAL_ANALYSIS_TEMPLATE_KEY,),
            ).fetchone()
            conn.execute(
                "UPDATE agent_prompt_templates SET name = '运营已修改' WHERE `key` = ?",
                (GENERAL_ANALYSIS_TEMPLATE_KEY,),
            )
            seed_default_agent_prompt_templates(conn)
            preserved = conn.execute(
                "SELECT name FROM agent_prompt_templates WHERE `key` = ?",
                (GENERAL_ANALYSIS_TEMPLATE_KEY,),
            ).fetchone()[0]

        self.assertTrue(
            {
                "key",
                "name",
                "applicable_types",
                "template_body",
                "enabled",
                "version",
                "updated_at",
            }.issubset(columns)
        )
        self.assertEqual(row["applicable_types"], '["analysis"]')
        self.assertEqual(row["version"], 1)
        for section in range(1, 10):
            self.assertIn(f"## {section}.", row["template_body"])
        self.assertEqual(preserved, "运营已修改")

    def test_renderer_replaces_values_and_tolerates_missing_variables(self):
        rendered = render_template_body(
            "目标={{objective}}\n工具={{tools}}\n缺失={{missing}}",
            {"objective": "核验估值", "tools": ["quote", "fina"]},
        )
        self.assertIn("目标=核验估值", rendered)
        self.assertIn("- quote", rendered)
        self.assertIn("- fina", rendered)
        self.assertIn(f"缺失={MISSING_VARIABLE_TEXT}", rendered)
        self.assertNotIn("{{", rendered)

    def test_legacy_deep_research_dispatch_uses_detailed_template(self):
        prompt = _research_prompt(
            "全面分析 00700",
            {"topic": "公告", "tools_hint": "announcements"},
        )
        for section in range(1, 10):
            self.assertIn(f"## {section}.", prompt)
        self.assertIn("全面分析 00700", prompt)
        self.assertIn("announcements", prompt)
        self.assertIn("不可覆盖的运行契约", prompt)
        self.assertIn("向其他代理二次派发", prompt)

    def test_non_analysis_or_disabled_template_falls_back_to_legacy_prompt(self):
        fallback = "legacy retrieval prompt"
        retrieval = build_analysis_subagent_prompt(
            variables={"objective": "只查一条行情"},
            legacy_prompt=fallback,
            task_type="retrieval",
        )
        self.assertEqual(retrieval, fallback)

        with get_conn() as conn:
            conn.execute(
                "UPDATE agent_prompt_templates SET enabled = 0 WHERE `key` = ?",
                (GENERAL_ANALYSIS_TEMPLATE_KEY,),
            )
        disabled = build_analysis_subagent_prompt(
            variables={"objective": "分析"},
            legacy_prompt=fallback,
            task_type=ANALYSIS_TASK_TYPE,
        )
        self.assertEqual(disabled, fallback)

        with patch(
            "app.agent_prompt_templates.get_conn",
            side_effect=RuntimeError("rolling migration"),
        ):
            unavailable = build_analysis_subagent_prompt(
                variables={"objective": "分析"},
                legacy_prompt=fallback,
                task_type=ANALYSIS_TASK_TYPE,
            )
        self.assertEqual(unavailable, fallback)

    def test_admin_api_hot_update_changes_the_next_child_dispatch(self):
        self.assertEqual(
            self.client.get(
                "/api/admin/agent-prompt-templates", headers=self.user_headers
            ).status_code,
            403,
        )
        fetched = self.client.get(
            f"/api/admin/agent-prompt-templates/{GENERAL_ANALYSIS_TEMPLATE_KEY}",
            headers=self.admin_headers,
        )
        self.assertEqual(fetched.status_code, 200, fetched.text)
        self.assertEqual(fetched.json()["version"], 1)

        first_body = "# HOT-V2\n\n## 目标\n\n{{objective}}\n\n未知={{unknown_value}}"
        updated = self.client.put(
            f"/api/admin/agent-prompt-templates/{GENERAL_ANALYSIS_TEMPLATE_KEY}",
            headers=self.admin_headers,
            json={"template_body": first_body},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["version"], 2)
        self.assertEqual(updated.json()["updated_by"], self.admin_id)

        assignment = {
            "public_label": "估值",
            "objective": "核验当前估值",
            "required_dimensions": ["估值分位"],
            "tool_scope": {"allowed_tools": ["stock_daily_basic"]},
            "budget": {"input_tokens": 1000, "output_tokens": 500},
        }
        first_prompt = _child_research_prompt(
            "分析 600519", assignment, max_rounds=7
        )
        self.assertIn("# HOT-V2", first_prompt)
        self.assertIn("核验当前估值", first_prompt)
        self.assertIn(MISSING_VARIABLE_TEXT, first_prompt)
        self.assertIn("不可覆盖的运行契约", first_prompt)
        self.assertIn("最终仅输出一个 JSON 对象", first_prompt)
        self.assertNotIn("8,000 字符", first_prompt)
        self.assertIn("本次实际轮次预算：7", first_prompt)
        self.assertIn("本次实际产物预算：最多输出 500 tokens", first_prompt)

        second_body = "# HOT-V3\n\n{{objective}}"
        updated_again = self.client.put(
            f"/api/admin/agent-prompt-templates/{GENERAL_ANALYSIS_TEMPLATE_KEY}",
            headers=self.admin_headers,
            json={"template_body": second_body},
        )
        self.assertEqual(updated_again.status_code, 200, updated_again.text)
        second_prompt = _child_research_prompt(
            "分析 600519", assignment, max_rounds=7
        )
        self.assertIn("# HOT-V3", second_prompt)
        self.assertNotIn("# HOT-V2", second_prompt)


if __name__ == "__main__":
    unittest.main()
