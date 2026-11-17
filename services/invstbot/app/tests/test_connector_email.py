# -*- coding: utf-8 -*-
"""邮箱授权码连接器：目录、凭证、工具名，以及草稿不会发信。"""
from __future__ import annotations

import asyncio
import json
import os
import smtplib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_KEY_ENC_KEY"] = "connector-email-key-0123456789"
os.environ["MYFUND_ALLOW_DEV_SECRET"] = "1"
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["JWT_SECRET"] = "connector-email-jwt-secret-not-production"

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.agent_runtime import _run_handler  # noqa: E402
from app.auth import get_current_user  # noqa: E402
from app.connector_email import (  # noqa: E402
    ALLOWED_HOSTS,
    EXPOSED_TOOLS,
    MAILBOX_SLUGS,
    NO_TLS,
    PROVIDERS,
    StdlibMail,
    _mailbox_name,
    draft_bytes,
    set_mail_transport,
    smtp_security,
    summarize_message,
)
from app.connector_market import (  # noqa: E402
    ensure_connector_schema,
    reset_connector_runtime,
)
from app.connector_oauth import ConnectorError  # noqa: E402
from app.connector_policy import email_tool_allowed  # noqa: E402
from app.connector_routes import router  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.secret_store import decrypt_secret  # noqa: E402

QQ_CODE = "qqauthcode123456"
GMAIL_CODE = "abcdefghijklmnop"
GMAIL_SPACED = "abcd efgh ijkl mnop"


def _client(user_id: int) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: {"id": user_id, "username": "u"}
    return TestClient(app)


class FakeMail:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.fail = ""

    def smtp_login(self, *, host, port, mode, user, password):  # noqa: ANN001
        self.calls.append(("smtp_login", host, port, mode, user))
        self._maybe_fail(password)

    def receive_login(self, *, protocol, host, port, user, password):  # noqa: ANN001
        self.calls.append(("receive_login", protocol, host, port, user))
        self._maybe_fail(password)

    def list_messages(self, *, protocol, host, port, user, password, limit, days):  # noqa: ANN001
        self.calls.append(("list", protocol, host, limit, days))
        self._maybe_fail(password)
        return [
            {
                "uid": "15",
                "from": "news@example.com",
                "subject": "周报",
                "date": "Wed, 28 Oct 2026 01:02:03 +0000",
            }
        ]

    def read_message(self, *, protocol, host, port, user, password, uid):  # noqa: ANN001
        self.calls.append(("read", protocol, host, uid))
        self._maybe_fail(password)
        return {
            "uid": uid,
            "from": "news@example.com",
            "to": user,
            "subject": "周报",
            "date": "Wed, 28 Oct 2026 01:02:03 +0000",
            "body": f"正文里夹着授权码 {password}",
        }

    def save_draft(self, *, host, port, user, password, raw):  # noqa: ANN001
        self.calls.append(("draft", host, bytes(raw)))
        self._maybe_fail(password)
        return "[Gmail]/Drafts" if "gmail" in host else "Drafts"

    def _maybe_fail(self, password: str) -> None:
        if self.fail == "auth":
            raise smtplib.SMTPAuthenticationError(535, b"535 authentication failed")
        if self.fail == "boom":
            raise RuntimeError(password)


class EmailConnectorTests(unittest.TestCase):
    def setUp(self) -> None:
        with get_conn() as conn:
            conn.execute("DROP TABLE IF EXISTS user_connection")
            conn.execute("DROP TABLE IF EXISTS connector_catalog")
            ensure_connector_schema(conn)
        reset_connector_runtime()
        self.mail = FakeMail()
        set_mail_transport(self.mail)

    def tearDown(self) -> None:
        reset_connector_runtime()

    def _run(self, name: str, arguments: dict | None = None, user_id: int = 7) -> str:
        text, _icon = asyncio.run(
            _run_handler(
                name,
                arguments or {},
                [name],
                {"user_id": user_id, "surface": "mybot_local"},
            )
        )
        return text

    def _connect(self, client: TestClient, **body):
        payload = {"slug": "qqmail", "token": QQ_CODE, "email": "me@qq.com"}
        payload.update(body)
        return client.post("/api/connectors/connections", json=payload)

    def test_provider_table_matches_email_mcp_and_refuses_cleartext(self) -> None:
        self.assertEqual(PROVIDERS["qq"].smtp.host, "smtp.qq.com")
        self.assertEqual(PROVIDERS["qq"].smtp.port, 587)
        self.assertEqual(smtp_security(PROVIDERS["qq"].smtp), "starttls")
        self.assertEqual(PROVIDERS["163"].pop3.host, "pop.163.com")
        self.assertTrue(PROVIDERS["163"].use_pop3)
        self.assertEqual(smtp_security(PROVIDERS["163"].smtp), "ssl")
        self.assertEqual(PROVIDERS["gmail"].imap.host, "imap.gmail.com")
        self.assertEqual(smtp_security(PROVIDERS["gmail"].smtp), "starttls")
        self.assertEqual(PROVIDERS["sina"].imap.host, "imap.sina.com")
        self.assertEqual(PROVIDERS["outlook"].imap.host, "outlook.office365.com")
        self.assertEqual(PROVIDERS["sohu"].smtp.port, 25)
        self.assertEqual(smtp_security(PROVIDERS["sohu"].smtp), "starttls")
        for gone in ("exmail", "aliyun", "aliyun-enterprise", "netease-enterprise"):
            self.assertNotIn(gone, PROVIDERS)
        self.assertNotIn("smtp.exmail.qq.com", ALLOWED_HOSTS)
        self.assertNotIn("imap.qiye.aliyun.com", ALLOWED_HOSTS)
        self.assertEqual(MAILBOX_SLUGS, {"qqmail", "netease", "gmailbox", "outlook", "sinamail", "sohumail"})
        self.assertEqual({item["name"] for item in __import__("app.connector_email", fromlist=["tool_defs"]).tool_defs()}, EXPOSED_TOOLS)
        self.assertNotIn("send_email", EXPOSED_TOOLS)
        self.assertFalse(email_tool_allowed("send_email"))
        self.assertTrue(email_tool_allowed("create_draft"))
        self.assertEqual(
            _mailbox_name(b'(\\Drafts) "/" "[Gmail]/Drafts"'),
            "[Gmail]/Drafts",
        )

    def test_catalog_offers_authcode_and_retires_gmail_oauth(self) -> None:
        client = _client(7)
        items = {row["slug"]: row for row in client.get("/api/connectors/catalog").json()["items"]}
        self.assertNotIn("email", items)
        qq = items["qqmail"]
        self.assertEqual(qq["name"], "QQ 邮箱")
        self.assertEqual(qq["credential_form"], "email_authcode")
        self.assertEqual(qq["providers"], [])
        self.assertEqual(qq["email_placeholder"], "name@qq.com")
        self.assertIn("授权码", qq["credential_hint"])
        self.assertIn("163", items["netease"]["name"])
        self.assertIn("126", items["netease"]["name"])
        self.assertIn("yeah", items["netease"]["name"])
        gmailbox = items["gmailbox"]
        self.assertEqual(gmailbox["name"], "Gmail")
        self.assertIn("应用专用密码", gmailbox["credential_hint"])
        self.assertTrue(any("185833" in link["url"] for link in gmailbox["help_links"]))
        self.assertTrue(any(link["url"].startswith("https://github.com/timecyber/email-mcp") for link in qq["help_links"]))
        for slug in ("qqmail", "netease", "gmailbox", "outlook", "sinamail", "sohumail"):
            self.assertEqual(items[slug]["providers"], [])
            self.assertNotIn("企业", items[slug]["summary"])
        gmail = items["gmail"]
        self.assertEqual(gmail["availability"], "stub")
        self.assertEqual(gmail["auth"], "oauth")
        self.assertIn("邮箱", gmail["credential_hint"])
        started = client.post("/api/connectors/oauth/start", json={"slug": "gmail"})
        self.assertEqual(started.status_code, 400)
        self.assertIn("应用专用密码", started.json()["detail"])

    def test_connect_gmail_and_qq_then_read_without_logging_the_code(self) -> None:
        client = _client(7)
        with self.assertLogs("app.connector_market", level="INFO") as logs:
            created = self._connect(
                client,
                slug="gmailbox",
                email="person@gmail.com",
                token=GMAIL_SPACED,
                provider="qq",
            )
        self.assertEqual(created.status_code, 200, created.text)
        self.assertNotIn(GMAIL_CODE, created.text)
        self.assertNotIn(GMAIL_SPACED, created.text)
        self.assertNotIn(GMAIL_CODE, "\n".join(logs.output))
        self.assertEqual(created.json()["tool_count"], len(EXPOSED_TOOLS))
        self.assertTrue(created.json()["connected"])
        hosts = [call[1] for call in self.mail.calls if call[0] == "smtp_login"]
        self.assertEqual(hosts, ["smtp.gmail.com"])
        self.assertEqual(self.mail.calls[0][3], "starttls")
        self.assertIn(("receive_login", "imap", "imap.gmail.com", 993, "person@gmail.com"), self.mail.calls)
        with get_conn() as conn:
            sealed = conn.execute(
                "SELECT credential_enc FROM user_connection WHERE user_id = 7 AND slug = 'gmailbox'"
            ).fetchone()["credential_enc"]
        stored = json.loads(decrypt_secret(sealed))
        self.assertEqual(stored["auth_code"], GMAIL_CODE)
        self.assertEqual(stored["provider"], "gmail")
        self.assertNotIn(GMAIL_CODE, sealed)

        self.mail.calls.clear()
        listed = self._run("mcp_gmailbox__get_recent_emails", {"limit": 5, "days": 3})
        self.assertIn("uid=15", listed)
        self.assertIn("周报", listed)
        self.assertNotIn(GMAIL_CODE, listed)
        self.assertEqual(self.mail.calls[-1][0], "list")
        self.assertEqual(self.mail.calls[-1][1], "imap")

        body = self._run("mcp_gmailbox__get_email_content", {"uid": "15", "password": "other-secret-value"})
        self.assertIn("周报", body)
        self.assertNotIn(GMAIL_CODE, body)
        self.assertIn("***", body)
        self.assertNotIn("other-secret-value", body)

        self.mail.calls.clear()
        draft = self._run(
            "mcp_gmailbox__create_draft",
            {"to": "a@example.com", "subject": "hi\r\nBcc: evil@example.com", "text": "先留着"},
        )
        self.assertIn("没有发信", draft)
        self.assertIn("Drafts", draft)
        self.assertEqual([call[0] for call in self.mail.calls], ["draft"])
        raw = self.mail.calls[0][2]
        self.assertNotIn(b"\nBcc:", raw)
        self.assertNotIn(b"\r\nBcc:", raw)
        self.assertIn(b"Subject: hi Bcc: evil@example.com", raw)

        blocked = self._run("mcp_gmailbox__send_email", {"to": "a@example.com", "text": "x"})
        self.assertIn("未知工具", blocked)
        self.assertIn("未知工具", self._run("mcp_gmailbox__setup_email_account", {"password": QQ_CODE}))
        client.delete("/api/connectors/connections/gmailbox")
        self.assertIn("未知工具", self._run("mcp_gmailbox__get_recent_emails", {}))

    def test_qq_and_163_stay_connected_together(self) -> None:
        client = _client(7)
        qq = self._connect(client, email="me@qq.com", token=QQ_CODE, provider="gmail")
        self.assertEqual(qq.status_code, 200, qq.text)
        self.assertEqual(self.mail.calls[0][:4], ("smtp_login", "smtp.qq.com", 587, "starttls"))
        self.assertIn(("receive_login", "imap", "imap.qq.com", 993, "me@qq.com"), self.mail.calls)
        fox = self._connect(client, email="me@foxmail.com", token=QQ_CODE)
        self.assertEqual(fox.status_code, 200, fox.text)
        self.mail.calls.clear()
        yeah = self._connect(client, slug="netease", email="me@yeah.net", token=QQ_CODE)
        self.assertEqual(yeah.status_code, 200, yeah.text)
        mail126 = self._connect(client, slug="netease", email="me@126.com", token=QQ_CODE)
        self.assertEqual(mail126.status_code, 200, mail126.text)
        self.assertIn(("receive_login", "pop3", "pop.163.com", 995, "me@126.com"), self.mail.calls)
        self.assertEqual([call for call in self.mail.calls if call[0] == "smtp_login"][0][3], "ssl")
        outlook = self._connect(client, slug="outlook", email="me@hotmail.com", token=QQ_CODE)
        self.assertEqual(outlook.status_code, 200, outlook.text)
        sina = self._connect(client, slug="sinamail", email="me@sina.cn", token=QQ_CODE)
        self.assertEqual(sina.status_code, 200, sina.text)
        sohu = self._connect(client, slug="sohumail", email="me@sohu.com", token=QQ_CODE)
        self.assertEqual(sohu.status_code, 200, sohu.text)
        catalog = {row["slug"]: row for row in client.get("/api/connectors/catalog").json()["items"]}
        for slug in ("qqmail", "netease", "outlook", "sinamail", "sohumail"):
            self.assertTrue(catalog[slug]["connected"], slug)
        self.assertFalse(catalog["gmailbox"]["connected"])
        self.mail.calls.clear()
        self.assertIn("uid=15", self._run("mcp_qqmail__get_recent_emails", {}))
        self.assertEqual(self.mail.calls[-1][1], "imap")
        self.mail.calls.clear()
        self.assertEqual(self._run("mcp_netease__get_recent_emails", {}) and self.mail.calls[-1][1], "pop3")
        draft = self._run(
            "mcp_netease__create_draft",
            {"to": "a@example.com", "subject": "不能发", "text": "只读"},
        )
        self.assertIn("POP3", draft)
        self.assertIn("改走发信", draft)
        self.assertEqual(self.mail.calls, [("list", "pop3", "pop.163.com", 10, 3)])
        self.assertIn("uid=15", self._run("mcp_qqmail__get_recent_emails", {}))
        stranger = self._run("mcp_netease__get_recent_emails", {}, user_id=8)
        self.assertIn("未知工具", stranger)

    def test_enterprise_provider_and_validation_do_not_store_a_bad_code(self) -> None:
        client = _client(7)
        missing = self._connect(client, email="", token=QQ_CODE)
        self.assertEqual(missing.status_code, 400)
        self.assertIn("邮箱", missing.json()["detail"])
        self.assertEqual(self.mail.calls, [])
        short = self._connect(client, email="me@qq.com", token="short")
        self.assertEqual(short.status_code, 400)
        self.assertIn("授权码", short.json()["detail"])
        self.assertNotIn("short", short.text)
        unknown = self._connect(client, email="me@company.com", token=QQ_CODE, provider="exmail")
        self.assertEqual(unknown.status_code, 400)
        self.assertIn("qq.com", unknown.json()["detail"])
        self.assertNotIn("企业", unknown.json()["detail"])
        self.assertEqual(self.mail.calls, [])
        wrong = self._connect(client, slug="gmailbox", email="me@qq.com", token=QQ_CODE)
        self.assertEqual(wrong.status_code, 400)
        self.assertIn("gmail.com", wrong.json()["detail"])
        retired = client.post(
            "/api/connectors/connections",
            json={"slug": "email", "token": QQ_CODE, "email": "me@qq.com", "provider": "qq"},
        )
        self.assertEqual(retired.status_code, 404)
        self.mail.fail = "auth"
        bad = self._connect(client, email="me@qq.com", token=QQ_CODE)
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertNotIn(QQ_CODE, bad.text)
        self.assertIn("授权码被拒绝", bad.json()["detail"])
        with get_conn() as conn:
            rows = conn.execute("SELECT id FROM user_connection").fetchall()
        self.assertEqual(list(rows), [])

        self.mail.fail = "boom"
        with self.assertLogs("app.connector_email", level="WARNING") as logs:
            boom = self._connect(client, email="me@qq.com", token=QQ_CODE)
        self.assertEqual(boom.status_code, 502, boom.text)
        self.assertNotIn(QQ_CODE, boom.text)
        self.assertNotIn(QQ_CODE, "\n".join(logs.output))
        self.assertIn(("smtp_login", "smtp.qq.com", 587, "starttls", "me@qq.com"), self.mail.calls)

        self.mail.fail = ""
        self.mail.calls.clear()
        qq = self._connect(client, email="me@qq.com", token=QQ_CODE)
        self.assertEqual(qq.status_code, 200, qq.text)
        names = self._run("mcp_qqmail__list_supported_providers", {})
        self.assertIn("QQ 邮箱", names)
        self.assertIn("qq.com", names)
        self.assertNotIn("腾讯企业邮", names)
        self.assertNotIn("阿里云", names)
        self.assertNotIn(QQ_CODE, names)
        checked = self._run("mcp_qqmail__test_email_connection", {})
        self.assertIn("连接正常", checked)
        self.assertIn("不会发信", checked)

    def test_stdlib_upgrades_to_starttls_before_login(self) -> None:
        order: list[str] = []

        class FakeSMTP:
            def __init__(self, host, port, timeout=None):  # noqa: ANN001
                order.append(f"open:{host}:{port}")

            def ehlo(self):
                order.append("ehlo")

            def has_extn(self, name):  # noqa: ANN001
                return name == "starttls"

            def starttls(self, context=None):  # noqa: ANN001
                order.append("starttls")

            def login(self, user, password):  # noqa: ANN001
                order.append("login")
                self.password = password

            def quit(self):
                order.append("quit")

        with patch("app.connector_email.smtplib.SMTP", FakeSMTP):
            StdlibMail().smtp_login(
                host="smtp.gmail.com",
                port=587,
                mode="starttls",
                user="a@gmail.com",
                password=GMAIL_CODE,
            )
        self.assertLess(order.index("starttls"), order.index("login"))
        self.assertNotIn(GMAIL_CODE, " ".join(order))

        class ClearSMTP(FakeSMTP):
            def has_extn(self, name):  # noqa: ANN001
                return False

            def login(self, user, password):  # noqa: ANN001
                raise AssertionError("login without tls")

        with patch("app.connector_email.smtplib.SMTP", ClearSMTP):
            with self.assertRaises(ConnectorError) as caught:
                StdlibMail().smtp_login(
                    host="smtp.sohu.com",
                    port=25,
                    mode="starttls",
                    user="a@sohu.com",
                    password=QQ_CODE,
                )
        self.assertIn(NO_TLS, str(caught.exception))

        with patch("app.connector_email.smtplib.SMTP", side_effect=AssertionError("called")):
            with self.assertRaises(ConnectorError):
                StdlibMail().smtp_login(
                    host="evil.example",
                    port=587,
                    mode="starttls",
                    user="a@evil.example",
                    password=QQ_CODE,
                )

        summary = summarize_message(
            b"From: a@example.com\r\nSubject: =?utf-8?b?5rWL6K+V?=\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\nhello\r\n",
            "3",
        )
        self.assertEqual(summary["subject"], "测试")
        self.assertIn("hello", summary["body"])
        raw = draft_bytes("me@qq.com", ["a@example.com"], "主题", "正文", [])
        self.assertIn(b"Subject:", raw)
        self.assertNotIn(b"\nBcc:", raw)


if __name__ == "__main__":
    unittest.main()
