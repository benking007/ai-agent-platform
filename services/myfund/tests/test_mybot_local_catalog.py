# -*- coding: utf-8 -*-
"""Bot 本地对话使用 invest 完整目录，并带上贵金属实时行情工具。"""
from __future__ import annotations

import inspect
import json
import unittest
import tempfile
from pathlib import Path
from app import config
from app.db import get_conn
from unittest.mock import AsyncMock, patch

from app.agent_runtime import default_tool_allowlist
from app.agent_tool_registry import TOOL_REGISTRY, ToolSpec
from app.agent_tools import invoke_tool
from app.agent_types import AgentResult
from app.automation_policy import AUTOMATION_CHILD_TOOLS, AUTOMATION_TOOL_GROUPS
from app.db import init_db
from app.mybot_local import (
    _DEFAULT_MYBOT_LOCAL_SYSTEM,
    _LIGHT_MAX_ITER,
    bot_chat_tool_allowlist,
    execute_local_turn,
)
from app.mybot_route import RouteDecision
from app.mybot_task_gate import TASK_WRITE_TOOLS
from app import agent_tools as at
from app import mybot_local


# 产品规则里的 bot 写工具。不从实现常量导入，避免测试跟着实现一起漂。
_BOT_WRITES = (
    "create_bot_schedule",
    "create_bot_price_alert",
    "migrate_prompt_price_watch",
    "send_to_bot",
    "dispatch_to_expert",
    "send_im_message",
    "send_email",
)
_MEMO_READS = ("memo_search",)
_MEMO_WRITES = ("memo_save", "memo_update", "memo_delete")
_LIBRARY_READS = ("library_list", "library_search", "library_preview")
_LIBRARY_WRITES = ("library_save",)
_MICRO_APP_READS = ("micro_app_list",)
_MICRO_APP_WRITES = ("micro_app_card",)


def _compose_allowlist(*, allow_task_writes: bool) -> list[str]:
    """与实现对照的独立拼法：invest 默认目录 ∪ bot 写工具 ∪ 便签。"""

    names = [
        name
        for name in default_tool_allowlist("invest")
        if allow_task_writes or name not in TASK_WRITE_TOOLS
    ]
    seen = set(names)
    for name in _BOT_WRITES:
        if name in seen:
            continue
        if not allow_task_writes and name in TASK_WRITE_TOOLS:
            continue
        names.append(name)
        seen.add(name)
    for name in _MEMO_READS:
        if name not in seen:
            names.append(name)
            seen.add(name)
    for name in _LIBRARY_READS:
        if name not in seen:
            names.append(name)
            seen.add(name)
    if allow_task_writes:
        for name in _MEMO_WRITES + _LIBRARY_WRITES:
            if name not in seen:
                names.append(name)
                seen.add(name)
    for name in _MICRO_APP_READS + (_MICRO_APP_WRITES if allow_task_writes else ()):
        if name not in seen:
            names.append(name)
            seen.add(name)
    if allow_task_writes:
        names += ["create_skill_draft", "update_skill_draft", "submit_skill_review", "list_bot_skill_drafts"]
    return names


class BotCatalogAllowlistTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE='sqlite', DB_PATH=str(Path(cls.temp.name) / 'catalog.db'))
        settings.start()
        cls.addClassCleanup(settings.stop)
        init_db()
        with get_conn() as conn:
            for uid, bid in [(1,1),(4,2),(7,3)]:
                conn.execute("INSERT INTO user (id,username,password_hash) VALUES (?,?,'unused')", (uid, f'catalog-{uid}'))
                conn.execute("INSERT INTO mybot (id,user_id,name,enabled) VALUES (?,?,'test',1)", (bid,uid))

    def test_module_no_longer_hardcodes_light_tools(self):
        source = inspect.getsource(mybot_local)
        self.assertFalse(hasattr(mybot_local, "_LIGHT_TOOLS"))
        self.assertNotIn("_LIGHT_TOOLS", source)
        self.assertNotIn("_light_tools", source)
        self.assertEqual(_LIGHT_MAX_ITER, 150)
        self.assertIn("完整工具目录", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("quote_precious_metals", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("fin_data_catalog", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("fin_data_query", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("专用工具", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertNotIn("dispatch_to_expert", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("memo_save", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("memo_search", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("library_list", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("library_search", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("library_preview", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("library_save", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertIn("管理页资料（library_item）", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertNotIn("钉钉", _DEFAULT_MYBOT_LOCAL_SYSTEM)
        self.assertEqual(mybot_local._BOT_CHAT_WRITE_TOOLS, _BOT_WRITES)
        self.assertEqual(mybot_local._MEMO_READ_TOOLS, _MEMO_READS)
        self.assertEqual(mybot_local._MEMO_WRITE_TOOLS, _MEMO_WRITES)
        self.assertEqual(mybot_local._LIBRARY_READ_TOOLS, _LIBRARY_READS)
        self.assertEqual(mybot_local._LIBRARY_WRITE_TOOLS, _LIBRARY_WRITES)
        self.assertEqual(mybot_local._MICRO_APP_READ_TOOLS, _MICRO_APP_READS)
        self.assertEqual(mybot_local._MICRO_APP_WRITE_TOOLS, _MICRO_APP_WRITES)

    def test_precious_metals_is_read_and_in_invest_not_automation(self):
        spec = TOOL_REGISTRY["quote_precious_metals"]
        self.assertEqual(spec.access, "read")
        self.assertIs(spec.handler, at._h_quote_precious_metals)
        self.assertIn("quote_precious_metals", default_tool_allowlist("invest"))
        grouped = {
            tool for tools in AUTOMATION_TOOL_GROUPS.values() for tool in tools
        }
        self.assertNotIn("quote_precious_metals", grouped)
        self.assertNotIn("quote_precious_metals", AUTOMATION_CHILD_TOOLS)
        for name in _BOT_WRITES:
            self.assertNotIn(name, default_tool_allowlist("invest"), name)
            self.assertEqual(TOOL_REGISTRY[name].access, "write", name)
        for name in _MEMO_READS + _MEMO_WRITES + _LIBRARY_READS + _LIBRARY_WRITES:
            self.assertNotIn(name, default_tool_allowlist("invest"), name)
            self.assertEqual(TOOL_REGISTRY[name].access, "write", name)
            self.assertNotIn(name, grouped, name)
            self.assertNotIn(name, AUTOMATION_CHILD_TOOLS, name)

    async def test_user_turn_unions_invest_default_and_bot_writes(self):
        decision = RouteDecision("local", "chat", "unclassified", (), None)
        light = AsyncMock(return_value=AgentResult(answer="伦敦金 2650。"))
        with patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision, user_id=7, bot_id=3, text="伦敦金现在多少钱"
            )
        allow = light.await_args.kwargs["tools_allowlist"]
        expected = _compose_allowlist(allow_task_writes=True)
        self.assertEqual(allow, expected)
        self.assertEqual(allow, bot_chat_tool_allowlist(allow_task_writes=True))
        self.assertEqual(light.await_args.kwargs["role"], "invest")
        self.assertEqual(light.await_args.kwargs["max_iter"], 150)
        self.assertTrue(light.await_args.kwargs["context"]["_mybot_full_catalog"])
        self.assertTrue(light.await_args.kwargs["context"]["user_turn"])
        invest = default_tool_allowlist("invest")
        self.assertEqual(allow[: len(invest)], invest)
        for name in _BOT_WRITES + _MEMO_READS + _MEMO_WRITES + _LIBRARY_READS + _LIBRARY_WRITES:
            self.assertIn(name, allow, name)
        for name in (
            "quote_precious_metals",
            "quote_a_realtime",
            "fin_data_query",
            "fin_data_catalog",
            "data_index_search",
            "suggest_price_alert_migration",
            "ask_user",
            "macro_pmi",
            "fina_indicator",
        ):
            self.assertIn(name, allow, name)
        self.assertNotIn("memory_save", allow)
        extra = light.await_args.kwargs["system_extra"]
        self.assertIn("quote_precious_metals", extra)
        self.assertIn("fin_data_query", extra)
        self.assertIn("library_save", extra)
        self.assertIn("library_item", extra)
        self.assertNotIn("dispatch_to_expert", extra)

    async def test_dynamic_read_tool_joins_user_turn_allowlist(self):
        name = "zz_dyn_read_probe"
        write_name = "zz_dyn_write_probe"

        async def _noop(_args: dict) -> str:
            return "{}"

        TOOL_REGISTRY[name] = ToolSpec(
            name=name,
            description="动态只读探针",
            schema={"type": "function", "parameters": {"type": "object"}},
            handler=_noop,
            access="read",
        )
        TOOL_REGISTRY[write_name] = ToolSpec(
            name=write_name,
            description="动态写入探针",
            schema={"type": "function", "parameters": {"type": "object"}},
            handler=_noop,
            access="write",
        )
        try:
            decision = RouteDecision("local", "chat", "unclassified", (), None)
            light = AsyncMock(return_value=AgentResult(answer="好"))
            with patch("app.agent_runtime.run_agent", new=light):
                await execute_local_turn(
                    decision, user_id=1, bot_id=1, text="看看目录"
                )
            allow = light.await_args.kwargs["tools_allowlist"]
            self.assertEqual(allow, _compose_allowlist(allow_task_writes=True))
            self.assertIn(name, allow)
            self.assertNotIn(write_name, allow)
            self.assertIn(name, default_tool_allowlist("invest"))
        finally:
            TOOL_REGISTRY.pop(name, None)
            TOOL_REGISTRY.pop(write_name, None)

    async def test_non_user_turns_strip_task_write_tools(self):
        cases = (
            {"schedule_wake": True},
            {"peer_message": True},
            {"schedule_requeue": True},
            {"turn_origin": "wake"},
            {"turn_origin": "peer"},
            {"turn_origin": "schedule_requeue"},
        )
        decision = RouteDecision("local", "chat", "unclassified", (), None)
        for kwargs in cases:
            with self.subTest(**kwargs):
                light = AsyncMock(return_value=AgentResult(answer="到点了。"))
                with patch("app.agent_runtime.run_agent", new=light):
                    await execute_local_turn(
                        decision,
                        user_id=4,
                        bot_id=2,
                        text="提醒",
                        **kwargs,
                    )
                allow = light.await_args.kwargs["tools_allowlist"]
                self.assertEqual(allow, _compose_allowlist(allow_task_writes=False))
                self.assertEqual(
                    allow, bot_chat_tool_allowlist(allow_task_writes=False)
                )
                self.assertEqual(light.await_args.kwargs["max_iter"], 150)
                for name in TASK_WRITE_TOOLS:
                    self.assertNotIn(name, allow, name)
                self.assertIn("send_to_bot", allow)
                self.assertIn("dispatch_to_expert", allow)
                self.assertIn("memo_search", allow)
                for name in _MEMO_WRITES:
                    self.assertNotIn(name, allow, name)
                for name in _LIBRARY_READS:
                    self.assertIn(name, allow, name)
                for name in _LIBRARY_WRITES + _MICRO_APP_WRITES:
                    self.assertNotIn(name, allow, name)
                for name in _MICRO_APP_READS:
                    self.assertIn(name, allow, name)
                self.assertIn("quote_precious_metals", allow)
                self.assertIn("fin_data_query", allow)
                self.assertTrue(
                    light.await_args.kwargs["context"]["_mybot_full_catalog"]
                )
                self.assertFalse(light.await_args.kwargs["context"]["user_turn"])

    async def test_run_agent_refreshes_catalog_after_mcp_registration(self):
        """调用方快照之后才注册的只读工具，仍要进入本轮工具面。"""

        from app.agent_runtime import run_agent

        probe = "zz_dyn_during_mcp"

        async def _noop(_args: dict) -> str:
            return "{}"

        async def register_user_data_mcp():
            TOOL_REGISTRY[probe] = ToolSpec(
                name=probe,
                description="MCP 预热后才出现的只读工具",
                schema={"type": "function", "parameters": {"type": "object"}},
                handler=_noop,
                access="read",
            )
            return True

        async def register_ifund_mcp():
            return True

        captured: list[list[str]] = []

        async def fake_chat(_backend_key, _messages, **kwargs):
            tools = kwargs.get("tools") or []
            captured.append(
                [
                    str((item.get("function") or {}).get("name") or "")
                    for item in tools
                    if isinstance(item, dict)
                ]
            )
            return {
                "content": "好",
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
                "finish_reason": "stop",
                "tool_calls": None,
            }

        stale = bot_chat_tool_allowlist(allow_task_writes=True)
        self.assertNotIn(probe, stale)
        try:
            with (
                patch(
                    "app.agent_runtime.register_user_data_mcp",
                    new=register_user_data_mcp,
                ),
                patch(
                    "app.agent_runtime.register_ifund_mcp",
                    new=register_ifund_mcp,
                ),
                patch("app.agent_runtime.chat_completion", new=fake_chat),
            ):
                await run_agent(
                    "flash",
                    "600519 现在多少钱",
                    role="invest",
                    tools_allowlist=list(stale),
                    max_iter=2,
                    context={
                        "surface": "mybot_local",
                        "user_turn": False,
                        "_mybot_full_catalog": True,
                        "_accept_short_final": True,
                        "user_id": 1,
                        "bot_id": 1,
                    },
                )
            offered = next((names for names in captured if names), [])
            self.assertIn(probe, offered)
            self.assertIn("quote_precious_metals", offered)
            self.assertIn("dispatch_to_expert", offered)
            for name in TASK_WRITE_TOOLS:
                self.assertNotIn(name, offered, name)
            self.assertIn("memo_search", offered)
            for name in _MEMO_WRITES:
                self.assertNotIn(name, offered, name)
            for name in _LIBRARY_READS:
                self.assertIn(name, offered, name)
            for name in _LIBRARY_WRITES:
                self.assertNotIn(name, offered, name)
        finally:
            TOOL_REGISTRY.pop(probe, None)


class PreciousMetalsToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_london_gold_and_silver_hit_precious_metals_api(self):
        fake = {
            "success": True,
            "source": "黄金价格网",
            "items": [
                {
                    "product_key": "hf_XAU",
                    "name": "伦敦金",
                    "current_price": 2650.5,
                    "change_percent": 0.4,
                }
            ],
        }
        cases = (
            ({"symbol": "伦敦金"}, "hf_XAU"),
            ({"symbol": "XAUUSD"}, "hf_XAU"),
            ({"symbol": "hf_XAU"}, "hf_XAU"),
            ({"symbol": "伦敦银"}, "hf_XAG"),
            ({"symbol": "XAGUSD"}, "hf_XAG"),
            ({"symbol": "xagusd"}, "hf_XAG"),
            ({"symbol": "XAUUSD,伦敦银"}, "hf_XAU,hf_XAG"),
            ({"symbol": "XAUUSD/XAGUSD"}, "hf_XAU,hf_XAG"),
            ({}, "hf_XAU,hf_XAG"),
        )
        for args, products in cases:
            with self.subTest(args=args):
                with patch.object(
                    at, "_proxy_get", new=AsyncMock(return_value=fake)
                ) as mocked:
                    text = await invoke_tool("quote_precious_metals", args)
                self.assertEqual(
                    mocked.await_args.args[0], "/api/v1/realtime/precious-metals"
                )
                self.assertEqual(mocked.await_args.args[1]["products"], products)
                payload = json.loads(text)
                self.assertEqual(payload["items"][0]["name"], "伦敦金")
                self.assertEqual(payload["source"], "黄金价格网")

    async def test_unknown_symbol_does_not_call_upstream(self):
        with patch.object(at, "_proxy_get", new=AsyncMock()) as mocked:
            text = await invoke_tool("quote_precious_metals", {"symbol": "600519"})
        mocked.assert_not_called()
        self.assertIn("无法识别", text)
        self.assertIn("fin_data_query", text)


if __name__ == "__main__":
    unittest.main()
