# -*- coding: utf-8 -*-
"""邮箱注册/登录/重置密码 + 图形验证码 + 邮箱验证码全流程。"""

from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_scheduler = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.main import app  # noqa: E402


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_scheduler is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_scheduler


class AuthEmailApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)

    def setUp(self):
        # 每个用例清空内存验证码表，避免跨用例残留。
        # 默认只配 Resend，并清掉 Cloudflare，保证既有用例不依赖进程环境。
        self._mail_cfg = {
            "RESEND_API_KEY": auth.config.RESEND_API_KEY,
            "RESEND_FROM": auth.config.RESEND_FROM,
            "RESEND_API_URL": auth.config.RESEND_API_URL,
            "CF_EMAIL_API_TOKEN": auth.config.CF_EMAIL_API_TOKEN,
            "CF_ACCOUNT_ID": auth.config.CF_ACCOUNT_ID,
            "CF_EMAIL_FROM": auth.config.CF_EMAIL_FROM,
            "MAIL_PROVIDER": auth.config.MAIL_PROVIDER,
        }
        auth.config.RESEND_API_KEY = "re_test_only"
        auth.config.RESEND_FROM = "InvstBot <welcome@no-replay.invstbot.com>"
        auth.config.RESEND_API_URL = "https://api.resend.com/emails"
        auth.config.CF_EMAIL_API_TOKEN = None
        auth.config.CF_ACCOUNT_ID = None
        auth.config.CF_EMAIL_FROM = "InvstBot <welcome@no-replay.invstbot.com>"
        auth.config.MAIL_PROVIDER = ""

        def _restore_mail_cfg():
            for key, value in self._mail_cfg.items():
                setattr(auth.config, key, value)

        self.addCleanup(_restore_mail_cfg)
        auth._captcha_store.clear()
        auth._email_code_store.clear()
        auth._register_pending_store.clear()
        auth._email_last_sent.clear()

    def _captcha(self):
        resp = self.client.get("/api/auth/captcha")
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertIn("captcha_id", data)
        raw = base64.b64decode(data["captcha_image"])
        self.assertTrue(raw.startswith(b"\x89PNG"), "captcha_image 应为 PNG base64")
        code = auth._captcha_store[data["captcha_id"]]["code"]
        return data["captcha_id"], code

    def _email_code(self, email):
        return auth._email_code_store[email]["code"]

    def _users_with_email(self, email):
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id, username, email, display_name, password_hash, enabled, preferences "
                "FROM user WHERE email = ?",
                (email.lower(),),
            ).fetchall()
        return [dict(row) for row in rows]

    def _send_login_code(self, email):
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/login/code",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
        return resp

    def _register_verified(self, email, password="secret123"):
        """走完邮箱注册 + 验证流程，返回 verify 响应。"""
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": password,
                    "password_confirm": password,
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            code = self._email_code(email)
            verify = self.client.post(
                "/api/auth/register/verify",
                json={
                    "email": email,
                    "code": code,
                    "register_token": resp.json().get("register_token"),
                },
            )
        return verify

    def test_registration_mail_defaults_use_invstbot_from(self):
        self.assertEqual(
            auth.config.PRODUCT_MAIL_FROM_DEFAULT,
            "InvstBot <welcome@no-replay.invstbot.com>",
        )
        self.assertEqual(auth.config.REGISTER_EMAIL_SUBJECT, "【InvstBot】登录邮箱验证码")
        self.assertNotIn("welcome", auth.config.REGISTER_EMAIL_SUBJECT.lower())
        self.assertEqual(
            auth.config.MYBOT_PUBLIC_ORIGINS,
            ("https://invstbot.com", "https://www.invstbot.com"),
        )
        self.assertEqual(auth.config.MYBOT_WEB_PUBLIC_ORIGIN_DEFAULT, "https://invstbot.com")

    def test_login_code_subject_matches_register(self):
        email = "login-subject@example.com"
        with patch("app.auth._send_email", return_value=True) as send:
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/login/code",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(send.call_args.args[0], email)
        self.assertEqual(send.call_args.args[1], "【InvstBot】登录邮箱验证码")
        self.assertEqual(send.call_args.args[1], auth.config.REGISTER_EMAIL_SUBJECT)

    def test_captcha_endpoint_returns_png_base64(self):
        self._captcha()

    def test_register_fails_when_resend_is_not_configured(self):
        email = "missing-mail-config@example.com"
        existing_email = "existing-mail-config@example.com"
        self._register_verified(existing_email)
        with (
            patch.object(auth.config, "RESEND_API_KEY", None),
            patch.object(auth.config, "CF_EMAIL_API_TOKEN", None),
            patch.object(auth.config, "CF_ACCOUNT_ID", None),
            patch.object(auth.config, "MAIL_PROVIDER", ""),
        ):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertIn("邮箱", resp.json()["detail"])
        self.assertNotIn(email, auth._register_pending_store)
        self.assertNotIn(email, auth._email_code_store)
        self.assertNotIn(email, auth._email_last_sent)

        with (
            patch.object(auth.config, "RESEND_API_KEY", None),
            patch.object(auth.config, "CF_EMAIL_API_TOKEN", None),
            patch.object(auth.config, "CF_ACCOUNT_ID", None),
            patch.object(auth.config, "MAIL_PROVIDER", ""),
        ):
            cid, ccode = self._captcha()
            existing_resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": existing_email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
        self.assertEqual(existing_resp.status_code, 503, existing_resp.text)

    def _configure_cloudflare_only(self):
        auth.config.RESEND_API_KEY = None
        auth.config.CF_EMAIL_API_TOKEN = "cf_test_token"
        auth.config.CF_ACCOUNT_ID = "acct_test_123"
        auth.config.CF_EMAIL_FROM = "InvstBot <welcome@no-replay.invstbot.com>"
        auth.config.MAIL_PROVIDER = ""

    def _configure_both_providers(self):
        auth.config.RESEND_API_KEY = "re_test_only"
        auth.config.RESEND_FROM = "InvstBot <welcome@no-replay.invstbot.com>"
        auth.config.CF_EMAIL_API_TOKEN = "cf_test_token"
        auth.config.CF_ACCOUNT_ID = "acct_test_123"
        auth.config.CF_EMAIL_FROM = "InvstBot <welcome@no-replay.invstbot.com>"
        auth.config.MAIL_PROVIDER = "cloudflare"

    def test_register_sends_when_only_cloudflare_configured(self):
        email = "cf-only@example.com"
        self._configure_cloudflare_only()
        captured = []

        def fake_urlopen(req, timeout=10):
            captured.append(req)
            body = json.dumps(
                {"success": True, "errors": [], "result": {"delivered": [email]}}
            ).encode("utf-8")
            return _FakeMailResp(200, body)

        with patch("app.auth.urllib.request.urlopen", fake_urlopen):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json().get("sent"), True)
        self.assertIn(email, auth._email_code_store)
        self.assertEqual(len(captured), 1)
        req = captured[0]
        self.assertIn(
            "/accounts/acct_test_123/email/sending/send",
            req.full_url,
        )
        self.assertNotIn("resend.com", req.full_url)
        self.assertEqual(req.get_header("Authorization"), "Bearer cf_test_token")
        payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(payload["from"], "InvstBot <welcome@no-replay.invstbot.com>")
        self.assertEqual(payload["subject"], "【InvstBot】登录邮箱验证码")
        self.assertNotIn("welcome", payload["subject"].lower())
        self.assertEqual(payload["to"], email)
        self.assertIn("InvstBot", payload["text"])
        self.assertIn("验证码", payload["text"])
        self.assertNotIn("cf_test_token", payload["text"])

    def test_explicit_resend_without_key_stays_unconfigured_when_cf_present(self):
        email = "resend-explicit-unconfigured@example.com"
        auth.config.MAIL_PROVIDER = "resend"
        auth.config.RESEND_API_KEY = None
        auth.config.CF_EMAIL_API_TOKEN = "cf_test_token"
        auth.config.CF_ACCOUNT_ID = "acct_test_123"
        cid, ccode = self._captcha()
        resp = self.client.post(
            "/api/auth/register",
            json={
                "email": email,
                "password": "secret123",
                "password_confirm": "secret123",
                "captcha_id": cid,
                "captcha_text": ccode,
            },
        )
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertNotIn(email, auth._email_code_store)

    def test_cloudflare_failure_falls_back_to_resend(self):
        failures = {
            "http": urllib.error.HTTPError(
                "https://api.cloudflare.com/client/v4/accounts/acct_test_123/email/sending/send",
                503,
                "unavailable",
                hdrs=None,
                fp=io.BytesIO(
                    b'{"success":false,"errors":[{"code":10100,"message":"email.sending.error.authentication.upstream"}]}'
                ),
            ),
            "success_false": None,
            "network": urllib.error.URLError("timed out"),
        }
        for name in ("http", "success_false", "network"):
            with self.subTest(name=name):
                self._configure_both_providers()
                seen = []

                def fake_urlopen(req, timeout=10, failure_name=name):
                    seen.append(req.full_url)
                    if "cloudflare.com" in req.full_url:
                        if failure_name == "success_false":
                            return _FakeMailResp(
                                200,
                                b'{"success":false,"errors":[{"code":10001,"message":"email.sending.error.invalid_request_schema"}]}',
                            )
                        raise failures[failure_name]
                    return _FakeMailResp(200, b'{"id":"email_123"}')

                with patch("app.auth.urllib.request.urlopen", fake_urlopen):
                    with self.assertLogs("myfund.auth", level="INFO") as logs:
                        ok = auth._send_email(
                            "fallback@example.com", "subj", "hello code"
                        )
                self.assertTrue(ok)
                self.assertEqual(len(seen), 2)
                self.assertIn("cloudflare.com", seen[0])
                self.assertIn("api.resend.com", seen[1])
                joined = "\n".join(logs.output)
                self.assertIn("Cloudflare", joined)
                self.assertIn("Resend", joined)
                self.assertNotIn("cf_test_token", joined)
                self.assertNotIn("re_test_only", joined)

    def test_cloudflare_failure_without_resend_returns_false(self):
        self._configure_cloudflare_only()

        def fake_urlopen(req, timeout=10):
            raise urllib.error.URLError("timed out cf_test_token")

        with patch("app.auth.urllib.request.urlopen", fake_urlopen):
            with self.assertLogs("myfund.auth", level="WARNING") as logs:
                ok = auth._send_email("cf-down@example.com", "subj", "hello")
        self.assertFalse(ok)
        joined = "\n".join(logs.output)
        self.assertIn("无法回退", joined)
        self.assertNotIn("cf_test_token", joined)

    def test_explicit_resend_provider_does_not_call_cloudflare(self):
        auth.config.MAIL_PROVIDER = "resend"
        auth.config.CF_EMAIL_API_TOKEN = "cf_test_token"
        auth.config.CF_ACCOUNT_ID = "acct_test_123"
        auth.config.RESEND_API_KEY = "re_test_only"
        seen = []

        def fake_urlopen(req, timeout=10):
            seen.append(req)
            return _FakeMailResp(200, b'{"id":"email_123"}')

        with patch("app.auth.urllib.request.urlopen", fake_urlopen):
            ok = auth._send_email("resend-only@example.com", "subj", "hello")
        self.assertTrue(ok)
        self.assertEqual(len(seen), 1)
        self.assertIn("api.resend.com", seen[0].full_url)
        self.assertNotIn("cloudflare.com", seen[0].full_url)
        payload = json.loads(seen[0].data.decode("utf-8"))
        self.assertEqual(payload["from"], "InvstBot <welcome@no-replay.invstbot.com>")
        self.assertEqual(payload["to"], "resend-only@example.com")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer re_test_only")

    def test_incomplete_cloudflare_falls_back_to_resend(self):
        auth.config.MAIL_PROVIDER = "cloudflare"
        auth.config.CF_EMAIL_API_TOKEN = "cf_test_token"
        auth.config.CF_ACCOUNT_ID = None
        auth.config.RESEND_API_KEY = "re_test_only"
        seen = []

        def fake_urlopen(req, timeout=10):
            seen.append(req.full_url)
            return _FakeMailResp(200, b'{"id":"email_123"}')

        with patch("app.auth.urllib.request.urlopen", fake_urlopen):
            ok = auth._send_email("partial-cf@example.com", "subj", "hello")
        self.assertTrue(ok)
        self.assertEqual(seen, ["https://api.resend.com/emails"])

    def test_register_cleans_up_when_resend_delivery_fails(self):
        email = "mail-delivery-failed@example.com"
        with patch("app.auth._send_email", return_value=False):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertNotIn(email, auth._register_pending_store)
        self.assertNotIn(email, auth._email_code_store)

    def test_register_email_flow_and_verify(self):
        email = "newuser@example.com"
        verify = self._register_verified(email)
        self.assertEqual(verify.status_code, 200, verify.text)
        vbody = verify.json()
        self.assertEqual(vbody["email"], email)
        self.assertEqual(vbody["username"], email)
        self.assertIn("token", vbody)
        self.assertEqual(vbody["balance"], 2000)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, username, email, display_name FROM user WHERE email = ?",
                (email,),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["display_name"], "newuser")
        self.assertEqual(int(row["id"]), int(vbody["id"]))
        me = self.client.get(
            "/api/user/me",
            headers={"Authorization": f"Bearer {vbody['token']}"},
        )
        self.assertEqual(me.status_code, 200, me.text)
        self.assertNotEqual(me.status_code, 401)
        self.assertEqual(int(me.json()["id"]), int(vbody["id"]))

    def test_register_does_not_create_user_before_verify(self):
        email = "notyet@example.com"
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT id FROM user WHERE email = ?", (email,)
                ).fetchone()
            self.assertIsNone(row)
            self.assertEqual(auth._email_code_store[email]["purpose"], "register")

    def test_register_verify_binds_email_code_and_registration_token(self):
        sessions = {}
        with patch("app.auth._send_email", return_value=True):
            for email in ("register-first@example.com", "register-second@example.com"):
                cid, ccode = self._captcha()
                sent = self.client.post(
                    "/api/auth/register",
                    json={
                        "email": email,
                        "password": "secret123",
                        "password_confirm": "secret123",
                        "captcha_id": cid,
                        "captcha_text": ccode,
                    },
                )
                self.assertEqual(sent.status_code, 200, sent.text)
                sessions[email] = (sent.json()["register_token"], self._email_code(email))
                self.assertEqual(self._users_with_email(email), [])

        first, second = sessions
        first_token, first_code = sessions[first]
        second_token, second_code = sessions[second]
        wrong_token = self.client.post(
            "/api/auth/register/verify",
            json={"email": first, "code": first_code, "register_token": second_token},
        )
        self.assertEqual(wrong_token.status_code, 400, wrong_token.text)
        self.assertEqual(self._users_with_email(first), [])
        self.assertEqual(self._users_with_email(second), [])
        self.assertEqual(self._email_code(first), first_code)
        self.assertEqual(self._email_code(second), second_code)

        # A mismatched registration session must not consume either valid code.
        for email, token, code in ((first, first_token, first_code), (second, second_token, second_code)):
            verified = self.client.post(
                "/api/auth/register/verify",
                json={"email": email, "code": code, "register_token": token},
            )
            self.assertEqual(verified.status_code, 200, verified.text)
            self.assertEqual(verified.json()["email"], email)

    def test_register_verify_replay_cannot_create_or_credit_second_account(self):
        email = "register-replay@example.com"
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            sent = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
        self.assertEqual(sent.status_code, 200, sent.text)
        verification = {
            "email": email,
            "code": self._email_code(email),
            "register_token": sent.json()["register_token"],
        }
        first = self.client.post("/api/auth/register/verify", json=verification)
        self.assertEqual(first.status_code, 200, first.text)
        replay = self.client.post("/api/auth/register/verify", json=verification)
        self.assertEqual(replay.status_code, 400, replay.text)
        self.assertEqual(len(self._users_with_email(email)), 1)
        self.assertNotIn(email, auth._register_pending_store)
        self.assertNotIn(email, auth._email_code_store)
        me = self.client.get(
            "/api/user/me",
            headers={"Authorization": f"Bearer {first.json()['token']}"},
        )
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["balance"], first.json()["balance"])

    def test_register_password_policy_rejects_before_sending_email_or_creating_user(self):
        for index, password in enumerate(("short12", "onlyletters", "12345678")):
            with self.subTest(password=password), patch("app.auth._send_email", return_value=True) as send:
                email = f"register-policy-{index}@example.com"
                cid, ccode = self._captcha()
                result = self.client.post(
                    "/api/auth/register",
                    json={
                        "email": email,
                        "password": password,
                        "password_confirm": password,
                        "captcha_id": cid,
                        "captcha_text": ccode,
                    },
                )
                self.assertEqual(result.status_code, 400, result.text)
                self.assertIn("密码", result.json()["detail"])
                send.assert_not_called()
                self.assertEqual(self._users_with_email(email), [])
                self.assertNotIn(email, auth._register_pending_store)
                self.assertNotIn(email, auth._email_code_store)

    def test_register_email_password_mismatch(self):
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": "mismatch@example.com",
                    "password": "secret123",
                    "password_confirm": "different123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertEqual(resp.json()["detail"], "两次输入的密码不一致")

    def test_register_email_bad_captcha(self):
        with patch("app.auth._send_email", return_value=True):
            cid, _ = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": "badcap@example.com",
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": "ZZZZ",
                },
            )
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertEqual(resp.json()["detail"], "图形验证码错误或已过期")

    def test_register_email_duplicate(self):
        email = "dup@example.com"
        self._register_verified(email)
        with patch("app.auth._send_email", return_value=True):
            cid2, ccode2 = self._captcha()
            resp2 = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid2,
                    "captcha_text": ccode2,
                },
            )
        self.assertEqual(resp2.status_code, 409, resp2.text)
        self.assertEqual(resp2.json()["detail"], "该邮箱已被注册")

    def test_login_by_email(self):
        email = "loginuser@example.com"
        self._register_verified(email)
        cid, ccode = self._captcha()
        resp = self.client.post(
            "/api/auth/login",
            json={
                "email_or_username": email,
                "password": "secret123",
                "captcha_id": cid,
                "captcha_text": ccode,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["email"], email)
        self.assertIn("token", resp.json())

    def test_login_rejects_username_only(self):
        # 需求变更：仅支持邮箱登录，username 登录应被拒绝。
        resp = self.client.post(
            "/api/auth/register",
            json={"username": "legacyuser", "password": "secret123"},
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        login = self.client.post(
            "/api/auth/login",
            json={"username": "legacyuser", "password": "secret123"},
        )
        self.assertEqual(login.status_code, 400, login.text)
        self.assertIn("邮箱", login.json()["detail"])

    def test_login_wrong_password(self):
        resp = self.client.post(
            "/api/auth/register",
            json={"username": "wrongpw", "password": "secret123"},
        )
        self.assertEqual(resp.status_code, 201)
        login = self.client.post(
            "/api/auth/login",
            json={"username": "wrongpw", "password": "nope"},
        )
        self.assertEqual(login.status_code, 400, login.text)

    def test_login_code_and_verify(self):
        email = "codelogin@example.com"
        self._register_verified(email)
        auth._email_last_sent.pop(email, None)
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/login/code",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertTrue(resp.json()["sent"])
            lcode = self._email_code(email)
            verify = self.client.post(
                "/api/auth/login/code/verify",
                json={"email": email, "code": lcode},
            )
        self.assertEqual(verify.status_code, 200, verify.text)
        self.assertEqual(verify.json()["email"], email)
        self.assertIn("token", verify.json())

    def test_login_code_unregistered_email_creates_user_and_session(self):
        """未注册邮箱：发码成功，正确 OTP 建户并返回与登录相同的会话。"""
        email = "otp-new@example.com"
        sent = self._send_login_code(email)
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(sent.json(), {"sent": True})
        self.assertEqual(auth._email_code_store[email]["purpose"], "login")
        self.assertEqual(self._users_with_email(email), [])
        verify = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": self._email_code(email)},
        )
        self.assertEqual(verify.status_code, 200, verify.text)
        body = verify.json()
        self.assertEqual(body["email"], email)
        self.assertEqual(body["username"], email)
        self.assertIn("token", body)
        self.assertEqual(body["balance"], 2000)
        users = self._users_with_email(email)
        self.assertEqual(len(users), 1)
        self.assertEqual(int(users[0]["id"]), int(body["id"]))
        self.assertEqual(users[0]["display_name"], "otp-new")
        self.assertEqual(users[0]["password_hash"], auth._NO_PASSWORD_MARK)
        self.assertEqual(json.loads(users[0]["preferences"])["language"], "zh")
        me = self.client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {body['token']}"},
        )
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(int(me.json()["id"]), int(body["id"]))

        auth._email_last_sent.pop(email, None)
        again = self._send_login_code(email)
        self.assertEqual(again.status_code, 200, again.text)
        second = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": self._email_code(email)},
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(int(second.json()["id"]), int(body["id"]))
        self.assertEqual(len(self._users_with_email(email)), 1)

    def test_login_code_registered_email_does_not_duplicate_user(self):
        """已注册邮箱：正确 OTP 只登录，不新建、不改掉原密码。"""
        email = "otp-existing@example.com"
        created = self._register_verified(email)
        self.assertEqual(created.status_code, 200, created.text)
        user_id = created.json()["id"]
        before = self._users_with_email(email)
        self.assertEqual(len(before), 1)
        password_hash = before[0]["password_hash"]
        self.assertNotEqual(password_hash, auth._NO_PASSWORD_MARK)
        auth._email_last_sent.pop(email, None)
        sent = self._send_login_code(email)
        self.assertEqual(sent.status_code, 200, sent.text)
        self.assertEqual(auth._email_code_store[email]["purpose"], "login")
        verify = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": self._email_code(email)},
        )
        self.assertEqual(verify.status_code, 200, verify.text)
        self.assertEqual(int(verify.json()["id"]), int(user_id))
        self.assertIn("token", verify.json())
        after = self._users_with_email(email)
        self.assertEqual(len(after), 1)
        self.assertEqual(int(after[0]["id"]), int(user_id))
        self.assertEqual(after[0]["password_hash"], password_hash)

    def test_login_code_wrong_otp_does_not_create_user(self):
        email = "otp-wrong@example.com"
        sent = self._send_login_code(email)
        self.assertEqual(sent.status_code, 200, sent.text)
        bad = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": "00000000"},
        )
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertIn("验证码", bad.json()["detail"])
        self.assertEqual(self._users_with_email(email), [])
        self.assertIn(email, auth._email_code_store)

    def test_login_code_expired_otp_does_not_create_user(self):
        email = "otp-expired@example.com"
        sent = self._send_login_code(email)
        self.assertEqual(sent.status_code, 200, sent.text)
        auth._email_code_store[email]["expire"] = time.time() - 1
        bad = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": self._email_code(email)},
        )
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertEqual(self._users_with_email(email), [])
        self.assertNotIn(email, auth._email_code_store)

    def test_login_code_rate_limit_does_not_create_user(self):
        email = "otp-limit@example.com"
        first = self._send_login_code(email)
        self.assertEqual(first.status_code, 200, first.text)
        cid, ccode = self._captcha()
        second = self.client.post(
            "/api/auth/login/code",
            json={"email": email, "captcha_id": cid, "captcha_text": ccode},
        )
        self.assertEqual(second.status_code, 429, second.text)
        self.assertEqual(self._users_with_email(email), [])

    def test_login_code_send_failure_does_not_leave_code_or_user(self):
        email = "otp-send-fail@example.com"
        with patch("app.auth._send_email", return_value=False):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/login/code",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json(), {"sent": True})
        self.assertNotIn(email, auth._email_code_store)
        verify = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": "12345678"},
        )
        self.assertEqual(verify.status_code, 400, verify.text)
        self.assertEqual(self._users_with_email(email), [])

    def test_login_code_disabled_user_does_not_spawn_replacement(self):
        email = "otp-disabled@example.com"
        created = self._register_verified(email)
        self.assertEqual(created.status_code, 200, created.text)
        with get_conn() as conn:
            conn.execute("UPDATE user SET enabled = 0 WHERE email = ?", (email,))
        auth._email_last_sent.pop(email, None)
        sent = self._send_login_code(email)
        self.assertEqual(sent.status_code, 200, sent.text)
        verify = self.client.post(
            "/api/auth/login/code/verify",
            json={"email": email, "code": self._email_code(email)},
        )
        self.assertEqual(verify.status_code, 403, verify.text)
        users = self._users_with_email(email)
        self.assertEqual(len(users), 1)
        self.assertFalse(bool(users[0]["enabled"]))

    def test_password_login_unknown_email_does_not_create_user(self):
        email = "pw-unknown@example.com"
        cid, ccode = self._captcha()
        resp = self.client.post(
            "/api/auth/login",
            json={
                "email": email,
                "password": "secret123",
                "captcha_id": cid,
                "captcha_text": ccode,
            },
        )
        self.assertEqual(resp.status_code, 401, resp.text)
        self.assertEqual(self._users_with_email(email), [])

    def test_forgot_and_reset(self):
        email = "reset@example.com"
        self._register_verified(email, password="oldpass123")
        auth._email_last_sent.pop(email, None)
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/forgot",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertTrue(resp.json()["sent"])
            auth._email_last_sent.pop(email, None)
            rcode = self._email_code(email)
            reset = self.client.post(
                "/api/auth/reset",
                json={"email": email, "code": rcode, "new_password": "newpass123"},
            )
            self.assertEqual(reset.status_code, 200, reset.text)
            self.assertEqual(reset.json(), {"ok": True})
        cid3, ccode3 = self._captcha()
        login = self.client.post(
            "/api/auth/login",
            json={
                "email_or_username": email,
                "password": "newpass123",
                "captcha_id": cid3,
                "captcha_text": ccode3,
            },
        )
        self.assertEqual(login.status_code, 200, login.text)

    def test_reset_rejects_short_password(self):
        email = "short@example.com"
        self._register_verified(email)
        auth._email_last_sent.pop(email, None)
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            self.client.post(
                "/api/auth/forgot",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
            rcode = self._email_code(email)
            resp = self.client.post(
                "/api/auth/reset",
                json={"email": email, "code": rcode, "new_password": "123"},
            )
        self.assertEqual(resp.status_code, 422, resp.text)

    def test_register_verify_rejects_wrong_code(self):
        email = "wrongcode@example.com"
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            resp = self.client.post(
                "/api/auth/register",
                json={
                    "email": email,
                    "password": "secret123",
                    "password_confirm": "secret123",
                    "captcha_id": cid,
                    "captcha_text": ccode,
                },
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            token = resp.json().get("register_token")
            bad = self.client.post(
                "/api/auth/register/verify",
                json={"email": email, "code": "00000000", "register_token": token},
            )
            self.assertEqual(bad.status_code, 400, bad.text)
            self.assertIn("验证码", bad.json()["detail"])
            self.assertIn(email, auth._email_code_store)
            good = self.client.post(
                "/api/auth/register/verify",
                json={
                    "email": email,
                    "code": self._email_code(email),
                    "register_token": token,
                },
            )
        self.assertEqual(good.status_code, 200, good.text)
        self.assertIn("token", good.json())

    def test_login_code_verify_rejects_wrong_code(self):
        email = "wronglogin@example.com"
        self._register_verified(email)
        auth._email_last_sent.pop(email, None)
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            sent = self.client.post(
                "/api/auth/login/code",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
            self.assertEqual(sent.status_code, 200, sent.text)
            bad = self.client.post(
                "/api/auth/login/code/verify",
                json={"email": email, "code": "11111111"},
            )
            self.assertEqual(bad.status_code, 400, bad.text)
            good = self.client.post(
                "/api/auth/login/code/verify",
                json={"email": email, "code": self._email_code(email)},
            )
        self.assertEqual(good.status_code, 200, good.text)
        self.assertIn("token", good.json())

    def test_reset_rejects_wrong_code(self):
        email = "wrongreset@example.com"
        self._register_verified(email, password="oldpass123")
        auth._email_last_sent.pop(email, None)
        with patch("app.auth._send_email", return_value=True):
            cid, ccode = self._captcha()
            self.client.post(
                "/api/auth/forgot",
                json={"email": email, "captcha_id": cid, "captcha_text": ccode},
            )
            bad = self.client.post(
                "/api/auth/reset",
                json={
                    "email": email,
                    "code": "22222222",
                    "new_password": "newpass123",
                },
            )
            self.assertEqual(bad.status_code, 400, bad.text)
            good = self.client.post(
                "/api/auth/reset",
                json={
                    "email": email,
                    "code": self._email_code(email),
                    "new_password": "newpass123",
                },
            )
        self.assertEqual(good.status_code, 200, good.text)

    def test_email_code_cooldown_429(self):
        email = "cooldown@example.com"
        with patch("app.auth._send_email", return_value=True):
            self._register_verified(email)
            cid2, ccode2 = self._captcha()
            resp = self.client.post(
                "/api/auth/forgot",
                json={"email": email, "captcha_id": cid2, "captcha_text": ccode2},
            )
        self.assertEqual(resp.status_code, 429, resp.text)

    def test_auth_me_returns_current_user(self):
        resp = self.client.post(
            "/api/auth/register",
            json={"username": "meuser", "password": "secret123"},
        )
        token = resp.json()["token"]
        me = self.client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(me.status_code, 200, me.text)
        self.assertEqual(me.json()["username"], "meuser")

    def test_google_bind_links_sub_and_consumes_token(self):
        """Google 登录遇已注册邮箱 → 绑定：密码错不耗 token，成功后关联 google_sub 并焚毁。"""
        from app.auth import hash_password as _hp, _issue_google_bind_token

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
                ("binduser", _hp("OldPass123"), "binduser@example.com"),
            )
        bind_token = _issue_google_bind_token("binduser@example.com", "gsub-1")
        # 密码错误：401 且 token 保留
        r = self.client.post(
            "/api/auth/oauth/google/bind",
            json={"bind_token": bind_token, "password": "wrongpass"},
        )
        self.assertEqual(r.status_code, 401, r.text)
        # 密码正确：200，google_sub 已关联
        r2 = self.client.post(
            "/api/auth/oauth/google/bind",
            json={"bind_token": bind_token, "password": "OldPass123"},
        )
        self.assertEqual(r2.status_code, 200, r2.text)
        self.assertEqual(r2.json()["username"], "binduser")
        with get_conn() as conn:
            sub = conn.execute(
                "SELECT google_sub FROM user WHERE username = 'binduser'"
            ).fetchone()["google_sub"]
        self.assertEqual(sub, "gsub-1")
        # token 一次性：重放 400
        r3 = self.client.post(
            "/api/auth/oauth/google/bind",
            json={"bind_token": bind_token, "password": "OldPass123"},
        )
        self.assertEqual(r3.status_code, 400, r3.text)

    def test_no_password_user_can_set_password_without_old(self):
        """Google 建号用户（无密码标记）设置密码无需旧密码；设过后必须验证旧密码。"""
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash, email, google_sub) "
                "VALUES (?, ?, ?, ?)",
                ("nopassuser", auth._NO_PASSWORD_MARK, "nopassuser@example.com", "gsub-2"),
            )
            uid = cur.lastrowid
        token = auth.create_token(uid, "nopassuser")
        headers = {"Authorization": f"Bearer {token}"}
        me = self.client.get("/api/user/me", headers=headers).json()
        self.assertIs(me["has_password"], False)
        # 无旧密码直接设置
        r = self.client.put(
            "/api/user/password",
            headers=headers,
            json={"new_password": "BrandNew123"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        # 设置后 has_password=True，且缺旧密码再改 → 400
        me2 = self.client.get("/api/user/me", headers=headers).json()
        self.assertIs(me2["has_password"], True)
        r2 = self.client.put(
            "/api/user/password",
            headers=headers,
            json={"new_password": "Another123"},
        )
        self.assertEqual(r2.status_code, 400, r2.text)

    # ---- P2-7：token_version 读写失败必须 fail-closed，而不是当 0 / 静默跳过 ----

    def test_password_change_rolls_back_when_token_version_bump_fails(self):
        email = "bumpfail@example.com"
        self._register_verified(email, "OldPass123")
        cid, ccode = self._captcha()
        login = self.client.post(
            "/api/auth/login",
            json={
                "email": email,
                "password": "OldPass123",
                "captcha_id": cid,
                "captcha_text": ccode,
            },
        )
        self.assertEqual(login.status_code, 200, login.text)
        headers = {"Authorization": f"Bearer {login.json()['token']}"}

        def _fail(*_a, **_k):
            raise auth._token_version_unavailable(RuntimeError("pool exhausted"))

        with patch.object(auth, "_bump_token_version", side_effect=_fail):
            r = self.client.put(
                "/api/user/password",
                headers=headers,
                json={"old_password": "OldPass123", "new_password": "NewPass456"},
            )
        # 递增失败要连密码更新一起回滚；用户拿到明确错误，
        # 而非"改密成功但旧 token 仍有效"。
        self.assertEqual(r.status_code, 503, r.text)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT password_hash FROM user WHERE email=?", (email,)
            ).fetchone()
        self.assertTrue(auth.verify_password("OldPass123", row["password_hash"]))
        # 旧 token 仍有效（因为什么都没变），这是一致的状态。
        me = self.client.get("/api/auth/me", headers=headers)
        self.assertEqual(me.status_code, 200)

    def test_token_version_db_error_is_503_not_zero(self):
        class _Conn:
            def execute(self, *_a, **_k):
                raise RuntimeError("connection pool exhausted")

        with self.assertRaises(auth.HTTPException) as ctx:
            auth._read_token_version(1, conn=_Conn())
        self.assertEqual(ctx.exception.status_code, 503)
        with self.assertRaises(auth.HTTPException) as ctx:
            auth._bump_token_version(1, conn=_Conn())
        self.assertEqual(ctx.exception.status_code, 503)

    # ---- P2-9：IP 维度锁只针对"同 IP 打多个账号"，回环地址不参与 ----

    def _wrong_login(self, email: str, client=None):
        cid, ccode = self._captcha()
        return (client or self.client).post(
            "/api/auth/login",
            json={
                "email": email,
                "password": "definitely-wrong",
                "captcha_id": cid,
                "captcha_text": ccode,
            },
        )

    def test_single_account_failures_do_not_lock_shared_ip(self):
        auth._login_failures.clear()
        # TestClient 的 client.host 是 "testclient"，非回环，会参与 IP 维度。
        victim = "victim-ip@example.com"
        for _ in range(auth._LOGIN_FAIL_LIMIT):
            self.assertEqual(self._wrong_login(victim).status_code, 401)
        # 邮箱维度已锁
        self.assertEqual(self._wrong_login(victim).status_code, 429)
        # 同 IP 的另一个账号不受影响（旧逻辑此处会 429）
        other = "bystander-ip@example.com"
        self.assertEqual(self._wrong_login(other).status_code, 401)
        entry = auth._login_failures.get("ip:testclient")
        self.assertIsNotNone(entry)
        self.assertFalse(entry.get("locked_until"))

    def test_multi_account_spray_from_one_ip_is_locked(self):
        auth._login_failures.clear()
        for i in range(auth._LOGIN_FAIL_LIMIT):
            email = f"spray-{i % auth._LOGIN_IP_LOCK_MIN_ACCOUNTS}@example.com"
            self.assertEqual(self._wrong_login(email).status_code, 401)
        # 第 9 个账号：邮箱维度未锁，但 IP 维度已锁
        self.assertEqual(self._wrong_login("fresh-target@example.com").status_code, 429)
        auth._login_failures.clear()

    def test_loopback_client_skips_ip_dimension(self):
        auth._login_failures.clear()
        loopback = TestClient(app, client=("127.0.0.1", 50000))
        for i in range(auth._LOGIN_FAIL_LIMIT):
            email = f"loop-{i}@example.com"
            self.assertEqual(self._wrong_login(email, client=loopback).status_code, 401)
        # 8 个不同账号都失败了，但不应有任何 ip: 键，其他人照常可登录
        self.assertFalse([k for k in auth._login_failures if k.startswith("ip:")])
        self.assertEqual(
            self._wrong_login("loop-new@example.com", client=loopback).status_code, 401
        )
        auth._login_failures.clear()


class _FakeMailResp:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


if __name__ == "__main__":
    unittest.main()
