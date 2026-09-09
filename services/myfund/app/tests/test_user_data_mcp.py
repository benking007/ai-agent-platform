# -*- coding: utf-8 -*-
"""用户自选数据 MCP：self-test、user_id 隔离、agent 桥接。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_udb = os.environ.get("MYFUND_USERDATA_DB")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_USERDATA_DB"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_tools import (  # noqa: E402
    TOOL_REGISTRY,
    invoke_tool,
    openai_tools,
    register_user_data_mcp,
    shutdown_ifund_mcp,
    shutdown_user_data_mcp,
)
from app.agent_prompts import INVEST_SYSTEM_PROMPT, resolve_system_prompt

PY = str(ROOT / ".venv" / "bin" / "python")
if not Path(PY).is_file():
    PY = sys.executable
SCRIPT = ROOT / "scripts" / "user_data_mcp.py"


def _seed_watchlist_db(path: str) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS watchlist_group (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0,
            sort INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS watchlist_item (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL,
            symbol TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            market TEXT,
            exchange TEXT,
            group_id INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        DELETE FROM watchlist_item;
        DELETE FROM watchlist_group;
        """
    )
    conn.execute(
        "INSERT INTO watchlist_group (id, user_id, name, is_default, sort) "
        "VALUES (1, 15, '默认', 1, 0), (2, 98, '默认', 1, 0)"
    )
    for symbol, name in (
        ("000001", "华夏成长混合"),
        ("588000", "科创50ETF华夏"),
        ("000628", "大成高鑫股票A"),
    ):
        conn.execute(
            "INSERT INTO watchlist_item "
            "(user_id, type, symbol, name, market, exchange, group_id) "
            "VALUES (15, 'fund', ?, ?, 'CN', 'OF', 1)",
            (symbol, name),
        )
    conn.execute(
        "INSERT INTO watchlist_item "
        "(user_id, type, symbol, name, market, exchange, group_id) "
        "VALUES (15, 'stock', '600519', '贵州茅台', 'CN', 'XSHG', 1)"
    )
    conn.execute(
        "INSERT INTO watchlist_item "
        "(user_id, type, symbol, name, market, exchange, group_id) "
        "VALUES (98, 'fund', '999999', '别人的基金', 'CN', 'OF', 2)"
    )
    conn.commit()
    conn.close()


def tearDownModule():
    import asyncio

    try:
        asyncio.run(shutdown_user_data_mcp())
    except Exception:
        pass
    try:
        asyncio.run(shutdown_ifund_mcp())
    except Exception:
        pass
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_udb is None:
        os.environ.pop("MYFUND_USERDATA_DB", None)
    else:
        os.environ["MYFUND_USERDATA_DB"] = _prev_udb


class TestUserDataMcpSelfTest(unittest.TestCase):
    def test_self_test_memory_db(self):
        proc = subprocess.run(
            [PY, str(SCRIPT), "--self-test"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual(payload.get("failed"), 0, payload)
        names = {r["name"] for r in payload.get("results") or []}
        self.assertIn("watchlist_groups", names)
        self.assertIn("watchlist_list", names)
        self.assertIn("watchlist_funds", names)
        self.assertIn("missing_user_id", names)


class TestUserDataMcpIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _seed_watchlist_db(_db.name)

    def _eval(self, name: str, args: dict, timeout=15):
        proc = subprocess.run(
            [PY, str(SCRIPT), "--eval-tool", name, json.dumps(args)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "MYFUND_USERDATA_DB": _db.name, "DB_ENGINE": "sqlite"},
        )
        text = (
            (proc.stdout or "").strip().splitlines()[-1] if proc.stdout.strip() else ""
        )
        return proc.returncode, json.loads(text) if text else {}

    def test_user_15_funds_hidden_from_98(self):
        code, body = self._eval("watchlist_funds", {"user_id": 15})
        self.assertEqual(code, 0, body)
        symbols = {it["symbol"] for it in body.get("items") or []}
        self.assertIn("000001", symbols)
        self.assertIn("588000", symbols)
        self.assertNotIn("999999", symbols)
        self.assertEqual(body.get("user_id"), 15)

        code98, body98 = self._eval("watchlist_funds", {"user_id": 98})
        self.assertEqual(code98, 0, body98)
        symbols98 = {it["symbol"] for it in body98.get("items") or []}
        self.assertIn("999999", symbols98)
        self.assertNotIn("000001", symbols98)
        self.assertEqual(body98.get("user_id"), 98)

    def test_list_type_and_groups(self):
        code, body = self._eval("watchlist_list", {"user_id": 15, "type": "fund"})
        self.assertEqual(code, 0, body)
        symbols = {it["symbol"] for it in body.get("items") or []}
        self.assertIn("000001", symbols)
        self.assertNotIn("600519", symbols)
        self.assertNotIn("999999", symbols)

        gcode, groups = self._eval("watchlist_groups", {"user_id": 15})
        self.assertEqual(gcode, 0, groups)
        self.assertGreaterEqual(groups.get("count") or 0, 1)
        default = next(g for g in groups["groups"] if g["name"] == "默认")
        self.assertGreaterEqual(int(default["item_count"]), 4)

        other = self._eval("watchlist_groups", {"user_id": 15})
        other_ids = {g["id"] for g in other[1].get("groups") or []}
        # user 15 的分组里不应出现 user 98 的组 id=2
        self.assertNotIn(2, other_ids)

    def test_missing_and_invalid_user_id(self):
        code, body = self._eval("watchlist_funds", {})
        self.assertNotEqual(code, 0)
        self.assertIn("user_id", str(body.get("error") or ""))

        code0, body0 = self._eval("watchlist_list", {"user_id": 0})
        self.assertNotEqual(code0, 0)
        self.assertIn("user_id", str(body0.get("error") or ""))

    def test_no_write_tools(self):
        # 协议握手：tools/list 仅三只读工具
        import asyncio

        async def _list():
            proc = await asyncio.create_subprocess_exec(
                PY,
                str(SCRIPT),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(ROOT),
                env={**os.environ, "MYFUND_USERDATA_DB": _db.name, "DB_ENGINE": "sqlite"},
            )
            assert proc.stdin and proc.stdout
            proc.stdin.write(
                b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            )
            await proc.stdin.drain()
            await proc.stdout.readline()
            proc.stdin.write(
                b'{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}\n'
            )
            await proc.stdin.drain()
            raw = await proc.stdout.readline()
            proc.terminate()
            await proc.wait()
            return json.loads(raw)

        payload = asyncio.run(_list())
        names = [t["name"] for t in payload["result"]["tools"]]
        self.assertEqual(
            set(names),
            {"watchlist_groups", "watchlist_list", "watchlist_funds"},
        )
        blob = json.dumps(payload)
        self.assertNotRegex(blob, r"watchlist_(add|update|delete|write|remove)")


class TestUserDataMcpBridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        _seed_watchlist_db(_db.name)
        await shutdown_user_data_mcp()
        ok = await register_user_data_mcp(db_path=_db.name)
        self.assertTrue(ok, "register_user_data_mcp 应成功注入工具")

    async def asyncTearDown(self):
        await shutdown_user_data_mcp()
        await shutdown_ifund_mcp()

    async def test_registry_has_watchlist_tools(self):
        for name in ("watchlist_groups", "watchlist_list", "watchlist_funds"):
            self.assertIn(name, TOOL_REGISTRY)
            spec = TOOL_REGISTRY[name]
            self.assertIn("用户自选数据", spec.description)
            props = (spec.schema.get("parameters") or {}).get("properties") or {}
            self.assertNotIn("user_id", props)

        names = [t["function"]["name"] for t in openai_tools()]
        self.assertIn("watchlist_funds", names)

    async def test_invoke_watchlist_funds_user_15(self):
        text = await invoke_tool(
            "watchlist_funds",
            {"_user_id": 15},
        )
        body = json.loads(text)
        self.assertTrue(body.get("ok"), body)
        symbols = {it["symbol"] for it in body.get("items") or []}
        self.assertIn("000001", symbols)
        self.assertIn("588000", symbols)
        self.assertIn("000628", symbols)
        self.assertNotIn("999999", symbols)

    async def test_context_user_id_overrides_spoofed_arg(self):
        text = await invoke_tool(
            "watchlist_funds",
            {"user_id": 98},
            context={"user_id": 15},
        )
        body = json.loads(text)
        symbols = {it["symbol"] for it in body.get("items") or []}
        self.assertIn("000001", symbols)
        self.assertNotIn("999999", symbols)
        self.assertEqual(body.get("user_id"), 15)

    async def test_user_15_cannot_read_user_98_via_context(self):
        text15 = await invoke_tool("watchlist_list", {}, context={"user_id": 15})
        text98 = await invoke_tool("watchlist_list", {}, context={"user_id": 98})
        s15 = {it["symbol"] for it in json.loads(text15).get("items") or []}
        s98 = {it["symbol"] for it in json.loads(text98).get("items") or []}
        self.assertIn("000001", s15)
        self.assertNotIn("999999", s15)
        self.assertIn("999999", s98)
        self.assertNotIn("000001", s98)

    async def test_bridge_failure_does_not_break_other_tools(self):
        await shutdown_user_data_mcp()
        from unittest.mock import patch

        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=OSError("spawn blocked"),
        ):
            ok = await register_user_data_mcp(db_path=_db.name)
            self.assertFalse(ok)
        text = await invoke_tool("agim_now", {})
        payload = json.loads(text)
        self.assertEqual(payload.get("tz"), "Asia/Shanghai")


class TestInvestPromptWatchlistRule(unittest.TestCase):
    def test_watchlist_behavior_rule_has_one_runtime_source(self):
        self.assertNotIn("watchlist_funds", INVEST_SYSTEM_PROMPT)
        self.assertNotIn("watchlist_list", INVEST_SYSTEM_PROMPT)
        self.assertNotIn("watchlist_groups", INVEST_SYSTEM_PROMPT)
        self.assertNotIn("我的自选", INVEST_SYSTEM_PROMPT)

        prompt = resolve_system_prompt("invest")
        self.assertIn("R1｜自选范围解析", prompt)
        self.assertIn("系统确定性注入的已解析范围", prompt)
        self.assertIn("不要向用户索要已在清单里的标的", prompt)


if __name__ == "__main__":
    unittest.main()
