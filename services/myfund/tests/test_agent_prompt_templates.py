"""Persistence, rendering, administration, and hot-dispatch prompt tests."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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
    MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,
    MYBOT_LOCAL_TASK_TYPE,
    build_analysis_subagent_prompt,
    get_agent_prompt_template,
    render_template_body,
    seed_default_agent_prompt_templates,
)
from app.agent_types import AgentResult
from app.mybot_local import _DEFAULT_MYBOT_LOCAL_SYSTEM, execute_local_turn
from app.mybot_route import classify_mybot_intent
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
            seed_default_agent_prompt_templates(conn)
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
            conn.execute(
                "UPDATE agent_prompt_templates SET name = ?, applicable_types = ?, "
                "template_body = ?, enabled = 1, version = 1, updated_by = NULL "
                "WHERE `key` = ?",
                (
                    "mybot 本地对话系统提示",
                    '["mybot_local"]',
                    _DEFAULT_MYBOT_LOCAL_SYSTEM,
                    MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,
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

    def _local_system_extra(self, **kwargs: object) -> str:
        decision = classify_mybot_intent("你好")
        light = AsyncMock(return_value=AgentResult(answer="好"))
        history = SimpleNamespace(summary_text="", messages=())

        async def _run() -> str:
            with patch("app.agent_runtime.run_agent", new=light):
                await execute_local_turn(
                    decision,
                    user_id=self.admin_id,
                    bot_id=1,
                    text="你好",
                    history_pack=history,
                    **kwargs,
                )
            return str(light.await_args.kwargs["system_extra"])

        return asyncio.run(_run())

    def test_mybot_local_system_seed_renders_bot_title_without_dynamic_sections(self):
        self.assertIn("不要只口头答应。做不到就据实说明原因。", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("create_bot_price_alert", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        for phrase in (
            "人设：",
            "较早会话摘要",
            "旧行情不得压过",
            "本轮是定时或手动唤醒",
            "升专家",
            "麦复",
            "dispatch_to_expert",
            "交给专家",
            "不会自动进专家",
            "不会自动打开专家",
        ):
            self.assertNotIn(phrase, _DEFAULT_MYBOT_LOCAL_SYSTEM)

        with get_conn() as conn:
            seed_default_agent_prompt_templates(conn)
            conn.execute(
                "UPDATE agent_prompt_templates SET template_body = ? WHERE `key` = ?",
                ("运营已改 {{bot_title}}", MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY),
            )
            seed_default_agent_prompt_templates(conn)
            row = conn.execute(
                "SELECT name, applicable_types, template_body, enabled "
                "FROM agent_prompt_templates WHERE `key` = ?",
                (MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,),
            ).fetchone()
        self.assertEqual(row["name"], "mybot 本地对话系统提示")
        self.assertEqual(row["applicable_types"], '["mybot_local"]')
        self.assertEqual(row["enabled"], 1)
        self.assertEqual(row["template_body"], "运营已改 {{bot_title}}")

        with get_conn() as conn:
            conn.execute(
                "UPDATE agent_prompt_templates SET template_body = ? WHERE `key` = ?",
                (_DEFAULT_MYBOT_LOCAL_SYSTEM, MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY),
            )
        template = get_agent_prompt_template(
            MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,
            task_type=MYBOT_LOCAL_TASK_TYPE,
        )
        self.assertIsNotNone(template)
        rendered = render_template_body(
            template["template_body"], {"bot_title": "盯盘"}
        )
        self.assertEqual(
            rendered,
            _DEFAULT_MYBOT_LOCAL_SYSTEM.replace("{{bot_title}}", "盯盘"),
        )
        self.assertIn("你是用户的 Bot「盯盘」", rendered)
        self.assertNotIn("{{", rendered)
        self.assertIsNone(
            get_agent_prompt_template(
                MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,
                task_type=ANALYSIS_TASK_TYPE,
            )
        )

        extra = self._local_system_extra(bot_name="盯盘", persona="只看自选")
        self.assertTrue(extra.startswith("你是用户的 Bot「盯盘」"))
        self.assertIn("人设：只看自选", extra)
        self.assertNotIn("本轮是定时或手动唤醒", extra)
        self.assertLess(extra.index("不要承诺收益"), extra.index("人设：只看自选"))

    def test_mybot_local_system_falls_back_when_template_cannot_be_used(self):
        marked = self.client.put(
            f"/api/admin/agent-prompt-templates/{MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY}",
            headers=self.admin_headers,
            json={"template_body": "DISABLED-MARKER {{bot_title}}"},
        )
        self.assertEqual(marked.status_code, 200, marked.text)
        disabled_api = self.client.put(
            f"/api/admin/agent-prompt-templates/{MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY}",
            headers=self.admin_headers,
            json={"enabled": False},
        )
        self.assertEqual(disabled_api.status_code, 200, disabled_api.text)
        with self.assertLogs("app.mybot_local", level="WARNING") as disabled_logs:
            disabled = self._local_system_extra(bot_name="盯盘")
        self.assertNotIn("DISABLED-MARKER", disabled)
        self.assertIn("你是用户的 Bot「盯盘」", disabled)
        self.assertIn("不要承诺收益", disabled)
        self.assertTrue(
            any("builtin fallback" in line for line in disabled_logs.output)
        )

        with get_conn() as conn:
            conn.execute(
                "DELETE FROM agent_prompt_templates WHERE `key` = ?",
                (MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,),
            )
        with self.assertLogs("app.mybot_local", level="WARNING") as missing_logs:
            missing = self._local_system_extra(bot_name="空库")
        self.assertIn("你是用户的 Bot「空库」", missing)
        self.assertIn("agim_now", missing)
        self.assertNotIn("DISABLED-MARKER", missing)
        self.assertTrue(any("builtin fallback" in line for line in missing_logs.output))

        with get_conn() as conn:
            seed_default_agent_prompt_templates(conn)
            conn.execute(
                "UPDATE agent_prompt_templates SET template_body = ?, enabled = 1 "
                "WHERE `key` = ?",
                ("UNREAD-MARKER {{bot_title}}", MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY),
            )
        with (
            patch(
                "app.agent_prompt_templates.get_conn",
                side_effect=RuntimeError("template store unavailable"),
            ),
            self.assertLogs("app.mybot_local", level="WARNING") as unread_logs,
        ):
            unread = self._local_system_extra(bot_name="回退")
        self.assertNotIn("UNREAD-MARKER", unread)
        self.assertIn("你是用户的 Bot「回退」", unread)
        self.assertTrue(any("builtin fallback" in line for line in unread_logs.output))

        with get_conn() as conn:
            conn.execute(
                "UPDATE agent_prompt_templates SET template_body = ?, enabled = 1 "
                "WHERE `key` = ?",
                ("BROKEN {{bot_title}}", MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY),
            )
        with (
            patch(
                "app.agent_prompt_templates.render_template_body",
                side_effect=RuntimeError("render failed"),
            ),
            self.assertLogs("app.mybot_local", level="WARNING") as render_logs,
        ):
            failed = self._local_system_extra(bot_name="盯盘")
        self.assertIn("你是用户的 Bot「盯盘」", failed)
        self.assertNotIn("BROKEN", failed)
        self.assertIn("做不到就据实说明原因", failed)
        self.assertNotIn("交给专家", failed)
        self.assertTrue(any("render failed" in line for line in render_logs.output))

    def test_mybot_local_system_put_is_injected_on_the_next_turn(self):
        denied = self.client.put(
            f"/api/admin/agent-prompt-templates/{MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY}",
            headers=self.user_headers,
            json={"template_body": "拒绝 {{bot_title}}"},
        )
        self.assertEqual(denied.status_code, 403, denied.text)

        body = "LIVE-MARKER {{bot_title}} 只回答这一轮。"
        updated = self.client.put(
            f"/api/admin/agent-prompt-templates/{MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY}",
            headers=self.admin_headers,
            json={
                "name": "mybot 本地对话系统提示",
                "template_body": body,
                "enabled": True,
                "applicable_types": [MYBOT_LOCAL_TASK_TYPE],
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["version"], 2)
        self.assertEqual(updated.json()["template_body"], body)

        extra = self._local_system_extra(
            bot_name="理财师",
            persona="短句",
            schedule_wake=True,
        )
        self.assertIn("LIVE-MARKER 理财师", extra)
        self.assertNotIn("{{bot_title}}", extra)
        self.assertNotIn("不要承诺收益", extra)
        self.assertIn("人设：短句", extra)
        self.assertIn("本轮是定时或手动唤醒", extra)
        self.assertLess(extra.index("LIVE-MARKER"), extra.index("本轮是定时或手动唤醒"))
        self.assertLess(extra.index("本轮是定时或手动唤醒"), extra.index("人设："))

        again = get_agent_prompt_template(
            MYBOT_LOCAL_SYSTEM_TEMPLATE_KEY,
            task_type=MYBOT_LOCAL_TASK_TYPE,
        )
        self.assertEqual(again["template_body"], body)
        self.assertIn(
            "LIVE-MARKER 盯盘",
            render_template_body(again["template_body"], {"bot_title": "盯盘"}),
        )


if __name__ == "__main__":
    unittest.main()
