# -*- coding: utf-8 -*-
"""iFund MCP：self-test、ifund_ 前缀、桥接注册、降级。"""

from __future__ import annotations

import json
import os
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
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_prompts import INVEST_SYSTEM_PROMPT  # noqa: E402
from app.agent_tools import (  # noqa: E402
    TOOL_REGISTRY,
    ToolSpec,
    _h_fund_nav,
    _ifund_normalize_args,
    _ifund_registry_name,
    _schema,
    invoke_tool,
    openai_tools,
    register_ifund_mcp,
    shutdown_ifund_mcp,
    shutdown_user_data_mcp,
)

SCRIPT = ROOT / "scripts" / "ifund_mcp.mjs"
IFUND_TOOLS = (
    "ifund_list",
    "ifund_search",
    "ifund_types",
    "ifund_detail",
    "ifund_nav",
    "ifund_holdings",
    "ifund_industry_map",
    "ifund_trade_calendar",
    "ifund_trade_dates_latest",
    "ifund_linkage",
    "ifund_health",
)
PREFIX_MAP = {
    "fund_list": "ifund_list",
    "fund_search": "ifund_search",
    "fund_types": "ifund_types",
    "fund_detail": "ifund_detail",
    "fund_nav": "ifund_nav",
    "fund_holdings": "ifund_holdings",
    "fund_industry_map": "ifund_industry_map",
    "trade_calendar": "ifund_trade_calendar",
    "trade_dates_latest": "ifund_trade_dates_latest",
    "fund_linkage": "ifund_linkage",
    "fund_ai_analyze": "ifund_ai_analyze",
    "ifund_health": "ifund_health",
}
MCP_TOOL_NAMES = {
    "fund_list",
    "fund_search",
    "fund_types",
    "fund_detail",
    "fund_nav",
    "fund_holdings",
    "fund_industry_map",
    "trade_calendar",
    "trade_dates_latest",
    "fund_linkage",
    "fund_ai_analyze",
    "ifund_health",
}


def tearDownModule():
    import asyncio

    try:
        asyncio.run(shutdown_ifund_mcp())
    except Exception:
        pass
    try:
        asyncio.run(shutdown_user_data_mcp())
    except Exception:
        pass
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db


class TestIfundMcpSelfTest(unittest.TestCase):
    def test_self_test_or_protocol_list(self):
        proc = subprocess.run(
            ["node", str(SCRIPT), "--self-test"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode == 0:
            payload = json.loads(proc.stdout.strip().splitlines()[-1])
            self.assertTrue(payload.get("ok"), payload)
            self.assertEqual(payload.get("failed"), 0, payload)
            names = {r["name"] for r in payload.get("results") or []}
            self.assertIn("ifund_health", names)
            self.assertIn("fund_list", names)
            return
        # iFund 未就绪时退化为协议级 tools/list（不打 HTTP）
        listed = _stdio_tools_list()
        names = [t["name"] for t in listed]
        self.assertEqual(set(names), MCP_TOOL_NAMES)


def _stdio_tools_list() -> list:
    import asyncio

    async def _list():
        proc = await asyncio.create_subprocess_exec(
            "node",
            str(SCRIPT),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(ROOT),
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
    return payload["result"]["tools"]


class TestIfundPrefix(unittest.TestCase):
    def test_prefix_mapping_table(self):
        for raw, expected in PREFIX_MAP.items():
            self.assertEqual(_ifund_registry_name(raw), expected, raw)
        self.assertEqual(_ifund_registry_name("fund_nav"), "ifund_nav")
        self.assertNotEqual(_ifund_registry_name("fund_nav"), "fund_nav")

    def test_normalize_ts_code_to_code(self):
        self.assertEqual(
            _ifund_normalize_args({"ts_code": "000001.OF"})["code"],
            "000001",
        )
        self.assertEqual(
            _ifund_normalize_args({"code": "000001", "ts_code": "510300.SH"})["code"],
            "000001",
        )
        self.assertNotIn("_user_id", _ifund_normalize_args({"_user_id": 15, "code": "1"}))
        self.assertEqual(
            _ifund_normalize_args({"ts_code": "011609.OF"})["code"],
            "011609",
        )


class TestIfundMcpNewTools(unittest.TestCase):
    """tools/list 新工具 + 本地 mock 覆盖归一 / 404 降级 / 最近交易日结构。"""

    def test_tools_list_includes_new_names(self):
        names = {t["name"] for t in _stdio_tools_list()}
        self.assertIn("trade_dates_latest", names)
        self.assertIn("fund_linkage", names)
        self.assertEqual(names, MCP_TOOL_NAMES)

    def test_fund_linkage_normalize_and_404_and_trade_dates(self):
        import http.server
        import socket
        import threading

        class _Handler(http.server.BaseHTTPRequestHandler):
            seen_paths: list[str] = []

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                _Handler.seen_paths.append(path)
                if path == "/api/trade-dates/latest":
                    self._json(200, {"trade_date": "2026-08-28"})
                    return
                if path == "/api/fund/011609/linkage":
                    self._json(
                        200,
                        {
                            "confidence": "high",
                            "etf_code": "588080",
                            "etf_name": "科创50ETF易方达",
                            "fund_code": "011609",
                            "matched_by": "name_company_index",
                        },
                    )
                    return
                if path.endswith("/linkage"):
                    self._json(404, {"detail": "Not Found"})
                    return
                self._json(404, {"detail": "Not Found"})

            def _json(self, status, body):
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args):
                return

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
        sock.close()
        server = http.server.HTTPServer((host, port), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        env = {
            **os.environ,
            "IFUND_BASE_URL": f"http://{host}:{port}",
            "IFUND_MCP_TIMEOUT_MS": "3000",
        }
        try:
            hit = _eval_tool("fund_linkage", {"ts_code": "011609.OF"}, env)
            self.assertEqual(hit["code"], 0, hit)
            data = (hit["body"] or {}).get("data") or {}
            self.assertEqual(data.get("etf_code"), "588080")
            self.assertEqual((hit["body"] or {}).get("source"), "iFund")
            self.assertEqual((hit["body"] or {}).get("human_label"), "iFund 基金数据")
            self.assertIn("/api/fund/011609/linkage", _Handler.seen_paths)

            miss = _eval_tool("fund_linkage", {"code": "000001"}, env)
            self.assertEqual(miss["code"], 0, miss)
            self.assertEqual(
                (miss["body"] or {}).get("error"),
                "该基金无 ETF 血缘（非指数联接基金）",
            )
            self.assertNotIn("status", miss["body"] or {})
            miss_text = miss.get("raw") or ""
            self.assertNotIn("404", miss_text)
            self.assertNotIn("Not Found", miss_text)

            latest = _eval_tool("trade_dates_latest", {}, env)
            self.assertEqual(latest["code"], 0, latest)
            payload = latest["body"] or {}
            self.assertEqual(payload.get("source"), "iFund")
            self.assertEqual(payload.get("human_label"), "iFund 基金数据")
            self.assertEqual((payload.get("data") or {}).get("trade_date"), "2026-08-28")
        finally:
            server.shutdown()
            server.server_close()


def _eval_tool(name: str, args: dict, env: dict) -> dict:
    proc = subprocess.run(
        ["node", str(SCRIPT), "--eval-tool", name, json.dumps(args, ensure_ascii=False)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )
    raw = (proc.stdout or "").strip()
    line = raw.splitlines()[-1] if raw else ""
    try:
        body = json.loads(line) if line else {}
    except json.JSONDecodeError:
        body = {}
    return {"code": proc.returncode, "body": body, "raw": raw, "stderr": proc.stderr}


class TestIfundMcpBridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await shutdown_ifund_mcp()
        ok = await register_ifund_mcp()
        self.assertTrue(ok, "register_ifund_mcp 应成功注入工具")

    async def asyncTearDown(self):
        await shutdown_ifund_mcp()
        await shutdown_user_data_mcp()

    async def test_registry_has_ifund_tools_and_keeps_fund_nav(self):
        for name in IFUND_TOOLS:
            self.assertIn(name, TOOL_REGISTRY, name)
            spec = TOOL_REGISTRY[name]
            self.assertIn("本地 iFund 基金数据", spec.description)
            self.assertIn("免 Tushare 频控", spec.description)
            self.assertIn("基金查询优先用本组", spec.description)

        self.assertIn("fund_nav", TOOL_REGISTRY)
        self.assertIs(TOOL_REGISTRY["fund_nav"].handler, _h_fund_nav)
        self.assertNotIn("本地 iFund", TOOL_REGISTRY["fund_nav"].description)
        ai_spec = TOOL_REGISTRY["ifund_ai_analyze"]
        self.assertEqual(ai_spec.access, "write")
        self.assertTrue(ai_spec.external)
        self.assertEqual(ai_spec.credential_scope, "ifund")
        self.assertIn("非只读", ai_spec.description)
        self.assertIn("自动化", ai_spec.description)

        names = [t["function"]["name"] for t in openai_tools()]
        self.assertIn("ifund_holdings", names)
        self.assertIn("fund_nav", names)

    async def test_bridge_failure_does_not_break_other_tools(self):
        await shutdown_ifund_mcp()
        from unittest.mock import patch

        with patch(
            "asyncio.create_subprocess_exec",
            side_effect=OSError("spawn blocked"),
        ):
            ok = await register_ifund_mcp()
            self.assertFalse(ok)
        self.assertNotIn("ifund_holdings", TOOL_REGISTRY)
        self.assertIn("fund_nav", TOOL_REGISTRY)
        text = await invoke_tool("agim_now", {})
        payload = json.loads(text)
        self.assertEqual(payload.get("tz"), "Asia/Shanghai")

    async def test_ai_analyze_is_denied_for_automation_child(self):
        text = await invoke_tool(
            "ifund_ai_analyze",
            {"codes": "000001"},
            context={"_agent_role": "automation_child"},
        )
        payload = json.loads(text)
        self.assertEqual(payload.get("status"), 403)
        self.assertEqual(payload.get("error"), "ifund_non_readonly_automation_denied")

    async def test_prefix_skips_existing_registry_name(self):
        await shutdown_ifund_mcp()

        async def sentinel(_args):
            return "KEEP"

        TOOL_REGISTRY["ifund_list"] = ToolSpec(
            name="ifund_list",
            description="preexisting",
            schema=_schema({}),
            handler=sentinel,
        )
        try:
            ok = await register_ifund_mcp()
            self.assertTrue(ok)
            self.assertIs(TOOL_REGISTRY["ifund_list"].handler, sentinel)
            self.assertIn("ifund_nav", TOOL_REGISTRY)
            self.assertIs(TOOL_REGISTRY["fund_nav"].handler, _h_fund_nav)
        finally:
            current = TOOL_REGISTRY.get("ifund_list")
            if current is not None and current.handler is sentinel:
                TOOL_REGISTRY.pop("ifund_list", None)


class TestInvestPromptIfundRule(unittest.TestCase):
    def test_prompt_defers_fund_routing_to_runtime_tool_catalog(self):
        for fixed_name in (
            "ifund_nav",
            "ifund_detail",
            "ifund_holdings",
            "ifund_industry_map",
            "ifund_list",
            "ifund_search",
            "fund_nav",
            "etf_daily",
        ):
            self.assertNotIn(fixed_name, INVEST_SYSTEM_PROMPT)
        self.assertIn("运行时目录与工具 schema 为准", INVEST_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
