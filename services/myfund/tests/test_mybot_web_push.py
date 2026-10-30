# -*- coding: utf-8 -*-
"""关页 Web Push：订阅多设备，只在 run_finished 后旁路投递。"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import socket
import ssl
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app
from app.mybot import _finish_run
from app.mybot_events import (
    get_hub,
    publish_run_finished_for,
    publish_run_started_from_row,
    reset_user_event_hub,
)
from app.mybot_push import (
    _default_sender,
    _PinnedPushHTTPSConnection,
    _PushHTTPSession,
    _push_public_addresses,
    build_push_payload,
    endpoint_hash,
    save_push_subscription,
    set_delivery_inline,
    set_push_sender,
    should_push_finish,
    valid_vapid_public_key,
    valid_push_endpoint,
    PushPlan,
    PushSubscriptionIn,
    PushTarget,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


_P256 = _b64(b"\x04" + (b"\x11" * 64))
_AUTH = _b64(b"\x22" * 16)
_ANSWER = "机密回答原文不要出现在推送里"
_USER_TEXT = "用户原话不要推进离线通道"


def _vapid_pair() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    numbers = key.public_key().public_numbers()
    raw = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    return _b64(raw), private


def _register(client: TestClient, username: str) -> dict:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    if response.status_code >= 400:
        response = client.post(
            "/api/auth/login",
            json={"email": f"{username}@example.com", "password": "pass1234"},
        )
    assert response.status_code < 400, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _keys() -> dict:
    return {"p256dh": _P256, "auth": _AUTH}


class WebPushRuleTests(unittest.TestCase):
    def test_default_origins_and_all_finishes_flag(self):
        for origin in ("schedule", "wake", "once", " SCHEDULE "):
            self.assertTrue(should_push_finish(origin, all_finishes=False), origin)
        self.assertFalse(should_push_finish("message", all_finishes=False))
        self.assertFalse(should_push_finish("", all_finishes=False))
        self.assertTrue(should_push_finish("message", all_finishes=True))

    def test_payload_allowlist_has_no_answer_fields(self):
        payload = build_push_payload(
            bot_id=3,
            run_id=9,
            status="succeeded",
            title="早盘喝水",
            bot_name="助手",
        )
        self.assertEqual(
            set(payload),
            {"bot_id", "run_id", "status", "title", "summary"},
        )
        self.assertEqual(payload["title"], "早盘喝水")
        self.assertEqual(payload["summary"], "助手 · 已完成")
        self.assertNotIn("answer", payload)
        self.assertNotIn("user_message", payload)
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(_ANSWER, blob)
        self.assertNotIn(_USER_TEXT, blob)

    def test_schema_and_migration_are_create_only(self):
        self.assertIn("mybot_push_subscription", SCHEMA)
        self.assertIn("mybot_push_pref", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_push_subscription", MYSQL_SCHEMA)
        self.assertIn("mybot_push_subscription", MYSQL_TABLES)
        self.assertIn("mybot_push_pref", MYSQL_TABLES)
        self.assertLess(
            MYSQL_TABLES.index("mybot_push_subscription"),
            MYSQL_TABLES.index("mybot"),
        )
        path = (
            Path(__file__).resolve().parents[1]
            / "migrations"
            / "20261027_mybot_web_push.sql"
        )
        text = path.read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_push_subscription", text)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_push_pref", text)
        code = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("--")
        )
        scrubbed = code.upper().replace("ON UPDATE CURRENT_TIMESTAMP", "")
        self.assertIsNone(re.search(r"\bUPDATE\b", scrubbed))
        self.assertIsNone(re.search(r"\bINSERT\b", scrubbed))
        self.assertIsNone(re.search(r"\bDELETE\b", scrubbed))
        self.assertNotIn("MYBOT_DECISION_ROUTING=ON", scrubbed)
        self.assertNotIn("MYBOT_DECISION_CUTOVER=ON", scrubbed)


def _dns_answer(*addresses):
    return [
        (
            socket.AF_INET6 if ":" in address else socket.AF_INET,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
            "",
            (address, 443),
        )
        for address in addresses
    ]


class WebPushEndpointSecurityTests(unittest.TestCase):
    def test_supported_browser_providers_preserve_opaque_paths_and_queries(self):
        for endpoint in (
            "https://fcm.googleapis.com/wp/opaque-token",
            "https://fcm.googleapis.com/fcm/send/legacy-token",
            "https://updates.push.services.mozilla.com/wpush/v2/opaque-token",
            "https://web.push.apple.com/Q/token",
            "https://eu.web.push.apple.com/opaque-token?key=a%2Bb",
            "https://wns2-by3p.notify.windows.com/?token=a%2Fb%3D",
            "https://Fcm.GoogleApis.Com:443/wp/token",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertTrue(valid_push_endpoint(endpoint))

    def test_endpoint_validation_rejects_ssrf_and_authority_confusion(self):
        for endpoint in (
            "http://127.0.0.1:8010/internal/review-probe",
            "http://localhost/internal",
            "https://127.0.0.1/internal",
            "https://169.254.169.254/latest/meta-data/",
            "https://100.100.100.200/latest/meta-data/",
            "https://[::1]/",
            "https://[::ffff:127.0.0.1]/",
            "https://10.0.0.1/",
            "https://evil.example/push",
            "https://fcm.googleapis.com.evil.example/wp/token",
            "https://evilnotify.windows.com/push",
            "https://evilpush.apple.com/push",
            "https://fcm.googleapis.com@evil.example/push",
            "https://evil.example@fcm.googleapis.com/wp/token",
            "https://@fcm.googleapis.com/wp/token",
            "https://fcm.googleapis.com:8443/wp/token",
            "http://fcm.googleapis.com/wp/token",
            "https://fcm.googleapis.com./wp/token",
            "https://fcm.googleapis.com/wp/token#fragment",
            "https://fcm.googleapis.com/wp/token#",
            "https://fcm.googleapis.com/wp/to\x00ken",
            "https://fcm.googleapis.com\n.evil.example/wp/token",
            "https://fcm.googleapis.com:invalid/wp/token",
            "https://[",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertFalse(valid_push_endpoint(endpoint))

    def test_resolver_rejects_private_metadata_and_transition_addresses(self):
        for address in (
            "127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254",
            "100.100.100.200", "0.0.0.0", "224.0.0.1", "::1", "::",
            "fe80::1", "fc00::1", "ff02::1", "::ffff:127.0.0.1",
            "64:ff9b::a9fe:a9fe", "2002:7f00:1::1",
        ):
            with self.subTest(address=address), patch(
                "app.mybot_push.socket.getaddrinfo", return_value=_dns_answer(address),
            ):
                with self.assertRaises(ValueError):
                    _push_public_addresses("fcm.googleapis.com")

    def test_mixed_public_private_dns_answer_fails_closed(self):
        with patch(
            "app.mybot_push.socket.getaddrinfo",
            return_value=_dns_answer("142.250.72.10", "127.0.0.1"),
        ), patch("app.mybot_push.socket.socket") as sock:
            with self.assertRaises(ValueError):
                _PushHTTPSession().post(
                    "https://fcm.googleapis.com/wp/token", data=b"encrypted", headers={},
                )
            sock.assert_not_called()

    def test_dns_failure_and_empty_answer_never_open_a_socket(self):
        for answer in ([], socket.gaierror("test DNS unavailable")):
            with self.subTest(answer=type(answer).__name__), patch(
                "app.mybot_push.socket.getaddrinfo",
                **({"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}),
            ), patch("app.mybot_push.socket.socket") as sock:
                with self.assertRaises((OSError, ValueError)):
                    _PushHTTPSession().post(
                        "https://fcm.googleapis.com/wp/token", data=b"encrypted", headers={},
                    )
                sock.assert_not_called()

    def test_real_pywebpush_pins_dns_and_ignores_proxy_environment(self):
        _public, private = _vapid_pair()
        key = ec.generate_private_key(ec.SECP256R1())
        public = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )
        endpoint = "https://fcm.googleapis.com/wp/token?key=a%2Bb"
        target = PushTarget(endpoint, _b64(public), _AUTH)
        plan = PushPlan(1, 1, {"bot_id": 1, "run_id": 1}, (target,), private, "mailto:test@example.com")
        raw_sock = Mock()
        tls_sock = Mock()
        tls_sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 201 Created\r\nContent-Length: 0\r\n\r\n")
        context = Mock()
        context.wrap_socket.return_value = tls_sock
        with patch.dict(os.environ, {
            "HTTPS_PROXY": "http://127.0.0.1:8080", "HTTP_PROXY": "http://127.0.0.1:8080",
        }), patch(
            "app.mybot_push.socket.getaddrinfo",
            side_effect=[_dns_answer("142.250.72.10"), _dns_answer("127.0.0.1")],
        ) as dns, patch(
            "app.mybot_push.socket.socket", return_value=raw_sock,
        ), patch(
            "app.mybot_push.ssl.create_default_context", return_value=context,
        ), patch("requests.sessions.Session.request") as request:
            _default_sender(target, plan.payload, plan)
            dns.assert_called_once_with("fcm.googleapis.com", 443, type=socket.SOCK_STREAM)
            raw_sock.connect.assert_called_once_with(("142.250.72.10", 443))
            context.wrap_socket.assert_called_once_with(raw_sock, server_hostname="fcm.googleapis.com")
            request.assert_not_called()
            wire = b"".join(call.args[0] for call in tls_sock.sendall.call_args_list)
            self.assertIn(b"POST /wp/token?key=a%2Bb HTTP/1.1\r\n", wire)
            self.assertIn(b"Host: fcm.googleapis.com\r\n", wire)
            self.assertIn(b"content-encoding: aes128gcm\r\n", wire.lower())
            self.assertIn(b"authorization: vapid ", wire.lower())

    def test_pinned_connection_keeps_tls_hostname_and_certificate_verification(self):
        conn = _PinnedPushHTTPSConnection("fcm.googleapis.com", socket.AF_INET, "142.250.72.10", 10)
        self.assertTrue(conn._context.check_hostname)
        self.assertEqual(conn._context.verify_mode, ssl.CERT_REQUIRED)

    def test_tls_error_closes_raw_socket(self):
        raw_sock = Mock()
        context = Mock()
        context.wrap_socket.side_effect = ssl.SSLCertVerificationError("test untrusted certificate")
        with patch("app.mybot_push.socket.socket", return_value=raw_sock), patch(
            "app.mybot_push.ssl.create_default_context", return_value=context,
        ):
            conn = _PinnedPushHTTPSConnection("fcm.googleapis.com", socket.AF_INET, "142.250.72.10", 10)
            with self.assertRaises(ssl.SSLCertVerificationError):
                conn.connect()
            raw_sock.close.assert_called_once()

    def test_legacy_unsafe_subscription_is_blocked_before_any_network(self):
        for endpoint in ("http://127.0.0.1:8010/internal", "https://evil.example/push"):
            target = PushTarget(endpoint, _P256, _AUTH)
            plan = PushPlan(1, 1, {}, (target,), "unused", "mailto:test@example.com")
            with self.subTest(endpoint=endpoint), patch("pywebpush.webpush") as push, patch(
                "app.mybot_push.socket.getaddrinfo",
            ) as dns:
                with self.assertRaises(ValueError):
                    _default_sender(target, {}, plan)
                push.assert_not_called()
                dns.assert_not_called()

    def test_push_redirects_are_returned_not_followed(self):
        for status in (301, 302, 303, 307, 308):
            connection = Mock()
            reply = Mock(status=status, reason="Redirect")
            reply.getheaders.return_value = [("Location", "http://169.254.169.254/latest/meta-data/")]
            reply.read.return_value = b""
            connection.getresponse.return_value = reply
            with self.subTest(status=status), patch(
                "app.mybot_push.socket.getaddrinfo", return_value=_dns_answer("142.250.72.10"),
            ) as dns, patch(
                "app.mybot_push._PinnedPushHTTPSConnection", return_value=connection,
            ):
                response = _PushHTTPSession().post(
                    "https://fcm.googleapis.com/wp/token", data=b"encrypted", headers={},
                )
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.headers["Location"], "http://169.254.169.254/latest/meta-data/")
                connection.request.assert_called_once_with("POST", "/wp/token", body=b"encrypted", headers={})
                dns.assert_called_once()
                connection.close.assert_called_once()

    def test_ipv6_only_push_provider_is_supported(self):
        with patch(
            "app.mybot_push.socket.getaddrinfo", return_value=_dns_answer("2607:f8b0:4004:c1b::bc"),
        ):
            self.assertEqual(_push_public_addresses("fcm.googleapis.com"), [
                (socket.AF_INET6, "2607:f8b0:4004:c1b::bc"),
            ])

    def test_unreachable_address_falls_back_without_dns_or_post_retry(self):
        failed = Mock()
        failed.connect.side_effect = OSError("test IPv4 egress unavailable")
        connected = Mock()
        reply = Mock(status=201, reason="Created")
        reply.getheaders.return_value = []
        reply.read.return_value = b""
        connected.getresponse.return_value = reply
        with patch(
            "app.mybot_push.socket.getaddrinfo",
            return_value=_dns_answer("142.250.72.10", "2607:f8b0:4004:c1b::bc"),
        ) as dns, patch(
            "app.mybot_push._PinnedPushHTTPSConnection", side_effect=[failed, connected],
        ) as connection:
            response = _PushHTTPSession().post(
                "https://fcm.googleapis.com/wp/token", data=b"encrypted", headers={},
            )
            self.assertEqual(response.status_code, 201)
            dns.assert_called_once()
            self.assertEqual(connection.call_count, 2)
            self.assertEqual(connection.call_args_list[1].args[:3], (
                "fcm.googleapis.com", socket.AF_INET6, "2607:f8b0:4004:c1b::bc",
            ))
            failed.request.assert_not_called()
            failed.close.assert_called_once()
            connected.request.assert_called_once()
            connected.close.assert_called_once()

    def test_failed_post_is_not_retried_on_another_address(self):
        connected = Mock()
        connected.request.side_effect = OSError("test connection lost after sending")
        with patch(
            "app.mybot_push.socket.getaddrinfo", return_value=_dns_answer("142.250.72.10", "142.250.72.11"),
        ) as dns, patch(
            "app.mybot_push._PinnedPushHTTPSConnection", return_value=connected,
        ) as connection:
            with self.assertRaises(OSError):
                _PushHTTPSession().post(
                    "https://fcm.googleapis.com/wp/token", data=b"encrypted", headers={},
                )
            dns.assert_called_once()
            connection.assert_called_once()
            connected.request.assert_called_once()
            connected.close.assert_called_once()

    def test_real_pywebpush_error_responses_remain_compatible(self):
        from pywebpush import WebPushException
        from app.mybot_push import _status_code

        _public, private = _vapid_pair()
        key = ec.generate_private_key(ec.SECP256R1())
        public = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )
        endpoint = "https://fcm.googleapis.com/wp/token"
        target = PushTarget(endpoint, _b64(public), _AUTH)
        plan = PushPlan(1, 1, {"bot_id": 1}, (target,), private, "mailto:test@example.com")
        for status in (404, 410, 429, 500, 302, 307):
            reply = Mock(status=status, reason="Test response")
            reply.getheaders.return_value = [
                ("Content-Type", "application/json"),
                ("Location", "http://127.0.0.1/internal"),
            ]
            reply.read.return_value = b'{"error":"test-provider-error"}'
            conn = Mock()
            conn.getresponse.return_value = reply
            with self.subTest(status=status), patch(
                "app.mybot_push.socket.getaddrinfo", return_value=_dns_answer("142.250.72.10"),
            ) as dns, patch(
                "app.mybot_push._PinnedPushHTTPSConnection", return_value=conn,
            ):
                with self.assertRaises(WebPushException) as captured:
                    _default_sender(target, plan.payload, plan)
                self.assertEqual(_status_code(captured.exception), status)
                response = captured.exception.response
                self.assertEqual(response.json(), {"error": "test-provider-error"})
                self.assertEqual(response.url, endpoint)
                self.assertEqual(response.headers["location"], "http://127.0.0.1/internal")
                conn.request.assert_called_once()
                conn.close.assert_called_once()
                dns.assert_called_once()


class WebPushDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "mybot_push_alice")
        cls.bob = _register(cls.client, "mybot_push_bob")
        cls.public, cls.private = _vapid_pair()
        os.environ["MYBOT_VAPID_PUBLIC_KEY"] = cls.public
        os.environ["MYBOT_VAPID_PRIVATE_KEY"] = cls.private
        os.environ["MYBOT_VAPID_SUBJECT"] = "mailto:push-test@example.com"

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("MYBOT_VAPID_PUBLIC_KEY", None)
        os.environ.pop("MYBOT_VAPID_PRIVATE_KEY", None)
        os.environ.pop("MYBOT_VAPID_SUBJECT", None)

    def setUp(self):
        reset_user_event_hub()
        set_delivery_inline(True)
        with get_conn() as conn:
            conn.execute("DELETE FROM mybot_push_subscription")
            conn.execute("DELETE FROM mybot_push_pref")
        self.sent: list = []

        def capture(target, payload, plan):
            self.sent.append((target, dict(payload), plan))

        set_push_sender(capture)

    def tearDown(self):
        set_push_sender(None)
        set_delivery_inline(False)

    def _uid_for_bot(self, bot_id: int) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (int(bot_id),),
            ).fetchone()
        self.assertIsNotNone(row)
        return int(row["user_id"])

    def _bot(self, headers, name="推送") -> tuple[int, int]:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": ""},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        return bot_id, self._uid_for_bot(bot_id)

    def _run(self, uid: int, bot_id: int, origin: str, *, task_id: int | None = None) -> int:
        with get_conn() as conn:
            if task_id is None:
                cur = conn.execute(
                    "INSERT INTO mybot_run "
                    "(user_id, bot_id, status, user_message, origin, answer) "
                    "VALUES (?, ?, 'running', ?, ?, '')",
                    (uid, bot_id, _USER_TEXT, origin),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO mybot_run "
                    "(user_id, bot_id, status, user_message, origin, "
                    "schedule_task_id, answer) "
                    "VALUES (?, ?, 'running', ?, ?, ?, '')",
                    (uid, bot_id, _USER_TEXT, origin, task_id),
                )
            return int(cur.lastrowid)

    def _subscribe(self, user_id: int, endpoint: str) -> None:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_push_subscription "
                "(user_id, endpoint, endpoint_hash, p256dh, auth) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, endpoint, endpoint_hash(endpoint), _P256, _AUTH),
            )

    def _assert_quiet(self, payload: dict) -> None:
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(_ANSWER, blob)
        self.assertNotIn(_USER_TEXT, blob)
        self.assertNotIn("answer", payload)
        self.assertNotIn("user_message", payload)
        self.assertEqual(
            set(payload) <= {"bot_id", "run_id", "status", "title", "summary"},
            True,
        )

    def test_schedule_finish_pushes_title_not_answer(self):
        bot_id, uid = self._bot(self.alice, "助手")
        with get_conn() as conn:
            task = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, bot_id, name, description, task_type, schedule_type, "
                "schedule_value, symbols, proposal, clarification) "
                "VALUES (?, ?, '早盘喝水', '', 'custom', 'daily', '09:00', '[]', '{}', '[]')",
                (uid, bot_id),
            )
            task_id = int(task.lastrowid)
        run_id = self._run(uid, bot_id, "schedule", task_id=task_id)
        self._subscribe(uid, "https://push.example/alice-phone")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        self.assertEqual(len(self.sent), 1)
        target, payload, _plan = self.sent[0]
        self.assertEqual(target.endpoint, "https://push.example/alice-phone")
        self.assertEqual(payload["bot_id"], bot_id)
        self.assertEqual(payload["run_id"], run_id)
        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["title"], "早盘喝水")
        self.assertIn("助手", payload["summary"])
        self.assertIn("已完成", payload["summary"])
        self._assert_quiet(payload)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn(_ANSWER, row["answer"])
        finished = [
            item
            for item in get_hub().history(uid)
            if int(item["run_id"]) == run_id and item["kind"] == "run_finished"
        ]
        self.assertEqual(finished[0]["title"], "早盘喝水")
        self.assertNotIn("answer", finished[0])

    def test_message_finish_stays_quiet_until_all_finishes(self):
        bot_id, uid = self._bot(self.alice, "聊天")
        self._subscribe(uid, "https://push.example/alice-desk")
        run_id = self._run(uid, bot_id, "message")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        self.assertEqual(self.sent, [])
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_push_pref (user_id, all_finishes) VALUES (?, 1)",
                (uid,),
            )
            cur = conn.execute(
                "INSERT INTO mybot_run "
                "(user_id, bot_id, status, user_message, origin, answer) "
                "VALUES (?, ?, 'running', ?, 'message', '')",
                (uid, bot_id, _USER_TEXT),
            )
            second = int(cur.lastrowid)
        _finish_run(second, status="failed", error="停")
        self.assertEqual(len(self.sent), 1)
        payload = self.sent[0][1]
        self.assertNotIn("title", payload)
        self.assertIn("未完成", payload["summary"])
        self._assert_quiet(payload)

    def test_wake_and_once_push_without_schedule_title(self):
        bot_id, uid = self._bot(self.alice, "唤醒")
        self._subscribe(uid, "https://push.example/wake")
        for origin in ("wake", "once"):
            self.sent.clear()
            run_id = self._run(uid, bot_id, origin)
            publish_run_finished_for(
                run_id=run_id,
                user_id=uid,
                bot_id=bot_id,
                status="succeeded",
            )
            self.assertEqual(len(self.sent), 1, origin)
            self.assertNotIn("title", self.sent[0][1])
            self._assert_quiet(self.sent[0][1])

    def test_started_and_duplicate_finish_do_not_push(self):
        bot_id, uid = self._bot(self.alice, "一次")
        run_id = self._run(uid, bot_id, "schedule")
        self._subscribe(uid, "https://push.example/once-only")
        publish_run_started_from_row(run_id)
        self.assertEqual(self.sent, [])
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        self.assertEqual(len(self.sent), 1)

    def test_two_devices_and_expired_endpoint_is_dropped(self):
        bot_id, uid = self._bot(self.alice, "多设备")
        self._subscribe(uid, "https://push.example/phone")
        self._subscribe(uid, "https://push.example/laptop")

        def flaky(target, payload, plan):
            self.sent.append((target, dict(payload), plan))
            if target.endpoint.endswith("/phone"):
                exc = RuntimeError("gone")
                exc.response = type("R", (), {"status_code": 410})()
                raise exc

        set_push_sender(flaky)
        run_id = self._run(uid, bot_id, "wake")
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        self.assertEqual(
            {item[0].endpoint for item in self.sent},
            {"https://push.example/phone", "https://push.example/laptop"},
        )
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT endpoint FROM mybot_push_subscription WHERE user_id = ?",
                (uid,),
            ).fetchall()
        self.assertEqual([row["endpoint"] for row in rows], ["https://push.example/laptop"])

    def test_sender_failure_does_not_block_terminal_row(self):
        bot_id, uid = self._bot(self.alice, "失败")
        self._subscribe(uid, "https://push.example/down")

        def boom(target, payload, plan):
            raise RuntimeError("push down")

        set_push_sender(boom)
        run_id = self._run(uid, bot_id, "once")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertTrue(
            any(
                item["kind"] == "run_finished" and int(item["run_id"]) == run_id
                for item in get_hub().history(uid)
            )
        )

    def test_no_subscription_does_not_send(self):
        bot_id, uid = self._bot(self.alice, "空")
        run_id = self._run(uid, bot_id, "schedule")
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        self.assertEqual(self.sent, [])

    def test_pem_loads_for_pywebpush(self):
        from py_vapid import Vapid

        self.assertTrue(valid_vapid_public_key(self.public))
        vapid = Vapid.from_pem(self.private.encode("utf-8"))
        headers = vapid.sign(
            {"sub": "mailto:push-test@example.com", "aud": "https://push.example"}
        )
        self.assertIn("Authorization", headers)

    def test_routes_require_auth_and_keep_subscriptions_per_user(self):
        missing = self.client.get("/api/mybots/push")
        self.assertEqual(missing.status_code, 401, missing.text)
        saved = os.environ.pop("MYBOT_VAPID_PUBLIC_KEY")
        try:
            bare = self.client.get("/api/mybots/push", headers=self.alice)
            self.assertEqual(bare.status_code, 200, bare.text)
            self.assertFalse(bare.json()["configured"])
            blocked = self.client.put(
                "/api/mybots/push/subscription",
                headers=self.alice,
                json={"endpoint": "https://fcm.googleapis.com/wp/nope", "keys": _keys()},
            )
            self.assertEqual(blocked.status_code, 503, blocked.text)
        finally:
            os.environ["MYBOT_VAPID_PUBLIC_KEY"] = saved

        bad = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.alice,
            json={"endpoint": "http://evil.example/push", "keys": _keys()},
        )
        self.assertEqual(bad.status_code, 400, bad.text)

        alice_bot, alice_id = self._bot(self.alice, "甲")
        bob_bot, bob_id = self._bot(self.bob, "乙")
        self.assertNotEqual(alice_id, bob_id)
        first = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.alice,
            json={"endpoint": "https://fcm.googleapis.com/wp/shared-browser", "keys": _keys()},
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["endpoints"], ["https://fcm.googleapis.com/wp/shared-browser"])
        self.assertTrue(first.json()["configured"])
        self.assertFalse(first.json()["all_finishes"])
        second = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.alice,
            json={"endpoint": "https://fcm.googleapis.com/wp/alice-tablet", "keys": _keys()},
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(len(second.json()["endpoints"]), 2)

        bob_view = self.client.get("/api/mybots/push", headers=self.bob)
        self.assertEqual(bob_view.json()["endpoints"], [])
        stolen = self.client.request(
            "DELETE",
            "/api/mybots/push/subscription",
            headers=self.bob,
            json={"endpoint": "https://fcm.googleapis.com/wp/alice-tablet"},
        )
        self.assertEqual(stolen.status_code, 200, stolen.text)
        still = self.client.get("/api/mybots/push", headers=self.alice)
        self.assertIn("https://fcm.googleapis.com/wp/alice-tablet", still.json()["endpoints"])

        moved = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.bob,
            json={"endpoint": "https://fcm.googleapis.com/wp/shared-browser", "keys": _keys()},
        )
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()["endpoints"], ["https://fcm.googleapis.com/wp/shared-browser"])
        alice_left = self.client.get("/api/mybots/push", headers=self.alice)
        self.assertNotIn("https://fcm.googleapis.com/wp/shared-browser", alice_left.json()["endpoints"])

        pref = self.client.patch(
            "/api/mybots/push",
            headers=self.bob,
            json={"all_finishes": True},
        )
        self.assertEqual(pref.status_code, 200, pref.text)
        self.assertTrue(pref.json()["all_finishes"])
        self.assertFalse(alice_left.json()["all_finishes"])
        alice_again = self.client.get("/api/mybots/push", headers=self.alice)
        self.assertFalse(alice_again.json()["all_finishes"])

        removed = self.client.request(
            "DELETE",
            "/api/mybots/push/subscription",
            headers=self.bob,
            json={"endpoint": "https://fcm.googleapis.com/wp/shared-browser"},
        )
        self.assertEqual(removed.json()["endpoints"], [])
        self.assertNotEqual(alice_bot, bob_bot)

    def test_device_cap_drops_oldest(self):
        _bot, uid = self._bot(self.alice, "上限")
        for index in range(21):
            body = PushSubscriptionIn.model_validate(
                {
                    "endpoint": f"https://fcm.googleapis.com/wp/cap-{uid}-{index}",
                    "keys": _keys(),
                }
            )
            save_push_subscription(uid, body)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT endpoint FROM mybot_push_subscription WHERE user_id = ? "
                "AND endpoint LIKE ? ORDER BY id",
                (uid, f"https://fcm.googleapis.com/wp/cap-{uid}-%"),
            ).fetchall()
        endpoints = [row["endpoint"] for row in rows]
        self.assertEqual(len(endpoints), 20)
        self.assertNotIn(f"https://fcm.googleapis.com/wp/cap-{uid}-0", endpoints)
        self.assertIn(f"https://fcm.googleapis.com/wp/cap-{uid}-20", endpoints)

    def test_subscription_route_rejects_untrusted_providers_without_network(self):
        with patch("app.mybot_push.socket.getaddrinfo") as dns:
            for endpoint in (
                "http://127.0.0.1:8010/internal",
                "https://169.254.169.254/latest/meta-data/",
                "https://evil.example/push",
                "https://fcm.googleapis.com.evil.example/wp/token",
                "https://fcm.googleapis.com:8443/wp/token",
                "https://[",
            ):
                with self.subTest(endpoint=endpoint):
                    response = self.client.put(
                        "/api/mybots/push/subscription", headers=self.alice,
                        json={"endpoint": endpoint, "keys": _keys()},
                    )
                    self.assertEqual(response.status_code, 400, response.text)
            dns.assert_not_called()


if __name__ == "__main__":
    unittest.main()
