# -*- coding: utf-8 -*-
"""@ 软提示、连接器别名和发给另一只 bot。不改路由开关。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_KEY_ENC_KEY"] = "mention-test-key-0123456789abc"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["JWT_SECRET"] = "mention-test-jwt-secret-not-production"

from app.agent_tool_registry import TOOL_REGISTRY  # noqa: E402
from app.agent_types import AgentResult  # noqa: E402
from app.automation_policy import AUTOMATION_CHILD_DENIED_TOOLS, child_tools_for  # noqa: E402
from app.connector_facade import GOOGLE_READ  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.mybot_local import bot_chat_tool_allowlist, execute_local_turn  # noqa: E402
from app.mybot_mentions import (  # noqa: E402
    CONNECTOR_ALIASES,
    GOOGLE_DRIVE_FILE_TOOLS,
    PREFERRED_CONNECTORS,
    BotRef,
    analyze_mentions,
    compose_soft_hint,
    load_turn_mention_hint,
    match_connector_slug,
)
from app.mybot_peer_message import deliver_peer_message  # noqa: E402
from app.mybot_route import RouteDecision  # noqa: E402
from app.mybot_wake import visible_chat_user_text  # noqa: E402

_BANNED = {
    "tushare",
    "fmp",
    "yingmi",
    "pandadata",
    "files",
    "ledger",
    "dingtalk",
    "gsheets",
    "dingtable",
}


def _bots() -> list[BotRef]:
    return [
        BotRef(1, "盘前助手", True),
        BotRef(2, "研究助手", True),
        BotRef(3, "停用助手", False),
    ]


class ParseTests(unittest.TestCase):
    def test_preferred_aliases_and_exclusions(self):
        self.assertEqual(set(PREFERRED_CONNECTORS), {
            "docling", "tavily", "qqmail", "netease", "gmailbox", "outlook",
            "sinamail", "sohumail", "notion", "github", "google", "dingdoc",
        })
        self.assertTrue(_BANNED.isdisjoint(CONNECTOR_ALIASES))
        self.assertTrue(_BANNED.isdisjoint(CONNECTOR_ALIASES.values()))
        samples = {
            "Docling": "docling",
            "docling": "docling",
            "Tavily": "tavily",
            "Gmail": "gmailbox",
            "qq邮箱": "qqmail",
            "网易邮箱": "netease",
            "Outlook": "outlook",
            "新浪邮箱": "sinamail",
            "搜狐": "sohumail",
            "Notion": "notion",
            "GitHub": "github",
            "GoogleDrive": "google",
            "Google": "google",
            "Drive": "google",
            "谷歌": "google",
            "谷歌网盘": "google",
            "钉钉文档": "dingdoc",
            "DingDoc": "dingdoc",
            "dingdoc": "dingdoc",
        }
        for token, slug in samples.items():
            self.assertEqual(match_connector_slug(token), slug, token)
        for token in (
            "Tushare",
            "tushare",
            "FMP",
            "fmp",
            "yingmi",
            "盈米",
            "pandadata",
            "PandaData",
            "钉钉",
            "gsheets",
            "files",
        ):
            self.assertIsNone(match_connector_slug(token), token)
        self.assertEqual(set(GOOGLE_DRIVE_FILE_TOOLS), set(GOOGLE_READ["google"]))
        self.assertNotIn("list_events", GOOGLE_DRIVE_FILE_TOOLS)

    def test_visible_text_keeps_mentions_and_ignores_email(self):
        text = "请@Docling解析这个PDF，再 @Tavily搜索。邮箱 a@gmail.com"
        found = analyze_mentions(text, _bots(), 1)
        self.assertEqual([item.slug for item in found.connectors], ["docling", "tavily"])
        self.assertEqual(found.bots, [])
        self.assertIn("@Docling", text)

    def test_unknown_at_stays_plain(self):
        found = analyze_mentions("@foo 你好 @Tushare 行情 @FMP 财报", _bots(), 1)
        self.assertFalse(found.has_signal)

    def test_bot_resolution(self):
        one = [BotRef(1, "盘前助手", True), BotRef(2, "研究助手", True)]
        many = one + [BotRef(4, "胶囊助手", True)]
        resolved = analyze_mentions("@研究助手 帮我看茅台", one, 1)
        self.assertEqual(resolved.bots[0].status, "resolved")
        self.assertEqual(resolved.bots[0].bot.id, 2)
        prefix = analyze_mentions("@研究 看看", one, 1)
        self.assertEqual(prefix.bots[0].bot.id, 2)
        generic = analyze_mentions("@其他bot 问一下", one, 1)
        self.assertEqual(generic.bots[0].status, "resolved")
        self.assertEqual(generic.bots[0].bot.id, 2)
        for token in ("@其它bot", "@bot", "@另一个机器人"):
            hit = analyze_mentions(f"{token} 在吗", one, 1)
            self.assertEqual(hit.bots[0].status, "resolved", token)
        ambiguous = analyze_mentions("@其他bot 在吗", many, 1)
        self.assertEqual(ambiguous.bots[0].status, "ambiguous")
        self.assertGreaterEqual(len(ambiguous.bots[0].candidates), 2)
        missing = analyze_mentions("@bot 在吗", [BotRef(1, "盘前助手", True)], 1)
        self.assertEqual(missing.bots[0].status, "missing")
        disabled = analyze_mentions("@停用助手 在吗", _bots(), 1)
        self.assertEqual(disabled.bots[0].status, "disabled")
        self_name = analyze_mentions("@盘前助手 你好", one, 1)
        self.assertFalse(self_name.has_signal)
        glued = analyze_mentions("@研究助手看看", one, 1)
        self.assertEqual(glued.bots[0].bot.id, 2)

    def test_soft_hint_prefers_without_exclusive_route(self):
        ready = analyze_mentions("@Docling 解析 @GoogleDrive 找文件", _bots(), 1)
        hint = compose_soft_hint(ready, {
            "docling": {
                "name": "Docling",
                "ready": True,
                "credential_hint": "不用粘贴密钥",
            },
            "google": {
                "name": "Google Drive",
                "ready": True,
                "credential_hint": "使用 Google 账号授权",
            },
        })
        self.assertIn("mcp_docling__", hint)
        self.assertIn("mcp_google__", hint)
        self.assertIn("search_files", hint)
        self.assertIn("其它工具也可以用", hint)
        self.assertNotIn("tool_choice", hint)
        self.assertNotIn("tushare", hint.lower())
        cold = analyze_mentions("@Docling 解析这个PDF", (), None)
        cold_hint = compose_soft_hint(cold, {
            "docling": {
                "name": "Docling",
                "ready": False,
                "credential_hint": "平台需设置 DOCLING_SERVE_URL，指向已托管的 Docling Serve。",
            },
        })
        self.assertIn("打开连接应用", cold_hint)
        self.assertIn("DOCLING_SERVE_URL", cold_hint)
        self.assertIn("不要假装已经调用", cold_hint)
        unknown = compose_soft_hint(cold, {"docling": {}})
        self.assertIn("暂时确认不了", unknown)

    def test_bot_hint_and_peer_dampener(self):
        analysis = analyze_mentions("@其他bot 帮我看一下", _bots(), 1)
        hint = compose_soft_hint(analysis, {})
        self.assertIn("send_to_bot", hint)
        self.assertIn("研究助手", hint)
        self.assertNotIn("tool_choice", hint)
        peer = compose_soft_hint(analyze_mentions("你好", (), None), {}, peer_message=True)
        self.assertIn("不要自动回传", peer)
        self.assertNotIn("send_to_bot，target", peer)


class DeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def _seed(self) -> tuple[int, int, int]:
        suffix = uuid.uuid4().hex[:8]
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"mention_{suffix}", "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, '', 1)",
                (user_id, "盘前助手"),
            )
            source = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, '', 1)",
                (user_id, "研究助手"),
            )
            target = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, '', 0)",
                (user_id, "停用助手"),
            )
        return user_id, source, target

    def test_delivers_into_peer_conversation(self):
        user_id, source, target = self._seed()
        raw = deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="研究助手",
            message="帮我看看茅台",
            enqueue=False,
        )
        payload = json.loads(raw)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["delivered"])
        self.assertEqual(payload["bot_id"], target)
        self.assertIn("已发给", payload["detail"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT bot_id, origin, status, user_message FROM mybot_run WHERE id = ?",
                (payload["run_id"],),
            ).fetchone()
        self.assertEqual(int(row["bot_id"]), target)
        self.assertEqual(row["origin"], "peer")
        self.assertEqual(row["status"], "running")
        self.assertIn("来自「盘前助手」的消息", row["user_message"])
        self.assertIn("帮我看看茅台", row["user_message"])
        self.assertEqual(visible_chat_user_text("peer", row["user_message"]), "")
        self.assertEqual(visible_chat_user_text("wake", "喝水"), "")
        self.assertEqual(visible_chat_user_text("schedule", "喝水"), "")

    def test_missing_and_disabled_targets_are_chinese(self):
        user_id, source, _target = self._seed()
        missing = json.loads(deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="不存在",
            message="你好",
            enqueue=False,
        ))
        self.assertFalse(missing["delivered"])
        self.assertIn("没有找到", missing["detail"])
        disabled = json.loads(deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="停用助手",
            message="你好",
            enqueue=False,
        ))
        self.assertIn("已停用", disabled["detail"])
        same = json.loads(deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="盘前助手",
            message="你好",
            enqueue=False,
        ))
        self.assertIn("当前这个 bot", same["detail"])
        empty = json.loads(deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="研究助手",
            message="  ",
            enqueue=False,
        ))
        self.assertIn("请写上", empty["detail"])

    def test_generic_target_resolves_or_asks(self):
        user_id, source, target = self._seed()
        only = json.loads(deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="@其他bot",
            message="在吗",
            enqueue=False,
        ))
        self.assertTrue(only["delivered"])
        self.assertEqual(only["bot_id"], target)
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled) VALUES (?, ?, '', 1)",
                (user_id, "胶囊助手"),
            )
            extra_id = int(cur.lastrowid)
        ambiguous = json.loads(deliver_peer_message(
            user_id=user_id,
            source_bot_id=source,
            target="@bot",
            message="在吗",
            enqueue=False,
        ))
        self.assertFalse(ambiguous["delivered"])
        self.assertIn("请说明要发给哪一只", ambiguous["detail"])
        self.assertNotEqual(extra_id, source)

    def test_tool_rejects_other_surfaces_and_missing_names(self):
        self.assertIn(
            "send_to_bot", bot_chat_tool_allowlist(allow_task_writes=True)
        )
        self.assertIn("send_to_bot", AUTOMATION_CHILD_DENIED_TOOLS)
        self.assertNotIn("send_to_bot", child_tools_for())
        denied = json.loads(asyncio_run(TOOL_REGISTRY["send_to_bot"].handler({
            "_surface": "expert",
            "_user_id": 1,
            "_bot_id": 1,
            "target": "研究助手",
            "message": "你好",
        })))
        self.assertEqual(denied["code"], "invalid_surface")
        self.assertIn("其他 bot", denied["detail"])
        user_id, source, _target = self._seed()
        missing = json.loads(asyncio_run(TOOL_REGISTRY["send_to_bot"].handler({
            "_surface": "mybot_local",
            "_user_id": user_id,
            "_bot_id": source,
            "target": "没有这只",
            "message": "你好",
        })))
        self.assertIn("没有找到", missing["detail"])


class InjectionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_mention_is_a_hint_not_a_tool_route(self):
        light = AsyncMock(return_value=AgentResult(answer="好"))
        decision = RouteDecision("local", "chat", "jev_demoted", (), None)
        with patch("app.mybot_models.resolve_mybot_model", return_value=SimpleNamespace(key="mybot_flash")), \
                patch("app.agent_runtime.run_agent", new=light):
            await execute_local_turn(
                decision,
                user_id=1,
                bot_id=1,
                text="@Docling 解析这个PDF",
            )
        kwargs = light.await_args.kwargs
        extra = kwargs["system_extra"]
        self.assertEqual(kwargs["role"], "invest")
        self.assertEqual(
            kwargs["tools_allowlist"],
            bot_chat_tool_allowlist(allow_task_writes=True),
        )
        self.assertNotIn("tool_choice", kwargs)
        self.assertEqual(kwargs["context"]["surface"], "mybot_local")
        self.assertEqual(light.await_args.args[1], "@Docling 解析这个PDF")
        self.assertIn("mcp_docling__", extra)
        self.assertIn("其它工具也可以用", extra)
        self.assertIn("打开连接应用", extra)
        self.assertIn("DOCLING_SERVE_URL", extra)
        hinted = load_turn_mention_hint("你好", user_id=1, bot_id=1)
        self.assertEqual(hinted, "")


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()
