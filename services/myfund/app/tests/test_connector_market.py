# -*- coding: utf-8 -*-
"""连接器市场：目录、用户级 CRUD、fin-data 优先、凭证不外泄。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_KEY_ENC_KEY"] = "connector-test-key-0123456789"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["JWT_SECRET"] = "connector-test-jwt-secret-not-production"

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.agent_runtime import _run_handler, _trace_tool_call  # noqa: E402
from app.auth import get_current_user  # noqa: E402
from app.connector_market import (  # noqa: E402
    FINDATA_PRIORITY_NOTE,
    apply_turn_tools,
    disconnect_user,
    ensure_connector_schema,
    merge_user_mcp_tools,
    redact_text,
    redact_trace_value,
    reset_connector_runtime,
    set_mcp_transport,
    tushare_overlaps_builtin,
)
from app.connector_mcp import bearer_mcp_url, official_mcp_url, parse_mcp_body  # noqa: E402
from app.connector_routes import router  # noqa: E402
from app.db import get_conn, table_columns  # noqa: E402
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES  # noqa: E402
from app.schema_sqlite import SCHEMA  # noqa: E402
from app.secret_store import decrypt_secret, encryption_enabled  # noqa: E402

TOKEN_A = "TUSHARETESTTOKENAAAAAA"
TOKEN_B = "TUSHARETESTTOKENBBBBBB"
_SCHEMA = {
    "type": "object",
    "properties": {"ts_code": {"type": "string"}},
}


def _tools(*names: str) -> list[dict]:
    return [
        {
            "name": name,
            "description": f"desc {name}",
            "inputSchema": _SCHEMA,
        }
        for name in names
    ]


class _ScriptedTransport:
    def __init__(self, tools: list[dict], *, call_text: str = "ok") -> None:
        self.tools = tools
        self.call_text = call_text
        self.calls: list[tuple[str, str, dict, bytes | None]] = []

    def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
        self.calls.append((method, url, dict(headers), body))
        if method == "DELETE":
            return 200, {}, b""
        payload = json.loads(body.decode())
        rpc = payload.get("method")
        if rpc == "initialize":
            result = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"protocolVersion": "2025-03-26", "capabilities": {}},
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        if rpc == "notifications/initialized":
            return 202, {}, b""
        if rpc == "tools/list":
            result = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"tools": self.tools},
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        if rpc == "tools/call":
            result = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {
                    "content": [{"type": "text", "text": self.call_text}],
                    "isError": False,
                },
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        return 400, {}, b'{"error":"unexpected"}'


def _client(user_id: int) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: {"id": user_id, "username": "u"}
    return TestClient(app)


class ConnectorMarketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.assertTrue(encryption_enabled())
        with get_conn() as conn:
            conn.execute("DROP TABLE IF EXISTS connector_oauth_state")
            conn.execute("DROP TABLE IF EXISTS user_connection")
            conn.execute("DROP TABLE IF EXISTS connector_catalog")
            ensure_connector_schema(conn)
        reset_connector_runtime()

    def tearDown(self) -> None:
        reset_connector_runtime()

    def test_catalog_seed_and_schema(self) -> None:
        with get_conn() as conn:
            catalog_cols = table_columns(conn, "connector_catalog")
            connection_cols = table_columns(conn, "user_connection")
            row = conn.execute(
                "SELECT category, transport, auth, endpoint_url, availability "
                "FROM connector_catalog WHERE slug = 'tushare'"
            ).fetchone()
        self.assertIn("category", catalog_cols)
        self.assertIn("credential_enc", connection_cols)
        self.assertEqual(row["category"], "投研数据")
        self.assertEqual(row["transport"], "http")
        self.assertEqual(row["auth"], "token")
        self.assertEqual(row["availability"], "available")
        self.assertEqual(row["endpoint_url"], "https://api.tushare.pro/mcp/")
        self.assertNotIn("token=", row["endpoint_url"])
        self.assertIn("user_connection", MYSQL_TABLES)
        self.assertIn("connector_catalog", MYSQL_TABLES)
        self.assertIn("connector_oauth_state", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS connector_catalog", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS connector_catalog", MYSQL_SCHEMA)
        client = _client(1)
        body = client.get("/api/connectors/catalog").json()
        slugs = {item["slug"]: item for item in body["items"]}
        self.assertEqual(slugs["tushare"]["category"], "投研数据")
        self.assertEqual(slugs["tushare"]["auth"], "token")
        self.assertEqual(slugs["dingtalk"]["availability"], "available")
        self.assertEqual(slugs["dingtalk"]["name"], "钉钉办公")
        self.assertEqual(slugs["dingtalk"]["category"], "办公协作")
        self.assertEqual(slugs["dingdoc"]["auth"], "oauth")
        self.assertEqual(slugs["dingtable"]["category"], "办公协作")
        self.assertEqual(slugs["google"]["name"], "Google Drive")
        self.assertEqual(slugs["google"]["availability"], "available")
        self.assertEqual(slugs["gsheets"]["auth"], "oauth")
        self.assertEqual(slugs["tavily"]["auth"], "api_key")
        self.assertEqual(slugs["tavily"]["availability"], "available")
        self.assertEqual(slugs["docling"]["availability"], "available")
        self.assertEqual(slugs["docling"]["auth"], "platform")
        self.assertEqual(slugs["files"]["availability"], "available")
        self.assertEqual(slugs["ledger"]["category"], "投研数据")
        self.assertEqual(slugs["fmp"]["auth"], "api_key")
        self.assertEqual(slugs["yingmi"]["name"], "盈米基金")
        self.assertEqual(slugs["yingmi"]["category"], "投研数据")
        self.assertEqual(slugs["yingmi"]["auth"], "api_key")
        self.assertEqual(slugs["yingmi"]["availability"], "available")
        self.assertEqual(slugs["yingmi"]["transport"], "http")
        self.assertIn("ai.yingmi.com", slugs["yingmi"]["credential_hint"])
        self.assertIn("Qieman-MCP", slugs["yingmi"]["docs_url"])
        self.assertNotIn("endpoint_url", slugs["yingmi"])
        self.assertNotIn("apiKey", slugs["yingmi"]["summary"])
        self.assertEqual(slugs["pandadata"]["name"], "PandaData")
        self.assertEqual(slugs["pandadata"]["category"], "投研数据")
        self.assertEqual(slugs["pandadata"]["auth"], "oauth")
        self.assertEqual(slugs["pandadata"]["availability"], "available")
        self.assertIn("登录授权", slugs["pandadata"]["credential_hint"])
        self.assertIn("pandaaiquant.com/docs/data", slugs["pandadata"]["docs_url"])
        self.assertFalse(slugs["pandadata"]["paste_url"])
        self.assertNotIn("endpoint_url", slugs["pandadata"])
        self.assertEqual(slugs["gmail"]["auth"], "oauth")
        self.assertEqual(slugs["gmail"]["availability"], "stub")
        self.assertNotIn("email", slugs)
        for slug, name in (
            ("qqmail", "QQ 邮箱"),
            ("netease", "网易邮箱（163 / 126 / yeah）"),
            ("gmailbox", "Gmail"),
            ("outlook", "Outlook / Hotmail"),
            ("sinamail", "新浪邮箱"),
            ("sohumail", "搜狐邮箱"),
        ):
            card = slugs[slug]
            self.assertEqual(card["name"], name)
            self.assertEqual(card["auth"], "authcode")
            self.assertEqual(card["transport"], "facade")
            self.assertEqual(card["availability"], "available")
            self.assertEqual(card["credential_form"], "email_authcode")
            self.assertEqual(card["providers"], [])
        self.assertIn("授权码", slugs["qqmail"]["credential_hint"])
        self.assertIn("163", slugs["netease"]["credential_hint"])
        self.assertIn("应用专用密码", slugs["gmailbox"]["credential_hint"])
        self.assertIn("邮箱", slugs["gmail"]["credential_hint"])
        self.assertEqual(slugs["notion"]["transport"], "http")
        self.assertEqual(slugs["github"]["availability"], "available")
        self.assertNotIn("endpoint_url", slugs["tushare"])
        self.assertNotIn("credential_enc", slugs["tushare"])
        self.assertIn("doc_id=463", slugs["tushare"]["docs_url"])
        self.assertEqual(slugs["tushare"]["auth_url"], "")
        self.assertIn("MCP Server", slugs["tushare"]["credential_hint"])
        self.assertEqual(slugs["dingtalk"]["auth"], "oauth")
        self.assertTrue(slugs["dingtalk"]["paste_url"])
        self.assertTrue(slugs["dingdoc"]["paste_url"])
        self.assertIn("登录授权", slugs["dingtalk"]["credential_hint"])
        self.assertNotIn("DINGTALK_OAUTH", slugs["dingtalk"]["credential_hint"])
        self.assertNotIn("组织授权", slugs["dingtalk"]["summary"])
        self.assertIn("登录授权", slugs["gmail"]["credential_hint"])
        self.assertFalse(slugs["google"]["paste_url"])
        self.assertEqual(slugs["gmail"]["install_group"], "google")
        self.assertEqual(slugs["google"]["install_group"], "google")
        self.assertEqual(slugs["gsheets"]["install_group"], "google")
        self.assertNotIn("install_group", slugs["dingtalk"])
        self.assertNotIn("install_group", slugs["notion"])
        self.assertNotIn("gcontacts", slugs)
        self.assertNotIn("gcalendar", slugs)

    def test_official_tushare_url_and_sse_parser(self) -> None:
        self.assertEqual(
            official_mcp_url("https://api.tushare.pro/mcp/", "abc"),
            "https://api.tushare.pro/mcp/?token=abc",
        )
        self.assertEqual(
            official_mcp_url("https://api.tushare.pro/mcp/token=stale", "abc"),
            "https://api.tushare.pro/mcp/?token=abc",
        )
        self.assertNotIn(
            "/mcp/token=",
            official_mcp_url("https://api.tushare.pro/mcp/", "abc"),
        )
        self.assertEqual(
            bearer_mcp_url("https://mcp.tavily.com/mcp/?tavilyApiKey=secret"),
            "https://mcp.tavily.com/mcp/",
        )
        self.assertEqual(
            bearer_mcp_url("https://stargate.yingmi.com/mcp/v2?apiKey=secret"),
            "https://stargate.yingmi.com/mcp/v2",
        )
        parsed = parse_mcp_body(
            "text/event-stream",
            b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n\n',
        )
        self.assertEqual(parsed["result"]["ok"], True)

    def test_connection_crud_is_user_scoped_and_encrypted(self) -> None:
        transport = _ScriptedTransport(_tools("income", "daily", "fund_nav"))
        set_mcp_transport(transport)
        alice = _client(7)
        bob = _client(8)
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            created = alice.post(
                "/api/connectors/connections",
                json={"slug": "tushare", "token": TOKEN_A},
            )
        self.assertEqual(created.status_code, 200, created.text)
        payload = created.json()
        self.assertEqual(payload["slug"], "tushare")
        self.assertTrue(payload["connected"])
        self.assertEqual(payload["tool_count"], 1)
        self.assertEqual(payload["connected_count"], 1)
        self.assertNotIn(TOKEN_A, created.text)
        self.assertNotIn(TOKEN_A, "\n".join(logs.output))
        with get_conn() as conn:
            row = conn.execute(
                "SELECT credential_enc, tools_json, session_id FROM user_connection "
                "WHERE user_id = 7"
            ).fetchone()
        sealed = row["credential_enc"]
        self.assertTrue(sealed.startswith("enc:v1:"))
        self.assertNotIn(TOKEN_A, sealed)
        self.assertNotIn(TOKEN_A, row["tools_json"])
        self.assertEqual(decrypt_secret(sealed), TOKEN_A)
        self.assertEqual(bob.get("/api/connectors/connections").json()["items"], [])
        self.assertEqual(bob.delete("/api/connectors/connections/tushare").status_code, 404)
        self.assertEqual(alice.get("/api/connectors/connections").json()["connected_count"], 1)
        gone = alice.delete("/api/connectors/connections/tushare")
        self.assertEqual(gone.status_code, 200)
        self.assertEqual(gone.json()["connected_count"], 0)
        self.assertEqual(alice.get("/api/connectors/connections").json()["items"], [])
        with get_conn() as conn:
            left = conn.execute("SELECT id FROM user_connection").fetchall()
        self.assertEqual(list(left), [])

    def test_failed_connect_does_not_store_token(self) -> None:
        seen: list[str] = []

        def boom(method, url, headers, body, timeout):  # noqa: ANN001
            seen.append(url)
            raw = f"down {url}".encode()
            return 500, {"Content-Type": "text/plain"}, raw

        set_mcp_transport(boom)
        response = _client(3).post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": TOKEN_A},
        )
        self.assertEqual(response.status_code, 502)
        self.assertNotIn(TOKEN_A, response.text)
        self.assertNotIn("token=", response.text)
        self.assertNotIn("missing_token", response.text)
        self.assertIn("暂时不可用", response.text)
        self.assertTrue(seen)
        self.assertIn(f"?token={TOKEN_A}", seen[0])
        self.assertNotIn("/mcp/token=", seen[0])
        with get_conn() as conn:
            rows = conn.execute("SELECT id FROM user_connection").fetchall()
        self.assertEqual(list(rows), [])

    def test_missing_token_and_invalid_key_are_chinese(self) -> None:
        def missing(method, url, headers, body, timeout):  # noqa: ANN001
            self.assertIn(f"?token={TOKEN_A}", url)
            self.assertNotIn("/mcp/token=", url)
            return 401, {"Content-Type": "application/json"}, b'{"error": "missing_token"}'

        set_mcp_transport(missing)
        missing_resp = _client(41).post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": TOKEN_A},
        )
        self.assertEqual(missing_resp.status_code, 400)
        self.assertIn("没有收到 MCP key", missing_resp.text)
        self.assertNotIn("missing_token", missing_resp.text)
        self.assertNotIn(TOKEN_A, missing_resp.text)

        class _BadKey(_ScriptedTransport):
            def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
                if method != "DELETE" and body and b"tools/call" in body:
                    result = {
                        "jsonrpc": "2.0",
                        "id": json.loads(body.decode())["id"],
                        "result": {
                            "content": [{
                                "type": "text",
                                "text": "tushare API 错误 [40101]: 您的token不对，请确认。",
                            }],
                            "isError": True,
                        },
                    }
                    return 200, {"Content-Type": "application/json"}, json.dumps(result).encode()
                return super().__call__(method, url, headers, body, timeout)

        set_mcp_transport(_BadKey(_tools("income", "trade_cal")))
        invalid = _client(42).post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": TOKEN_B},
        )
        self.assertEqual(invalid.status_code, 400, invalid.text)
        self.assertIn("MCP key 无效", invalid.text)
        self.assertNotIn("40101", invalid.text)
        self.assertNotIn("missing_token", invalid.text)
        self.assertNotIn(TOKEN_B, invalid.text)
        with get_conn() as conn:
            rows = conn.execute("SELECT id FROM user_connection").fetchall()
        self.assertEqual(list(rows), [])

        class _NoPermission(_ScriptedTransport):
            def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
                if method != "DELETE" and body and b"tools/call" in body:
                    result = {
                        "jsonrpc": "2.0",
                        "id": json.loads(body.decode())["id"],
                        "result": {
                            "content": [{
                                "type": "text",
                                "text": "抱歉，您没有接口访问权限",
                            }],
                            "isError": True,
                        },
                    }
                    return 200, {"Content-Type": "application/json"}, json.dumps(result).encode()
                return super().__call__(method, url, headers, body, timeout)

        set_mcp_transport(_NoPermission(_tools("income")))
        allowed = _client(43).post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": TOKEN_A},
        )
        self.assertEqual(allowed.status_code, 200, allowed.text)
        self.assertTrue(allowed.json()["connected"])

    def test_stub_and_bad_token_rejected(self) -> None:
        client = _client(4)
        stub = client.post(
            "/api/connectors/connections",
            json={"slug": "dingtalk", "token": TOKEN_A},
        )
        self.assertEqual(stub.status_code, 400)
        self.assertNotIn(TOKEN_A, stub.text)
        bad = client.post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": "short"},
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn("格式不正确", bad.text)
        self.assertNotIn("short", bad.text)

    def test_findata_priority_on_mybot_and_expert_only(self) -> None:
        self.assertTrue(tushare_overlaps_builtin("daily"))
        self.assertTrue(tushare_overlaps_builtin("get_daily"))
        self.assertTrue(tushare_overlaps_builtin("fund_nav_adj"))
        self.assertTrue(tushare_overlaps_builtin("rt_k"))
        self.assertFalse(tushare_overlaps_builtin("income"))
        self.assertFalse(tushare_overlaps_builtin("index_daily"))
        self.assertTrue(tushare_overlaps_builtin("BatchGetFundNavHistory"))
        self.assertTrue(tushare_overlaps_builtin("BatchGetFundsDetail"))
        self.assertTrue(tushare_overlaps_builtin("get_stock_daily"))
        self.assertFalse(tushare_overlaps_builtin("SearchFunds"))
        self.assertFalse(tushare_overlaps_builtin("GetFundDiagnosis"))
        self.assertFalse(tushare_overlaps_builtin("call_pandadata"))
        names = [
            "daily",
            "pro_bar",
            "daily_basic",
            "fund_nav",
            "fund_basic",
            "fund_daily",
            "get_daily",
            "rt_min",
            "income",
            "get_income",
            "index_daily",
            "margin_detail",
        ]
        names.extend(f"zz_gap_{index:02d}" for index in range(70))
        transport = _ScriptedTransport(
            _tools(*names),
            call_text=f"nav {TOKEN_A}",
        )
        set_mcp_transport(transport)
        created = _client(11).post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": TOKEN_A},
        )
        self.assertEqual(created.status_code, 200, created.text)
        builtin = [
            {
                "type": "function",
                "function": {
                    "name": "kline_a_daily",
                    "description": "builtin daily",
                    "parameters": {"type": "object"},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "fund_nav",
                    "description": "builtin nav",
                    "parameters": {"type": "object"},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "mcp_tushare__income",
                    "description": "builtin wins",
                    "parameters": {"type": "object"},
                },
            },
        ]
        merged, prompt = apply_turn_tools(
            builtin,
            context={"user_id": 11, "surface": "mybot_local"},
            system_prompt="短答",
        )
        exposed = [item["function"]["name"] for item in merged]
        self.assertEqual(exposed[:3], ["kline_a_daily", "fund_nav", "mcp_tushare__income"])
        self.assertEqual(merged[1]["function"]["description"], "builtin nav")
        self.assertEqual(merged[2]["function"]["description"], "builtin wins")
        self.assertNotIn("mcp_tushare__daily", exposed)
        self.assertNotIn("mcp_tushare__fund_nav", exposed)
        self.assertNotIn("mcp_tushare__get_daily", exposed)
        self.assertIn("mcp_tushare__get_income", exposed)
        self.assertIn("mcp_tushare__index_daily", exposed)
        self.assertLessEqual(len(exposed), 3 + 64)
        self.assertIn("fin-data", prompt)
        self.assertIn(FINDATA_PRIORITY_NOTE, prompt)
        self.assertIn("Tavily", prompt)
        expert, expert_prompt = apply_turn_tools(
            builtin[:2],
            context={"user_id": 11, "surface": "expert"},
            system_prompt="专家",
        )
        expert_names = [item["function"]["name"] for item in expert]
        self.assertIn("mcp_tushare__margin_detail", expert_names)
        self.assertIn(FINDATA_PRIORITY_NOTE, expert_prompt)
        other, other_prompt = apply_turn_tools(
            builtin[:2],
            context={"user_id": 11, "surface": "automation_child"},
            system_prompt="别的",
        )
        self.assertEqual(len(other), 2)
        self.assertNotIn(FINDATA_PRIORITY_NOTE, other_prompt)
        stranger, _ = merge_user_mcp_tools(
            builtin[:2],
            user_id=99,
            surface="expert",
        )
        self.assertEqual(
            [item["function"]["name"] for item in stranger],
            ["kline_a_daily", "fund_nav"],
        )

    def test_yingmi_api_key_header_and_overlap_filter(self) -> None:
        yingmi_key = "yingmi-test-key-0123456789"
        client = _client(51)
        missing = client.post("/api/connectors/connections", json={"slug": "yingmi", "token": ""})
        self.assertEqual(missing.status_code, 400)
        self.assertIn("API key", missing.json()["detail"])
        bad = client.post("/api/connectors/connections", json={"slug": "yingmi", "token": "short"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("盈米 AI 开放平台", bad.json()["detail"])
        self.assertNotIn("short", bad.text)
        pasted = client.post(
            "/api/connectors/connections",
            json={"slug": "pandadata", "token": yingmi_key},
        )
        self.assertEqual(pasted.status_code, 400)
        self.assertIn("登录授权", pasted.json()["detail"])
        transport = _ScriptedTransport(
            _tools(
                "BatchGetFundNavHistory",
                "BatchGetFundsDetail",
                "fund_nav",
                "get_stock_daily",
                "SearchFunds",
                "GetFundDiagnosis",
            )
        )
        set_mcp_transport(transport)
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            created = client.post(
                "/api/connectors/connections",
                json={"slug": "yingmi", "token": yingmi_key},
            )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["auth"], "api_key")
        self.assertEqual(created.json()["tool_count"], 2)
        self.assertNotIn(yingmi_key, created.text)
        self.assertNotIn(yingmi_key, "\n".join(logs.output))
        with get_conn() as conn:
            row = conn.execute(
                "SELECT endpoint_url, auth FROM connector_catalog WHERE slug = 'yingmi'"
            ).fetchone()
            sealed = conn.execute(
                "SELECT credential_enc FROM user_connection WHERE user_id = 51 AND slug = 'yingmi'"
            ).fetchone()["credential_enc"]
        self.assertEqual(row["endpoint_url"], "https://stargate.yingmi.com/mcp/v2")
        self.assertEqual(row["auth"], "api_key")
        self.assertNotIn("sse", row["endpoint_url"])
        self.assertNotIn(yingmi_key, sealed)
        self.assertTrue(sealed.startswith("enc:"))
        posts = [
            (url, headers, body)
            for method, url, headers, body in transport.calls
            if method == "POST"
        ]
        self.assertTrue(posts)
        self.assertTrue(all(url == "https://stargate.yingmi.com/mcp/v2" for url, _headers, _body in posts))
        self.assertTrue(all(headers.get("x-api-key") == yingmi_key for _url, headers, _body in posts))
        self.assertTrue(all("Authorization" not in headers for _url, headers, _body in posts))
        self.assertTrue(any(b"GetCurrentTime" in (body or b"") for _url, _headers, body in posts))
        hidden = redact_text(
            f"https://stargate.yingmi.com/mcp/v2?apiKey={yingmi_key} x-api-key: {yingmi_key}",
            [yingmi_key],
        )
        self.assertNotIn(yingmi_key, hidden)
        self.assertIn("apiKey=***", hidden)
        self.assertIn("x-api-key: ***", hidden)
        merged, prompt = apply_turn_tools(
            [],
            context={"user_id": 51, "surface": "mybot_local"},
            system_prompt="",
        )
        names = [item["function"]["name"] for item in merged]
        self.assertEqual(names, ["mcp_yingmi__GetFundDiagnosis", "mcp_yingmi__SearchFunds"])
        self.assertNotIn("mcp_yingmi__BatchGetFundNavHistory", names)
        self.assertNotIn("mcp_yingmi__fund_nav", names)
        self.assertNotIn("mcp_yingmi__get_stock_daily", names)
        self.assertIn("内置 fin-data", merged[0]["function"]["description"])
        self.assertIn("盈米", prompt)
        found = asyncio.run(
            _run_handler(
                "mcp_yingmi__SearchFunds",
                {"keyword": "蓝筹", "apiKey": yingmi_key},
                ["mcp_yingmi__SearchFunds"],
                {"user_id": 51, "surface": "mybot_local"},
            )
        )[0]
        self.assertNotIn(yingmi_key, found)
        self.assertIn(
            "未知工具",
            asyncio.run(
                _run_handler(
                    "mcp_yingmi__BatchGetFundNavHistory",
                    {},
                    ["mcp_yingmi__BatchGetFundNavHistory"],
                    {"user_id": 51, "surface": "mybot_local"},
                )
            )[0],
        )
        conn_delete = client.delete("/api/connectors/connections/yingmi")
        self.assertEqual(conn_delete.status_code, 200)
        with get_conn() as conn:
            conn.execute("DELETE FROM connector_catalog WHERE slug IN ('yingmi', 'pandadata')")
        ensure_connector_schema()
        with get_conn() as conn:
            restored = {
                row["slug"]: row["auth"]
                for row in conn.execute(
                    "SELECT slug, auth FROM connector_catalog WHERE slug IN ('yingmi', 'pandadata')"
                ).fetchall()
            }
        self.assertEqual(restored, {"yingmi": "api_key", "pandadata": "oauth"})

    def test_sessions_stay_on_the_owning_user(self) -> None:
        transport = _ScriptedTransport(_tools("income"), call_text="ok-income")
        set_mcp_transport(transport)
        self.assertEqual(
            _client(21).post(
                "/api/connectors/connections",
                json={"slug": "tushare", "token": TOKEN_A},
            ).status_code,
            200,
        )
        self.assertEqual(
            _client(22).post(
                "/api/connectors/connections",
                json={"slug": "tushare", "token": TOKEN_B},
            ).status_code,
            200,
        )
        reset_urls = [
            url for method, url, _headers, _body in transport.calls if method != "DELETE"
        ]
        transport.calls.clear()
        from app import connector_market

        connector_market._SESSIONS.clear()
        text_a, icon = asyncio.run(
            _run_handler(
                "mcp_tushare__income",
                {"ts_code": "600519.SH", "token": TOKEN_A, "_user_id": 22},
                ["mcp_tushare__income"],
                {"user_id": 21, "surface": "mybot_local"},
            )
        )
        text_b, _icon_b = asyncio.run(
            _run_handler(
                "mcp_tushare__income",
                {"ts_code": "000001.SZ"},
                ["mcp_tushare__income"],
                {"user_id": 22, "surface": "expert"},
            )
        )
        call_urls = [
            url
            for method, url, headers, body in transport.calls
            if method == "POST" and body and b"tools/call" in body
        ]
        self.assertEqual(len(call_urls), 2)
        self.assertIn(TOKEN_A, call_urls[0])
        self.assertNotIn(TOKEN_B, call_urls[0])
        self.assertIn(TOKEN_B, call_urls[1])
        self.assertNotIn(TOKEN_A, call_urls[1])
        self.assertNotIn(TOKEN_A, text_a)
        self.assertNotIn(TOKEN_B, text_b)
        self.assertEqual(icon, "🔌")
        posted = [
            json.loads(body.decode())
            for method, _url, _headers, body in transport.calls
            if method == "POST" and body and b"tools/call" in body
        ]
        self.assertNotIn("token", posted[0]["params"]["arguments"])
        self.assertNotIn("_user_id", posted[0]["params"]["arguments"])
        self.assertTrue(reset_urls)
        denied, _ = asyncio.run(
            _run_handler(
                "mcp_tushare__income",
                {},
                ["mcp_tushare__income"],
                {"user_id": 21, "surface": "automation_child"},
            )
        )
        self.assertIn("未知工具", denied)

    def test_trace_and_redact_drop_secrets(self) -> None:
        transport = _ScriptedTransport(_tools("income"))
        set_mcp_transport(transport)
        _client(31).post(
            "/api/connectors/connections",
            json={"slug": "tushare", "token": TOKEN_A},
        )
        cleaned = redact_text(
            f"https://api.tushare.pro/mcp/token={TOKEN_A} Authorization: Bearer {TOKEN_A}",
            [TOKEN_A],
        )
        self.assertNotIn(TOKEN_A, cleaned)
        self.assertIn("token=***", cleaned)
        traced = redact_trace_value(
            {"note": TOKEN_A, "url": f"token={TOKEN_A}"},
            {"user_id": 31},
        )
        self.assertNotIn(TOKEN_A, json.dumps(traced))
        seen: dict = {}

        def sink(**kwargs):
            seen.update(kwargs)

        _trace_tool_call(
            {"user_id": 31, "_trace_tool_call": sink},
            name="mcp_tushare__income",
            arguments={"note": TOKEN_A},
            output=f"price token={TOKEN_A}",
            duration_ms=1,
            status="completed",
        )
        self.assertNotIn(TOKEN_A, json.dumps(seen))
        disconnect_user(31, "tushare")


TAVILY_KEY = "tvly-testkey0123456789"
DING_SECRET = "dingtestsecretvalueXX"
GOOGLE_SECRET = "googletestsecretvalue"
ACCESS = "ya29testAccessTokenValue"
REFRESH = "refreshTokenValueXXXX"
APP_TOKEN = "app-token-value-xxxx"


def _json_response(status: int, payload: dict) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json"}, json.dumps(payload).encode()


class _Router:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, bytes | None]] = []
        self.mcp_tools = [
            {"name": "tavily-search", "description": "search the web", "inputSchema": _SCHEMA},
            {"name": "search_files", "description": "find files", "inputSchema": _SCHEMA},
            {"name": "create_file", "description": "write a file", "inputSchema": _SCHEMA},
            {"name": "get_values", "description": "read cells", "inputSchema": _SCHEMA},
            {"name": "update_values", "description": "write cells", "inputSchema": _SCHEMA},
        ]
        self.mcp_status = 200
        self.sheet_title = "测试表"
        self.advertise_register = True
        self.registers = 0

    def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
        self.calls.append((method, url, dict(headers), body))
        if method == "DELETE":
            return 200, {}, b""
        discovered = self._discover(method, url)
        if discovered is not None:
            return discovered
        if "oauth2.googleapis.com/token" in url or url.startswith("https://mcp-gw2.dingtalk.com/oauth/token"):
            return _json_response(
                200,
                {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3600},
            )
        if "userAccessToken" in url:
            return _json_response(
                200,
                {
                    "accessToken": ACCESS,
                    "refreshToken": REFRESH,
                    "expireIn": 7200,
                    "corpId": "corp1",
                },
            )
        if "/oauth2/accessToken" in url:
            return _json_response(200, {"accessToken": APP_TOKEN, "expireIn": 7200})
        if "/contact/users/me" in url:
            return _json_response(200, {"unionId": "union-1", "nick": "测试"})
        if "/calendars" in url and "/events" not in url:
            return _json_response(
                200,
                {"calendars": [{"id": "primary", "summary": "主日历", "type": "primary"}]},
            )
        if "/events" in url:
            return _json_response(
                200,
                {"events": [{"summary": "读日程", "start": {"dateTime": "2026-10-28T09:00:00+08:00"}}]},
            )
        if "tasks/query" in url:
            return _json_response(200, {"todoCards": [{"subject": "待办甲", "isDone": False}]})
        if "/blocks" in url:
            return _json_response(200, {"result": {"data": [{"paragraph": {"text": "正文甲"}}]}})
        if "/records/list" in url:
            return _json_response(200, {"records": [{"id": "r1", "fields": {"标题": "甲"}}]})
        if "/notable/" in url and "/sheets?" in url:
            return _json_response(200, {"value": [{"id": "s1", "name": "正式表"}]})
        if "/notable/" in url and "/records?" in url:
            return _json_response(200, {"value": [{"id": "new1"}]})
        if "drive/v3/about" in url:
            return _json_response(200, {"user": {"displayName": "甲"}})
        if "drive/v3/files" in url:
            return _json_response(
                200,
                {
                    "files": [
                        {
                            "id": "f1",
                            "name": "说明.txt",
                            "mimeType": "text/plain",
                            "modifiedTime": "2026-10-28T00:00:00Z",
                            "webViewLink": "https://drive.google.com/file/d/f1",
                        }
                    ]
                },
            )
        if "sheets.googleapis.com" in url and ":append" in url:
            return _json_response(200, {"updates": {"updatedRange": "测试表!A2"}})
        if "sheets.googleapis.com" in url and "/values/" in url:
            return _json_response(200, {"values": [["甲"]]})
        if "sheets.googleapis.com" in url:
            return _json_response(
                200,
                {
                    "properties": {"title": self.sheet_title},
                    "sheets": [{"properties": {"title": self.sheet_title}}],
                },
            )
        if any(host in url for host in ("drivemcp", "sheetsmcp", "gmailmcp", "mcp.tavily.com", "mcp-gw.dingtalk.com")):
            tools = None
            if "mcp-gw.dingtalk.com" in url:
                tools = [
                    {"name": "list_calendars", "description": "calendars", "inputSchema": _SCHEMA},
                    {"name": "list_events", "description": "events", "inputSchema": _SCHEMA},
                    {"name": "list_todos", "description": "todos", "inputSchema": _SCHEMA},
                    {"name": "send_message", "description": "send", "inputSchema": _SCHEMA},
                ]
            return self._mcp(body, tools)
        return 404, {"Content-Type": "application/json"}, b'{"message":"missing"}'

    def _discover(self, method: str, url: str):
        if "/.well-known/oauth-protected-resource" in url:
            if "gmailmcp" in url:
                resource = "https://gmailmcp.googleapis.com/mcp/v1"
                scopes = [
                    "https://www.googleapis.com/auth/gmail.readonly",
                    "https://www.googleapis.com/auth/gmail.compose",
                    "https://www.googleapis.com/auth/gmail.send",
                ]
                servers = ["https://accounts.google.com/"]
            elif "sheetsmcp" in url:
                resource = "https://sheetsmcp.googleapis.com/mcp/v1"
                scopes = [
                    "https://www.googleapis.com/auth/spreadsheets.readonly",
                    "https://www.googleapis.com/auth/drive.readonly",
                    "https://www.googleapis.com/auth/spreadsheets",
                ]
                servers = ["https://accounts.google.com/"]
            elif "drivemcp" in url:
                resource = "https://drivemcp.googleapis.com/mcp/v1"
                scopes = [
                    "https://www.googleapis.com/auth/drive.readonly",
                    "https://www.googleapis.com/auth/drive",
                ]
                servers = ["https://accounts.google.com/"]
            elif "aitable" in url:
                resource = "https://mcp-gw.dingtalk.com/oauth/server/aitable"
                scopes = ["user"]
                servers = ["https://mcp-gw2.dingtalk.com"]
            elif "/doc" in url:
                resource = "https://mcp-gw.dingtalk.com/oauth/server/doc"
                scopes = ["user"]
                servers = ["https://mcp-gw2.dingtalk.com"]
            else:
                resource = "https://mcp-gw.dingtalk.com/oauth/server/calendar"
                scopes = ["user"]
                servers = ["https://mcp-gw2.dingtalk.com"]
            return _json_response(
                200,
                {"authorization_servers": servers, "resource": resource, "scopes_supported": scopes},
            )
        if "/.well-known/oauth-authorization-server" in url:
            if "mcp-gw2" in url:
                payload = {
                    "issuer": "https://mcp-gw2.dingtalk.com",
                    "authorization_endpoint": "https://mcp-gw2.dingtalk.com/oauth/authorize",
                    "token_endpoint": "https://mcp-gw2.dingtalk.com/oauth/token",
                    "registration_endpoint": "https://mcp-gw2.dingtalk.com/oauth/register",
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": ["none"],
                    "scopes_supported": ["user"],
                }
            else:
                payload = {
                    "issuer": "https://accounts.google.com",
                    "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_endpoint": "https://oauth2.googleapis.com/token",
                    "registration_endpoint": "https://oauth2.googleapis.com/register",
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": ["none"],
                }
            if not self.advertise_register:
                payload.pop("registration_endpoint", None)
            return _json_response(200, payload)
        if method == "POST" and url.rstrip("/").endswith("/register"):
            self.registers += 1
            return _json_response(201, {"client_id": "dyn-mcp-client"})
        return None

    def _mcp(self, body: bytes | None, tools: list[dict] | None = None):
        if self.mcp_status >= 400:
            return self.mcp_status, {"Content-Type": "application/json"}, b'{"error":"nope"}'
        payload = json.loads(body.decode())
        rpc = payload.get("method")
        if rpc == "initialize":
            result = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"protocolVersion": "2025-03-26", "capabilities": {}},
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        if rpc == "notifications/initialized":
            return 202, {}, b""
        if rpc == "tools/list":
            result = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"tools": tools if tools is not None else self.mcp_tools},
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        if rpc == "tools/call":
            result = {
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"content": [{"type": "text", "text": "mcp-body"}], "isError": False},
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        return 400, {}, b'{"error":"unexpected"}'


class ConnectorOAuthTests(ConnectorMarketTests):
    def setUp(self) -> None:
        super().setUp()
        os.environ.pop("DINGTALK_OAUTH_CLIENT_ID", None)
        os.environ.pop("DINGTALK_OAUTH_CLIENT_SECRET", None)
        os.environ.pop("GOOGLE_CONNECTOR_CLIENT_ID", None)
        os.environ.pop("GOOGLE_CONNECTOR_CLIENT_SECRET", None)
        os.environ["CONNECTOR_PUBLIC_BASE_URL"] = "http://connector.test"
        self.router = _Router()
        set_mcp_transport(self.router)

    def tearDown(self) -> None:
        for key in (
            "DINGTALK_OAUTH_CLIENT_ID",
            "DINGTALK_OAUTH_CLIENT_SECRET",
            "GOOGLE_CONNECTOR_CLIENT_ID",
            "GOOGLE_CONNECTOR_CLIENT_SECRET",
            "CONNECTOR_PUBLIC_BASE_URL",
        ):
            os.environ.pop(key, None)
        super().tearDown()

    def _start(self, client: TestClient, slug: str) -> str:
        from urllib.parse import parse_qs, urlsplit

        created = client.post("/api/connectors/oauth/start", json={"slug": slug})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertNotIn("DINGTALK_OAUTH", created.text)
        self.assertNotIn("GOOGLE_CONNECTOR", created.text)
        self.assertNotIn(ACCESS, created.text)
        self.assertIn("dyn-mcp-client", created.text)
        self.assertIn("code_challenge", created.text)
        query = parse_qs(urlsplit(created.json()["auth_url"]).query)
        self.assertIn("state", query)
        self.auth_url = created.json()["auth_url"]
        self.assertIn(
            "http%3A%2F%2Fconnector.test%2Fapi%2Fconnectors%2Foauth%2Fcallback",
            self.auth_url,
        )
        return query["state"][0]

    def test_dingtalk_oauth_connect_read_and_disconnect(self) -> None:
        client = _client(7)
        state = self._start(client, "dingtalk")
        self.assertIn("mcp-gw2.dingtalk.com/oauth/authorize", self.auth_url)
        self.assertIn("code_challenge_method=S256", self.auth_url)
        self.assertNotIn("login.dingtalk.com", self.auth_url)
        self.assertNotIn("gmail.send", self.auth_url)
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            done = client.get(
                "/api/connectors/oauth/callback",
                params={"authCode": "auth-code-1", "state": state},
                follow_redirects=False,
            )
        self.assertEqual(done.status_code, 302, done.text)
        self.assertIn("status=ok", done.headers["location"])
        self.assertIn("slug=dingtalk", done.headers["location"])
        self.assertNotIn(ACCESS, done.headers["location"])
        self.assertNotIn(ACCESS, "\n".join(logs.output))
        self.assertNotIn(DING_SECRET, "\n".join(logs.output))
        item = next(row for row in client.get("/api/connectors/catalog").json()["items"] if row["slug"] == "dingtalk")
        self.assertTrue(item["connected"])
        self.assertEqual(item["tool_count"], 3)
        self.assertNotIn("DINGTALK_OAUTH", item["credential_hint"])
        self.assertNotIn("endpoint_url", item)
        with get_conn() as conn:
            sealed = conn.execute(
                "SELECT credential_enc FROM user_connection WHERE user_id = 7 AND slug = 'dingtalk'"
            ).fetchone()["credential_enc"]
        self.assertTrue(str(sealed).startswith("enc:v1:"))
        self.assertNotIn(ACCESS, sealed)
        self.assertEqual(_client(8).get("/api/connectors/connections").json()["items"], [])
        text, icon = asyncio.run(
            _run_handler(
                "mcp_dingtalk__list_events",
                {},
                ["mcp_dingtalk__list_events"],
                {"user_id": 7, "surface": "mybot_local"},
            )
        )
        self.assertIn("mcp-body", text)
        self.assertNotIn(ACCESS, text)
        self.assertEqual(icon, "🔌")
        event_calls = [
            (url, headers, body)
            for method, url, headers, body in self.router.calls
            if method == "POST" and body and b"tools/call" in body and "mcp-gw.dingtalk.com" in url
        ]
        self.assertTrue(event_calls)
        self.assertNotIn(ACCESS, event_calls[-1][0])
        self.assertIn("list_events", event_calls[-1][2].decode())
        self.assertNotIn("api.dingtalk.com", " ".join(url for _m, url, _h, _b in self.router.calls))
        stranger, _icon = asyncio.run(
            _run_handler(
                "mcp_dingtalk__list_events",
                {},
                ["mcp_dingtalk__list_events"],
                {"user_id": 8, "surface": "expert"},
            )
        )
        self.assertIn("未知工具", stranger)
        gone = client.delete("/api/connectors/connections/dingtalk")
        self.assertEqual(gone.status_code, 200)
        self.assertEqual(gone.json()["connected_count"], 0)
        denied, _icon = asyncio.run(
            _run_handler(
                "mcp_dingtalk__list_events",
                {},
                ["mcp_dingtalk__list_events"],
                {"user_id": 7, "surface": "mybot_local"},
            )
        )
        self.assertIn("未知工具", denied)

    def test_oauth_errors_are_chinese(self) -> None:
        from urllib.parse import unquote

        client = _client(7)
        os.environ["DINGTALK_OAUTH_CLIENT_ID"] = "dingtestclientid"
        os.environ["DINGTALK_OAUTH_CLIENT_SECRET"] = DING_SECRET
        os.environ["GOOGLE_CONNECTOR_CLIENT_ID"] = "google-client-id.apps.googleusercontent.com"
        os.environ["GOOGLE_CONNECTOR_CLIENT_SECRET"] = GOOGLE_SECRET
        started = client.post("/api/connectors/oauth/start", json={"slug": "dingtalk"})
        self.assertEqual(started.status_code, 200, started.text)
        self.assertNotIn("dingtestclientid", started.text)
        self.assertNotIn("DINGTALK_OAUTH", started.text)
        self.assertIn("dyn-mcp-client", started.text)
        self.router.advertise_register = False
        with get_conn() as conn:
            conn.execute("DELETE FROM connector_oauth_client WHERE slug = 'google'")
        blocked = client.post("/api/connectors/oauth/start", json={"slug": "google"})
        self.assertEqual(blocked.status_code, 503, blocked.text)
        self.assertIn("动态客户端注册", blocked.text)
        gmail = client.post("/api/connectors/oauth/start", json={"slug": "gmail"})
        self.assertEqual(gmail.status_code, 400, gmail.text)
        self.assertIn("邮箱", gmail.json()["detail"])
        self.assertNotIn("gmail.send", gmail.text)
        self.assertNotIn("GOOGLE_CONNECTOR", blocked.text)
        self.assertNotIn("DINGTALK_OAUTH", blocked.text)
        self.router.advertise_register = True
        state = self._start(client, "dingtalk")
        denied = client.get(
            "/api/connectors/oauth/callback",
            params={"error": "access_denied", "state": state},
            follow_redirects=False,
        )
        self.assertIn("已拒绝授权", unquote(denied.headers["location"]))
        state = self._start(client, "dingtalk")
        tampered = state[:-8] + ("0" * 8)
        bad = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "auth-code-1", "state": tampered},
            follow_redirects=False,
        )
        self.assertIn("授权校验失败", unquote(bad.headers["location"]))
        state = self._start(client, "dingdoc")
        first = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "auth-code-1", "state": state},
            follow_redirects=False,
        )
        self.assertIn("status=ok", first.headers["location"])
        replay = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "auth-code-1", "state": state},
            follow_redirects=False,
        )
        self.assertIn("授权校验失败", unquote(replay.headers["location"]))
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id FROM user_connection WHERE slug = 'dingtalk'"
            ).fetchall()
        self.assertEqual(list(rows), [])

    def test_tavily_key_stays_out_of_the_url(self) -> None:
        client = _client(7)
        short = client.post("/api/connectors/connections", json={"slug": "tavily", "token": "short"})
        self.assertEqual(short.status_code, 400)
        self.assertEqual(self.router.calls, [])
        created = client.post(
            "/api/connectors/connections",
            json={"slug": "tavily", "token": TAVILY_KEY},
        )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertGreaterEqual(created.json()["tool_count"], 1)
        self.assertNotIn(TAVILY_KEY, created.text)
        posted = [
            (url, headers)
            for method, url, headers, body in self.router.calls
            if method == "POST" and body and b"tools/list" in body
        ]
        self.assertTrue(posted)
        self.assertNotIn(TAVILY_KEY, posted[0][0])
        self.assertIn(TAVILY_KEY, posted[0][1].get("Authorization", ""))
        names = []
        text, _icon = asyncio.run(
            _run_handler(
                "mcp_tavily__tavily_search",
                {"query": "利率"},
                ["mcp_tavily__tavily_search"],
                {"user_id": 7, "surface": "expert"},
            )
        )
        self.assertIn("mcp-body", text)
        self.assertNotIn(TAVILY_KEY, text)
        calls = [
            json.loads(body.decode())
            for method, _url, _headers, body in self.router.calls
            if method == "POST" and body and b"tools/call" in body
        ]
        self.assertEqual(calls[-1]["params"]["name"], "tavily-search")
        self.assertNotIn("query", names)

    def test_google_mcp_filters_writes_and_falls_back(self) -> None:
        client = _client(7)
        state = self._start(client, "google")
        self.assertIn("accounts.google.com", self.auth_url)
        self.assertIn("drive.readonly", self.auth_url)
        self.assertNotIn("gmail.send", self.auth_url)
        self.assertIn("drivemcp.googleapis.com", self.auth_url)
        done = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "4/0A-code", "state": state},
            follow_redirects=False,
        )
        self.assertEqual(done.status_code, 302, done.text)
        self.assertIn("status=ok", done.headers["location"])
        item = next(row for row in client.get("/api/connectors/catalog").json()["items"] if row["slug"] == "google")
        self.assertTrue(item["connected"])
        text, _icon = asyncio.run(
            _run_handler(
                "mcp_google__search_files",
                {"query": "说明"},
                ["mcp_google__search_files"],
                {"user_id": 7, "surface": "mybot_local"},
            )
        )
        self.assertIn("mcp-body", text)
        self.assertNotIn(ACCESS, text)
        hidden, _icon = asyncio.run(
            _run_handler(
                "mcp_google__create_file",
                {},
                ["mcp_google__create_file"],
                {"user_id": 7, "surface": "mybot_local"},
            )
        )
        self.assertIn("未知工具", hidden)
        mcp_calls = [url for _method, url, headers, body in self.router.calls if body and b"tools/call" in body]
        self.assertTrue(any("drivemcp.googleapis.com" in url for url in mcp_calls))
        self.assertTrue(all(ACCESS not in url for url in mcp_calls))

        disconnect_user(7, "google")
        self.router.mcp_status = 404
        state = self._start(client, "google")
        fallback = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "4/0A-code", "state": state},
            follow_redirects=False,
        )
        self.assertIn("status=error", fallback.headers["location"])
        self.assertNotIn("drive/v3/files", " ".join(url for _method, url, _h, _b in self.router.calls))

    def test_write_guards_and_sheet_read(self) -> None:
        from app import connector_facade as facade
        from app.connector_market import ConnectorError

        cred = {"v": 1, "access_token": ACCESS, "refresh_token": REFRESH, "expires_at": 4102444800, "union_id": "union-1", "mode": "rest"}
        with self.assertRaises(ConnectorError) as denied:
            facade.invoke(
                "dingtable",
                "append_test_row",
                {"base_id": "base1", "sheet": "正式表", "fields": {"标题": "甲"}},
                cred,
            )
        self.assertIn("MCP", str(denied.exception))
        self.assertNotIn("DINGTALK_OAUTH", str(denied.exception))
        self.router.sheet_title = "正式账"
        with self.assertRaises(ConnectorError) as sheets_denied:
            facade.invoke(
                "gsheets",
                "append_test_row",
                {"spreadsheet_id": "sheet123456", "range": "正式!A1", "values": ["甲"]},
                cred,
            )
        self.assertIn("测试", str(sheets_denied.exception))
        self.router.sheet_title = "测试表"
        appended = facade.invoke(
            "gsheets",
            "append_test_row",
            {"spreadsheet_id": "sheet123456", "range": "测试表!A1", "values": ["甲", "乙"]},
            cred,
        )
        self.assertIn("已向测试表追加一行", appended)
        self.assertTrue(any(":append" in url for _method, url, _headers, _body in self.router.calls))
        read = facade.invoke(
            "gsheets",
            "get_values",
            {"spreadsheet_id": "sheet123456", "range": "测试表!A1:B2"},
            cred,
        )
        self.assertIn("甲", read)

    def test_catalog_seed_refreshes_old_stub(self) -> None:
        with get_conn() as conn:
            conn.execute(
                "UPDATE connector_catalog SET name = 'Google', availability = 'stub', "
                "summary = 'old' WHERE slug = 'google'"
            )
        ensure_connector_schema()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT name, availability, endpoint_url FROM connector_catalog WHERE slug = 'google'"
            ).fetchone()
        self.assertEqual(row["name"], "Google Drive")
        self.assertEqual(row["availability"], "available")
        self.assertIn("drivemcp.googleapis.com", row["endpoint_url"])

    def test_refresh_keeps_secrets_out_of_logs(self) -> None:
        client = _client(7)
        state = self._start(client, "gsheets")
        done = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "4/0A-code", "state": state},
            follow_redirects=False,
        )
        self.assertIn("status=ok", done.headers["location"])
        from app.secret_store import decrypt_secret, encrypt_secret

        with get_conn() as conn:
            sealed = conn.execute(
                "SELECT credential_enc FROM user_connection WHERE user_id = 7 AND slug = 'gsheets'"
            ).fetchone()["credential_enc"]
            cred = json.loads(decrypt_secret(sealed))
            cred["expires_at"] = 1
            conn.execute(
                "UPDATE user_connection SET credential_enc = ? WHERE user_id = 7 AND slug = 'gsheets'",
                (encrypt_secret(json.dumps(cred)),),
            )
        before = len([url for _method, url, _headers, _body in self.router.calls if "oauth2.googleapis.com/token" in url])
        text, _icon = asyncio.run(
            _run_handler(
                "mcp_gsheets__get_values",
                {"spreadsheet_id": "sheet123456", "range": "A1:B2"},
                ["mcp_gsheets__get_values"],
                {"user_id": 7, "surface": "mybot_local"},
            )
        )
        self.assertNotIn(ACCESS, text)
        self.assertNotIn(REFRESH, text)
        self.assertNotIn(GOOGLE_SECRET, text)
        after = len([url for _method, url, _headers, _body in self.router.calls if "oauth2.googleapis.com/token" in url])
        self.assertGreater(after, before)

    def test_dingtalk_paste_url_connects_without_platform_app(self) -> None:
        client = _client(7)
        secret = "personalKey0123456789"
        url = f"https://mcp-gw.dingtalk.com/server/doc-1?key={secret}"
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            created = client.post(
                "/api/connectors/connections",
                json={"slug": "dingdoc", "token": url},
            )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertTrue(created.json()["connected"])
        self.assertEqual(created.json()["tool_count"], 3)
        self.assertNotIn(secret, created.text)
        self.assertNotIn(secret, "\n".join(logs.output))
        posted = [
            (url_out, headers)
            for method, url_out, headers, body in self.router.calls
            if method == "POST" and body and b"tools/list" in body and "/server/doc-1" in url_out
        ]
        self.assertTrue(posted)
        self.assertIn(secret, posted[0][0])
        self.assertNotIn("Authorization", posted[0][1])
        missing = client.post(
            "/api/connectors/connections",
            json={"slug": "dingtable", "token": "https://mcp-gw.dingtalk.com/server/base-1"},
        )
        self.assertEqual(missing.status_code, 400)
        self.assertIn("key", missing.json()["detail"])
        foreign = client.post(
            "/api/connectors/connections",
            json={"slug": "dingtalk", "token": "https://evil.example/server/x?key=personalKey0123456789"},
        )
        self.assertEqual(foreign.status_code, 400)
        self.assertIn("mcp.dingtalk.com", foreign.json()["detail"])
        google = client.post(
            "/api/connectors/connections",
            json={"slug": "google", "token": url},
        )
        self.assertEqual(google.status_code, 400)
        self.assertIn("登录授权", google.json()["detail"])
        self.assertNotIn("GOOGLE_CONNECTOR", google.text)

    def test_legacy_facade_credential_asks_to_reconnect(self) -> None:
        from app.secret_store import encrypt_secret

        cred = {
            "v": 1,
            "mode": "facade",
            "access_token": ACCESS,
            "refresh_token": REFRESH,
            "expires_at": 4102444800,
        }
        sealed = encrypt_secret(json.dumps(cred))
        tools = json.dumps(
            [{"name": "list_events", "description": "events", "inputSchema": {"type": "object", "properties": {}}}]
        )
        now = "2026-10-28 00:00:00"
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO user_connection (
                    user_id, slug, enabled, status, credential_enc, session_id,
                    tools_json, last_error, created_at, updated_at
                ) VALUES (7, 'dingtalk', 1, 'connected', ?, 'facade', ?, '', ?, ?)
                """,
                (sealed, tools, now, now),
            )
        text, _icon = asyncio.run(
            _run_handler(
                "mcp_dingtalk__list_events",
                {},
                ["mcp_dingtalk__list_events"],
                {"user_id": 7, "surface": "mybot_local"},
            )
        )
        self.assertIn("重新登录授权", text)
        self.assertNotIn("DINGTALK_OAUTH", text)
        self.assertNotIn(ACCESS, text)

    def test_google_install_chains_selected_mcp_and_keeps_no_dcr_error(self) -> None:
        from urllib.parse import parse_qs, unquote, urlsplit

        client = _client(7)
        os.environ["GOOGLE_CONNECTOR_CLIENT_ID"] = "google-client-id.apps.googleusercontent.com"
        os.environ["GOOGLE_CONNECTOR_CLIENT_SECRET"] = GOOGLE_SECRET
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM connector_oauth_client WHERE slug IN ('gmail', 'google', 'gsheets')"
            )
        self.router.advertise_register = False
        paused = client.post(
            "/api/connectors/oauth/start",
            json={"apps": ["gsheets", "gmail", "google"]},
        )
        self.assertEqual(paused.status_code, 400, paused.text)
        self.assertIn("邮箱", paused.text)
        self.assertIn("应用专用密码", paused.text)
        self.assertNotIn("gmailmcp.googleapis.com", paused.text)
        self.assertNotIn("gmail.send", paused.text)
        blocked = client.post(
            "/api/connectors/oauth/start",
            json={"apps": ["gsheets", "google"]},
        )
        self.assertEqual(blocked.status_code, 503, blocked.text)
        self.assertIn("还没有开放免申请登录", blocked.text)
        self.assertIn("动态客户端注册", blocked.text)
        self.assertNotIn("GOOGLE_CONNECTOR", blocked.text)
        self.assertNotIn("google-client-id", blocked.text)
        self.assertEqual(client.get("/api/connectors/connections").json()["connected_count"], 0)
        foreign = client.post(
            "/api/connectors/oauth/start",
            json={"apps": ["gmail", "dingtalk"]},
        )
        self.assertEqual(foreign.status_code, 400, foreign.text)
        self.assertIn("Gmail", foreign.text)
        self.assertNotIn("login.dingtalk.com", foreign.text)
        contacts = client.post("/api/connectors/oauth/start", json={"apps": ["gcontacts"]})
        self.assertEqual(contacts.status_code, 400, contacts.text)
        empty = client.post("/api/connectors/oauth/start", json={"apps": []})
        self.assertEqual(empty.status_code, 400, empty.text)

        self.router.advertise_register = True
        created = client.post(
            "/api/connectors/oauth/start",
            json={"slug": "gsheets", "apps": ["google", "gsheets"]},
        )
        self.assertEqual(created.status_code, 200, created.text)
        auth_url = created.json()["auth_url"]
        self.assertIn("accounts.google.com", auth_url)
        self.assertIn("drivemcp.googleapis.com", auth_url)
        self.assertIn("drive.readonly", auth_url)
        self.assertNotIn("gmailmcp", auth_url)
        self.assertNotIn("sheetsmcp", auth_url)
        self.assertNotIn("spreadsheets", auth_url)
        self.assertNotIn("gmail.send", auth_url)
        self.assertIn("dyn-mcp-client", auth_url)
        self.assertNotIn("google-client-id", auth_url)
        self.assertNotIn("GOOGLE_CONNECTOR", auth_url)
        state = parse_qs(urlsplit(auth_url).query)["state"][0]
        first = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "4/0A-drive", "state": state},
            follow_redirects=False,
        )
        self.assertEqual(first.status_code, 302, first.text)
        nxt = first.headers["location"]
        self.assertNotIn("/connectors/oauth/done", nxt)
        self.assertIn("accounts.google.com", nxt)
        self.assertIn("sheetsmcp.googleapis.com", unquote(nxt))
        self.assertIn("spreadsheets.readonly", unquote(nxt))
        self.assertNotIn("gmail.readonly", unquote(nxt))
        self.assertNotIn("gmail.send", unquote(nxt))
        mid = {item["slug"]: item for item in client.get("/api/connectors/catalog").json()["items"]}
        self.assertFalse(mid["gmail"]["connected"])
        self.assertTrue(mid["google"]["connected"])
        self.assertFalse(mid["gsheets"]["connected"])
        state = parse_qs(urlsplit(nxt).query)["state"][0]
        done = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "4/0A-sheets", "state": state},
            follow_redirects=False,
        )
        self.assertEqual(done.status_code, 302, done.text)
        self.assertIn("status=ok", done.headers["location"])
        self.assertIn("slug=gsheets", done.headers["location"])
        catalog = {item["slug"]: item for item in client.get("/api/connectors/catalog").json()["items"]}
        self.assertFalse(catalog["gmail"]["connected"])
        self.assertTrue(catalog["google"]["connected"])
        self.assertTrue(catalog["gsheets"]["connected"])
        self.assertNotIn("gcontacts", catalog)
        self.assertNotIn("gcalendar", catalog)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT slug, credential_enc FROM user_connection WHERE user_id = 7"
            ).fetchall()
        found = {
            row["slug"]: json.loads(decrypt_secret(row["credential_enc"]))
            for row in rows
        }
        self.assertEqual(set(found), {"google", "gsheets"})
        self.assertEqual(found["google"]["mode"], "mcp")
        self.assertEqual(found["google"]["resource"], "https://drivemcp.googleapis.com/mcp/v1")
        self.assertEqual(found["gsheets"]["resource"], "https://sheetsmcp.googleapis.com/mcp/v1")
        self.assertEqual(self.router.registers, 2)
        with get_conn() as conn:
            conn.execute(
                "DELETE FROM connector_oauth_client WHERE slug IN ('gmail', 'google', 'gsheets')"
            )


if __name__ == "__main__":
    logging.basicConfig(level="INFO")
    unittest.main()
