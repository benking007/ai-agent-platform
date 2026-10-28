# -*- coding: utf-8 -*-
"""剩余连接器：用户文件、台账、Docling、Gmail、Notion、GitHub、FMP。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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

from app import config  # noqa: E402
from app.agent_runtime import _run_handler  # noqa: E402
from app.auth import get_current_user  # noqa: E402
from app.connector_market import (  # noqa: E402
    ensure_connector_schema,
    reset_connector_runtime,
    set_mcp_transport,
)
from app.connector_routes import router  # noqa: E402
from app.db import get_conn, table_columns  # noqa: E402
from app.uploads import save_bytes  # noqa: E402

FMP_KEY = "fmp-test-key-0123456789"
GITHUB_TOKEN = "ghp_" + ("A" * 36)
NOTION_ACCESS = "notion-access-token-value"
PANDA_ACCESS = "panda-access-token-value"
PANDA_SECRET = "panda-client-secret-value"
DOCLING_KEY = "docling-test-key-123456"
GMAIL_ACCESS = "ya29gmailAccessTokenValue"


def _client(user_id: int) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: {"id": user_id, "username": "u"}
    return TestClient(app)


def _json(status: int, payload) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json"}, json.dumps(payload).encode()


class _Router:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, bytes | None]] = []
        self.doc_status = "partial_success"
        self.doc_errors = ["ocr skipped"]
        self.mcp_tools = [
            {"name": "get_file_contents", "description": "read a file", "inputSchema": {"type": "object"}},
            {"name": "create_or_update_file", "description": "write a file", "inputSchema": {"type": "object"}},
            {"name": "notion-search", "description": "search pages", "inputSchema": {"type": "object"}},
            {"name": "notion-create-pages", "description": "create pages", "inputSchema": {"type": "object"}},
        ]
        self.registers = 0
        self.advertise_register = True

    def __call__(self, method, url, headers, body, timeout):  # noqa: ANN001
        self.calls.append((method, url, dict(headers), body))
        discovered = self._discover(method, url)
        if discovered is not None:
            return discovered
        if "docling.test/health" in url:
            return _json(200, {"status": "ok"})
        if "docling.test/v1/convert/file" in url:
            return _json(
                200,
                {
                    "document": {
                        "md_content": "样本正文",
                        "json_content": {
                            "texts": [
                                {
                                    "text": "样本正文",
                                    "prov": [
                                        {
                                            "page_no": 2,
                                            "bbox": {"l": 1, "t": 2, "r": 3, "b": 4},
                                            "charspan": [0, 4],
                                        }
                                    ],
                                }
                            ]
                        },
                    },
                    "status": self.doc_status,
                    "errors": self.doc_errors,
                },
            )
        if "mcp.notion.com/register" in url:
            self.registers += 1
            return _json(201, {"client_id": "dyn-notion-client"})
        if url.startswith("https://pandadatamcp.pandaaiquant.com/register"):
            self.registers += 1
            payload = json.loads((body or b"{}").decode())
            if payload.get("token_endpoint_auth_method") != "client_secret_post":
                return _json(400, {"error": "invalid_client_metadata"})
            return _json(201, {"client_id": "dyn-panda-client", "client_secret": PANDA_SECRET})
        if url.startswith("https://pandadatamcp.pandaaiquant.com/token"):
            return _json(
                200,
                {
                    "access_token": PANDA_ACCESS,
                    "refresh_token": "panda-refresh-token-value",
                    "expires_in": 3600,
                },
            )
        if "mcp.notion.com/token" in url:
            return _json(
                200,
                {
                    "access_token": NOTION_ACCESS,
                    "refresh_token": "notion-refresh-token-value",
                    "expires_in": 3600,
                },
            )
        if "oauth2.googleapis.com/token" in url:
            return _json(
                200,
                {"access_token": GMAIL_ACCESS, "refresh_token": "gmail-refresh-value", "expires_in": 3600},
            )
        if "gmail.googleapis.com" in url and url.rstrip("/").endswith("/profile"):
            return _json(200, {"emailAddress": "owner@example.com"})
        if "gmail.googleapis.com" in url and "/drafts" in url and method == "POST":
            return _json(200, {"id": "draft1", "message": {"id": "m1", "labelIds": ["DRAFT"]}})
        if "gmail.googleapis.com" in url and "/messages/" in url:
            return _json(
                200,
                {
                    "snippet": "你好",
                    "payload": {
                        "headers": [
                            {"name": "From", "value": "a@example.com"},
                            {"name": "Subject", "value": "主题"},
                            {"name": "Date", "value": "Wed, 28 Oct 2026"},
                        ]
                    },
                },
            )
        if "gmail.googleapis.com" in url and "/messages" in url:
            return _json(200, {"messages": [{"id": "msg12345678", "threadId": "msg12345678"}]})
        if "financialmodelingprep.com/stable/profile" in url:
            return _json(
                200,
                [
                    {
                        "symbol": "AAPL",
                        "companyName": "Apple",
                        "price": 281.37,
                        "sector": "Technology",
                        "marketCap": 100,
                    }
                ],
            )
        if "financialmodelingprep.com" in url:
            return _json(200, [{"date": "2025-09-27", "revenue": 1000, "netIncome": 200}])
        if "gmailmcp.googleapis.com" in url:
            tools = [
                {"name": "get_message", "description": "read mail", "inputSchema": {"type": "object"}},
                {"name": "create_draft", "description": "save a draft", "inputSchema": {"type": "object"}},
                {"name": "trash_message", "description": "trash mail", "inputSchema": {"type": "object"}},
                {"name": "search_threads", "description": "search mail", "inputSchema": {"type": "object"}},
            ]
            return self._mcp(body, 401 if self._rejected(headers) else 200, tools)
        if "pandadatamcp.pandaaiquant.com/mcp" in url:
            tools = [
                {"name": "get_stock_daily", "description": "A share daily", "inputSchema": {"type": "object"}},
                {"name": "fund_nav", "description": "fund nav", "inputSchema": {"type": "object"}},
                {"name": "BatchGetFundNavHistory", "description": "nav history", "inputSchema": {"type": "object"}},
                {"name": "search_methods", "description": "find a method", "inputSchema": {"type": "object"}},
                {"name": "call_pandadata", "description": "call a method", "inputSchema": {"type": "object"}},
            ]
            auth = str(headers.get("Authorization") or "")
            return self._mcp(body, 200 if PANDA_ACCESS in auth else 401, tools)
        if "mcp.notion.com/mcp" in url or "githubcopilot.com" in url:
            tools = self.mcp_tools
            if "githubcopilot.com" in url:
                tools = [item for item in self.mcp_tools if not str(item["name"]).startswith("notion")]
            else:
                tools = [item for item in self.mcp_tools if str(item["name"]).startswith("notion")]
            return self._mcp(body, 401 if self._rejected(headers) else 200, tools)
        return 404, {"Content-Type": "application/json"}, b'{"message":"missing"}'

    def _discover(self, method: str, url: str):
        if "gmailmcp.googleapis.com/.well-known/oauth-protected-resource" in url:
            return _json(
                200,
                {
                    "authorization_servers": ["https://accounts.google.com/"],
                    "resource": "https://gmailmcp.googleapis.com/mcp/v1",
                    "scopes_supported": [
                        "https://www.googleapis.com/auth/gmail.readonly",
                        "https://www.googleapis.com/auth/gmail.compose",
                        "https://www.googleapis.com/auth/gmail.send",
                    ],
                },
            )
        if "accounts.google.com/.well-known/oauth-authorization-server" in url:
            payload = {
                "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                "token_endpoint": "https://oauth2.googleapis.com/token",
                "registration_endpoint": "https://oauth2.googleapis.com/register",
                "code_challenge_methods_supported": ["S256"],
            }
            if not self.advertise_register:
                payload.pop("registration_endpoint")
            return _json(200, payload)
        if method == "POST" and url == "https://oauth2.googleapis.com/register":
            self.registers += 1
            return _json(201, {"client_id": "dyn-gmail-client"})
        if "pandadatamcp.pandaaiquant.com/.well-known/oauth-protected-resource" in url:
            return _json(
                200,
                {
                    "resource": "https://pandadatamcp.pandaaiquant.com/mcp",
                    "authorization_servers": ["https://pandadatamcp.pandaaiquant.com/"],
                    "scopes_supported": ["pandadata:read"],
                    "bearer_methods_supported": ["header"],
                },
            )
        if "pandadatamcp.pandaaiquant.com/.well-known/oauth-authorization-server" in url:
            return _json(
                200,
                {
                    "authorization_endpoint": "https://pandadatamcp.pandaaiquant.com/authorize",
                    "token_endpoint": "https://pandadatamcp.pandaaiquant.com/token",
                    "registration_endpoint": "https://pandadatamcp.pandaaiquant.com/register",
                    "scopes_supported": ["pandadata:read"],
                    "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
                    "code_challenge_methods_supported": ["S256"],
                },
            )
        return None

    def _rejected(self, headers: dict) -> bool:
        auth = str(headers.get("Authorization") or "")
        return auth.endswith("rejected-token-value")

    def _mcp(self, body: bytes | None, status: int, tools: list[dict] | None = None):
        if status >= 400:
            return status, {"Content-Type": "application/json"}, b'{"error":"invalid_token"}'
        payload = json.loads((body or b"{}").decode())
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
                "result": {"content": [{"type": "text", "text": "仓库说明"}], "isError": False},
            }
            return 200, {"Mcp-Session-Id": "sess"}, json.dumps(result).encode()
        return 400, {}, b'{"error":"unexpected"}'


class RemainingConnectorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.upload = Path(tempfile.mkdtemp())
        self._old_upload = config.UPLOAD_DIR
        config.UPLOAD_DIR = self.upload
        os.environ.pop("GOOGLE_CONNECTOR_CLIENT_ID", None)
        os.environ.pop("GOOGLE_CONNECTOR_CLIENT_SECRET", None)
        os.environ["CONNECTOR_PUBLIC_BASE_URL"] = "http://connector.test"
        os.environ["NOTION_OAUTH_CLIENT_ID"] = "notion-client-test"
        os.environ.pop("NOTION_OAUTH_CLIENT_SECRET", None)
        os.environ.pop("DOCLING_SERVE_URL", None)
        os.environ.pop("DOCLING_SERVE_API_KEY", None)
        with get_conn() as conn:
            conn.execute("DROP TABLE IF EXISTS connector_oauth_client")
            conn.execute("DROP TABLE IF EXISTS connector_oauth_state")
            conn.execute("DROP TABLE IF EXISTS user_connection")
            conn.execute("DROP TABLE IF EXISTS connector_catalog")
            ensure_connector_schema(conn)
        reset_connector_runtime()
        self.router = _Router()
        set_mcp_transport(self.router)

    def tearDown(self) -> None:
        config.UPLOAD_DIR = self._old_upload
        for key in (
            "GOOGLE_CONNECTOR_CLIENT_ID",
            "GOOGLE_CONNECTOR_CLIENT_SECRET",
            "CONNECTOR_PUBLIC_BASE_URL",
            "NOTION_OAUTH_CLIENT_ID",
            "DOCLING_SERVE_URL",
            "DOCLING_SERVE_API_KEY",
        ):
            os.environ.pop(key, None)
        reset_connector_runtime()

    def _run(self, name: str, arguments: dict, user_id: int = 7) -> str:
        text, _icon = asyncio.run(
            _run_handler(
                name,
                arguments,
                [name],
                {"user_id": user_id, "surface": "mybot_local"},
            )
        )
        return text

    def test_pkce_column_is_added_on_old_tables(self) -> None:
        with get_conn() as conn:
            conn.execute("DROP TABLE IF EXISTS connector_oauth_state")
            conn.execute(
                "CREATE TABLE connector_oauth_state ("
                "nonce TEXT PRIMARY KEY, user_id INTEGER, slug TEXT, expires_at TEXT, consumed INTEGER)"
            )
            ensure_connector_schema(conn)
            cols = table_columns(conn, "connector_oauth_state")
        self.assertIn("pkce_verifier", cols)

    def test_files_read_write_and_disconnect(self) -> None:
        saved = save_bytes("读测试文件\n".encode(), "样本.txt", "text/plain", 7)
        client = _client(7)
        created = client.post("/api/connectors/connections", json={"slug": "files", "token": ""})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["tool_count"], 3)
        self.assertNotIn("platform", created.json().get("credential_enc", ""))
        read = self._run("mcp_files__read_file", {"file_id": saved["id"]})
        self.assertIn("读测试文件", read)
        written = self._run(
            "mcp_files__write_output",
            {"filename": "结果.md", "text": "写到输出区"},
        )
        self.assertIn("已写入输出区", written)
        again = self._run("mcp_files__read_file", {"file_id": "out/结果.md"})
        self.assertIn("写到输出区", again)
        other = _client(8)
        self.assertEqual(
            other.post("/api/connectors/connections", json={"slug": "files", "token": ""}).status_code,
            200,
        )
        denied = self._run("mcp_files__read_file", {"file_id": saved["id"]}, user_id=8)
        self.assertIn("找不到这个文件", denied)
        outside = self._run("mcp_files__write_output", {"filename": "../秘密.txt", "text": "no"})
        self.assertIn("文件名不合法", outside)
        self.assertFalse((self.upload / "秘密.txt").exists())
        gone = client.delete("/api/connectors/connections/files")
        self.assertEqual(gone.status_code, 200)
        self.assertIn("未知工具", self._run("mcp_files__read_file", {"file_id": saved["id"]}))

    def test_ledger_totals_and_test_only_write(self) -> None:
        csv_text = "名称,类别,市值\n现金,现金,100\n股票,股票,300\n合计,合计,400\n"
        saved = save_bytes(csv_text.encode(), "台账.csv", "text/csv", 7)
        client = _client(7)
        created = client.post("/api/connectors/connections", json={"slug": "ledger", "token": ""})
        self.assertEqual(created.status_code, 200, created.text)
        report = self._run("mcp_ledger__summarize_ledger", {"file_id": saved["id"]})
        self.assertIn("400.00", report)
        self.assertIn("25.00%", report)
        self.assertIn("75.00%", report)
        self.assertIn("一致", report)
        blocked = self._run(
            "mcp_ledger__write_test_ledger",
            {"filename": "正式.csv", "csv_text": csv_text},
        )
        self.assertIn("测试", blocked)
        self.assertFalse((self.upload / "7" / "connector-output" / "正式.csv").exists())
        allowed = self._run(
            "mcp_ledger__write_test_ledger",
            {"filename": "测试台账.csv", "csv_text": csv_text},
        )
        self.assertIn("测试台账.csv", allowed)
        book = io.BytesIO()
        import openpyxl

        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.append(["名称", "类别", "市值"])
        sheet.append(["现金", "现金", 100])
        sheet.append(["股票", "股票", 300])
        sheet.append(["合计", "合计", 400])
        workbook.save(book)
        excel = save_bytes(
            book.getvalue(),
            "台账.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            7,
        )
        excel_report = self._run("mcp_ledger__summarize_ledger", {"file_id": excel["id"]})
        self.assertIn("一致", excel_report)
        client.delete("/api/connectors/connections/ledger")
        self.assertIn("未知工具", self._run("mcp_ledger__summarize_ledger", {"file_id": saved["id"]}))

    def test_docling_four_formats_warnings_and_missing_host(self) -> None:
        client = _client(7)
        missing = client.post("/api/connectors/connections", json={"slug": "docling", "token": ""})
        self.assertEqual(missing.status_code, 503, missing.text)
        self.assertIn("DOCLING_SERVE_URL", missing.json()["detail"])
        with get_conn() as conn:
            row = conn.execute("SELECT id FROM user_connection WHERE slug = 'docling'").fetchone()
        self.assertIsNone(row)
        os.environ["DOCLING_SERVE_URL"] = "http://docling.test"
        os.environ["DOCLING_SERVE_API_KEY"] = DOCLING_KEY
        created = client.post("/api/connectors/connections", json={"slug": "docling", "token": ""})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertNotIn(DOCLING_KEY, created.text)
        samples = {
            "pdf": b"%PDF-1.4\nhello\n%%EOF",
            "docx": b"PK\x03\x04docx",
            "xlsx": b"PK\x03\x04xlsx",
            "pptx": b"PK\x03\x04pptx",
        }
        types = {
            "pdf": "application/pdf",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        }
        for ext, payload in samples.items():
            saved = save_bytes(payload, f"样本.{ext}", types[ext], 7)
            text = self._run("mcp_docling__parse_document", {"file_id": saved["id"]})
            self.assertTrue(text.startswith("解析未完整成功"), text)
            self.assertNotIn("解析完成。", text.split("\n", 1)[0])
            self.assertIn("第2页", text)
            self.assertIn("ocr skipped", text)
            self.assertNotIn(DOCLING_KEY, text)
            body = self.router.calls[-1][3] or b""
            self.assertIn(f"upload.{ext}".encode(), body)
            self.assertIn(ext.encode(), body)
        health = [item for item in self.router.calls if "docling.test/health" in item[1]]
        self.assertTrue(health)
        self.assertEqual(health[0][2].get("X-Api-Key"), DOCLING_KEY)
        self.router.doc_status = "success"
        self.router.doc_errors = []
        saved = save_bytes(b"%PDF-1.4\nhello\n%%EOF", "完整.pdf", "application/pdf", 7)
        done = self._run("mcp_docling__parse_document", {"file_id": saved["id"]})
        self.assertTrue(done.startswith("解析完成"), done)
        self.assertIn("来源定位", done)

    def test_fmp_strips_quotes_and_rejects_a_share(self) -> None:
        client = _client(7)
        bad = client.post("/api/connectors/connections", json={"slug": "fmp", "token": "short"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("API key", bad.json()["detail"])
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            created = client.post("/api/connectors/connections", json={"slug": "fmp", "token": FMP_KEY})
        self.assertEqual(created.status_code, 200, created.text)
        self.assertNotIn(FMP_KEY, created.text)
        self.assertNotIn(FMP_KEY, "\n".join(logs.output))
        profile_calls = [item for item in self.router.calls if "financialmodelingprep.com" in item[1]]
        self.assertTrue(profile_calls)
        self.assertNotIn(FMP_KEY, profile_calls[0][1])
        self.assertEqual(profile_calls[0][2].get("apikey"), FMP_KEY)
        text = self._run("mcp_fmp__company_profile", {"symbol": "AAPL"})
        self.assertIn("Apple", text)
        self.assertNotIn("281.37", text)
        blocked = self._run("mcp_fmp__income_statement", {"symbol": "600519"})
        self.assertIn("A股", blocked)
        client.delete("/api/connectors/connections/fmp")
        self.assertIn("未知工具", self._run("mcp_fmp__company_profile", {"symbol": "AAPL"}))

    def test_gmail_draft_does_not_send(self) -> None:
        client = _client(7)
        started = client.post("/api/connectors/oauth/start", json={"slug": "gmail"})
        self.assertEqual(started.status_code, 200, started.text)
        self.assertNotIn("GOOGLE_CONNECTOR", started.text)
        auth_url = started.json()["auth_url"]
        self.assertIn("gmail.readonly", auth_url)
        self.assertIn("gmail.compose", auth_url)
        self.assertNotIn("gmail.send", auth_url)
        self.assertIn("code_challenge_method=S256", auth_url)
        self.assertIn("dyn-gmail-client", auth_url)
        self.assertIn("gmailmcp.googleapis.com", auth_url)
        state = parse_qs(urlsplit(auth_url).query)["state"][0]
        done = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "4/0A-gmail", "state": state},
            follow_redirects=False,
        )
        self.assertIn("status=ok", done.headers["location"])
        self.assertNotIn(GMAIL_ACCESS, done.headers["location"])
        item = next(row for row in client.get("/api/connectors/catalog").json()["items"] if row["slug"] == "gmail")
        self.assertGreaterEqual(item["tool_count"], 2)
        message = self._run("mcp_gmail__get_message", {"message_id": "msg12345678"})
        self.assertIn("仓库说明", message)
        draft = self._run(
            "mcp_gmail__create_draft",
            {"to": "a@example.com", "subject": "草稿", "body": "先不发"},
        )
        self.assertIn("仓库说明", draft)
        self.assertIn("未知工具", self._run("mcp_gmail__trash_message", {"message_id": "msg12345678"}))
        mcp_urls = [
            url
            for method, url, _headers, body in self.router.calls
            if method == "POST" and body and b"tools/call" in body
        ]
        self.assertTrue(mcp_urls)
        self.assertTrue(all("gmailmcp.googleapis.com" in url for url in mcp_urls))
        self.assertTrue(all("/send" not in url and GMAIL_ACCESS not in url for url in mcp_urls))
        self.assertFalse(any("gmail.googleapis.com" in url for _m, url, _h, _b in self.router.calls))
        client.delete("/api/connectors/connections/gmail")
        self.assertIn("未知工具", self._run("mcp_gmail__get_message", {}))

    def test_notion_oauth_keeps_read_tools_only(self) -> None:
        client = _client(7)
        started = client.post("/api/connectors/oauth/start", json={"slug": "notion"})
        self.assertEqual(started.status_code, 200, started.text)
        auth_url = started.json()["auth_url"]
        self.assertIn("https://mcp.notion.com/authorize", auth_url)
        query = parse_qs(urlsplit(auth_url).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["client_id"], ["notion-client-test"])
        with get_conn() as conn:
            verifier = conn.execute("SELECT pkce_verifier FROM connector_oauth_state").fetchone()["pkce_verifier"]
        digest = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        self.assertEqual(query["code_challenge"], [challenge])
        done = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "notion-code-1", "state": query["state"][0]},
            follow_redirects=False,
        )
        self.assertIn("slug=notion", done.headers["location"])
        token_body = next(body for _method, url, _headers, body in self.router.calls if url.startswith("https://mcp.notion.com/token"))
        self.assertIn(verifier.encode(), token_body or b"")
        self.assertNotIn(NOTION_ACCESS.encode(), token_body or b"")
        item = next(row for row in client.get("/api/connectors/catalog").json()["items"] if row["slug"] == "notion")
        self.assertEqual(item["tool_count"], 1)
        found = self._run("mcp_notion__notion_search", {"query": "纪要"})
        self.assertIn("仓库说明", found)
        hidden = self._run("mcp_notion__notion_create_pages", {"pages": []})
        self.assertIn("未知工具", hidden)
        client.delete("/api/connectors/connections/notion")
        self.assertIn("未知工具", self._run("mcp_notion__notion_search", {}))

    def test_notion_registers_a_client_once_when_env_is_empty(self) -> None:
        os.environ.pop("NOTION_OAUTH_CLIENT_ID", None)
        client = _client(9)
        first = client.post("/api/connectors/oauth/start", json={"slug": "notion"})
        second = client.post("/api/connectors/oauth/start", json={"slug": "notion"})
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(self.router.registers, 1)
        self.assertIn("dyn-notion-client", first.json()["auth_url"])
        self.assertIn("dyn-notion-client", second.json()["auth_url"])

    def test_pandadata_oauth_filters_overlapping_tools(self) -> None:
        client = _client(7)
        pasted = client.post(
            "/api/connectors/connections",
            json={"slug": "pandadata", "token": "pandadata-key-should-not-work"},
        )
        self.assertEqual(pasted.status_code, 400)
        self.assertIn("登录授权", pasted.json()["detail"])
        started = client.post("/api/connectors/oauth/start", json={"slug": "pandadata"})
        self.assertEqual(started.status_code, 200, started.text)
        again = client.post("/api/connectors/oauth/start", json={"slug": "pandadata"})
        self.assertEqual(again.status_code, 200, again.text)
        auth_url = started.json()["auth_url"]
        query = parse_qs(urlsplit(auth_url).query)
        self.assertTrue(auth_url.startswith("https://pandadatamcp.pandaaiquant.com/authorize?"))
        self.assertEqual(query["scope"], ["pandadata:read"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["client_id"], ["dyn-panda-client"])
        self.assertEqual(query["resource"], ["https://pandadatamcp.pandaaiquant.com/mcp"])
        self.assertNotIn(PANDA_SECRET, auth_url)
        self.assertNotIn(PANDA_ACCESS, auth_url)
        register_bodies = [
            body
            for method, url, _headers, body in self.router.calls
            if method == "POST" and url.startswith("https://pandadatamcp.pandaaiquant.com/register")
        ]
        self.assertEqual(len(register_bodies), 1)
        self.assertIn(b"client_secret_post", register_bodies[0] or b"")
        self.assertNotIn(b'"none"', register_bodies[0] or b"")
        with get_conn() as conn:
            endpoint = conn.execute(
                "SELECT endpoint_url, auth FROM connector_catalog WHERE slug = 'pandadata'"
            ).fetchone()
            verifier = conn.execute(
                "SELECT pkce_verifier FROM connector_oauth_state ORDER BY rowid ASC"
            ).fetchone()["pkce_verifier"]
        self.assertEqual(endpoint["endpoint_url"], "https://pandadatamcp.pandaaiquant.com/mcp")
        self.assertEqual(endpoint["auth"], "oauth")
        digest = hashlib.sha256(verifier.encode()).digest()
        challenge = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        self.assertEqual(query["code_challenge"], [challenge])
        done = client.get(
            "/api/connectors/oauth/callback",
            params={"code": "panda-code-1", "state": query["state"][0]},
            follow_redirects=False,
        )
        self.assertIn("slug=pandadata", done.headers["location"])
        self.assertNotIn(PANDA_ACCESS, done.headers["location"])
        self.assertNotIn(PANDA_SECRET, done.headers["location"])
        token_body = next(
            body
            for _method, url, _headers, body in self.router.calls
            if url.startswith("https://pandadatamcp.pandaaiquant.com/token")
        )
        self.assertIn(verifier.encode(), token_body or b"")
        self.assertIn(PANDA_SECRET.encode(), token_body or b"")
        self.assertNotIn(PANDA_ACCESS.encode(), token_body or b"")
        item = next(row for row in client.get("/api/connectors/catalog").json()["items"] if row["slug"] == "pandadata")
        self.assertEqual(item["tool_count"], 2)
        self.assertEqual(item["auth"], "oauth")
        found = self._run("mcp_pandadata__search_methods", {"query": "fund"})
        self.assertIn("仓库说明", found)
        self.assertIn("未知工具", self._run("mcp_pandadata__get_stock_daily", {"symbol": "000001.SZ"}))
        self.assertIn("未知工具", self._run("mcp_pandadata__fund_nav", {"code": "000001"}))
        self.assertIn("未知工具", self._run("mcp_pandadata__BatchGetFundNavHistory", {}))
        mcp_calls = [
            (url, headers)
            for method, url, headers, body in self.router.calls
            if method == "POST" and body and b"tools/call" in body and "pandadatamcp" in url
        ]
        self.assertTrue(mcp_calls)
        self.assertTrue(all(url == "https://pandadatamcp.pandaaiquant.com/mcp" for url, _headers in mcp_calls))
        self.assertTrue(all(headers.get("Authorization") == f"Bearer {PANDA_ACCESS}" for _url, headers in mcp_calls))
        self.assertTrue(all(PANDA_SECRET not in url for url, _headers in mcp_calls))
        client.delete("/api/connectors/connections/pandadata")
        self.assertIn("未知工具", self._run("mcp_pandadata__search_methods", {}))

    def test_github_readonly_pat(self) -> None:
        client = _client(7)
        bad = client.post("/api/connectors/connections", json={"slug": "github", "token": "not-a-token"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("个人访问令牌", bad.json()["detail"])
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            created = client.post(
                "/api/connectors/connections",
                json={"slug": "github", "token": GITHUB_TOKEN},
            )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["tool_count"], 1)
        self.assertNotIn(GITHUB_TOKEN, created.text)
        self.assertNotIn(GITHUB_TOKEN, "\n".join(logs.output))
        urls = [url for _method, url, _headers, _body in self.router.calls if "githubcopilot.com" in url]
        self.assertTrue(urls)
        self.assertTrue(all(url.startswith("https://api.githubcopilot.com/mcp/readonly") for url in urls))
        self.assertTrue(all(GITHUB_TOKEN not in url for url in urls))
        with get_conn() as conn:
            endpoint = conn.execute(
                "SELECT endpoint_url FROM connector_catalog WHERE slug = 'github'"
            ).fetchone()["endpoint_url"]
        self.assertEqual(endpoint, "https://api.githubcopilot.com/mcp/readonly")
        text = self._run("mcp_github__get_file_contents", {"path": "README.md"})
        self.assertIn("仓库说明", text)
        self.assertIn("未知工具", self._run("mcp_github__create_or_update_file", {"path": "a"}))
        client.delete("/api/connectors/connections/github")
        self.assertIn("未知工具", self._run("mcp_github__get_file_contents", {}))


if __name__ == "__main__":
    unittest.main()
