# -*- coding: utf-8 -*-
"""消息通道：迁移幂等 / CRUD / 脱敏 / outbox / 适配器 mock。"""

from __future__ import annotations

import asyncio
import email as email_lib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_prev_db = os.environ.get("DB_PATH")
_prev_sched = os.environ.get("MYFUND_SCHEDULER_ENABLED")
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def setUpModule():
    os.environ["DB_PATH"] = _db.name
    os.environ["MYFUND_AGIM_ENABLED"] = "0"
    os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"


def tearDownModule():
    if _prev_db is None:
        os.environ.pop("DB_PATH", None)
    else:
        os.environ["DB_PATH"] = _prev_db
    if _prev_sched is None:
        os.environ.pop("MYFUND_SCHEDULER_ENABLED", None)
    else:
        os.environ["MYFUND_SCHEDULER_ENABLED"] = _prev_sched


from fastapi.testclient import TestClient  # noqa: E402

from app.db import (  # noqa: E402
    _migrate_automation_runtime,
    _migrate_notification_tables,
    get_conn,
    init_db,
)
from app.main import app  # noqa: E402
from app.tests import activate_created, post_automation_ready  # noqa: E402
from app.notify import (  # noqa: E402
    ADAPTER_REGISTRY,
    CONTEXT_TTL_SEC,
    DingtalkWebhookAdapter,
    EmailAdapter,
    FEISHU_OAUTH_NEED_APP,
    FEISHU_OAUTH_SCOPE,
    FEISHU_WEBHOOK_NO_BIND,
    FeishuWebhookAdapter,
    QQ_NO_GROUP_HINT,
    QqOfficialAdapter,
    SendResult,
    WECHAT_EXPIRED_HINT,
    WechatIlinkAdapter,
    dingtalk_webhook_sign,
    extract_notify_channel,
    feishu_authorize_url,
    feishu_oauth_state,
    feishu_webhook_sign,
    notification_retry_loop,
    parse_feishu_oauth_state,
    pick_notify_channel,
    process_notification_outbox,
    render_qr_data_url,
    resolve_channel,
    send_notification,
)

EMAIL_CONFIG = {
    "smtpHost": "smtp.example.com",
    "smtpPort": 465,
    "useSSL": True,
    "fromAddr": "noreply@example.com",
    "authCode": "super-secret-auth",
    "recipients": ["a@example.com", "b@example.com"],
}

FEISHU_CONFIG = {
    "mode": "webhook",
    "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
    "secret": "feishu-bot-secret",
}

FEISHU_OAUTH_CONFIG = {
    "mode": "app_oauth",
    "appId": "cli_demo_app",
    "appSecret": "feishu-app-secret",
}

DINGTALK_CONFIG = {
    "mode": "webhook",
    "webhook": "https://oapi.dingtalk.com/robot/send?access_token=demo",
    "secret": "dingtalk-bot-secret",
}

QQ_CONFIG = {
    "appId": "qq-app-id",
    "clientSecret": "qq-client-secret",
    "groupOpenId": "qq-group-openid",
}


class MigrateNotificationTests(unittest.TestCase):
    def test_migrate_creates_three_tables_idempotent(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _migrate_notification_tables(conn)
        names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        self.assertIn("notification_channel", names)
        self.assertIn("notification_binding", names)
        self.assertIn("notification_outbox", names)
        outbox_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(notification_outbox)")
        }
        self.assertTrue(
            {
                "next_attempt_at",
                "max_attempts",
                "backoff_seconds",
                "idempotency_key",
            }
            <= outbox_cols
        )
        ch_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(notification_channel)")
        }
        self.assertTrue(
            {
                "id",
                "user_id",
                "platform",
                "enabled",
                "is_default",
                "config",
                "created_at",
                "updated_at",
            }
            <= ch_cols
        )
        _migrate_notification_tables(conn)
        names2 = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        self.assertEqual(names, names2)
        conn.close()

    def test_init_db_idempotent_includes_notification_tables(self):
        init_db()
        init_db()
        names = {
            r[0]
            for r in get_conn()
            .execute("SELECT name FROM sqlite_master WHERE type='table'")
            .fetchall()
        }
        self.assertIn("notification_channel", names)
        self.assertIn("notification_binding", names)
        self.assertIn("notification_outbox", names)
        ch_cols = {
            r[1]
            for r in get_conn().execute("PRAGMA table_info(notification_channel)")
        }
        self.assertIn("is_default", ch_cols)
        task_cols = {
            r[1] for r in get_conn().execute("PRAGMA table_info(automation_task)")
        }
        self.assertIn("notify_channel", task_cols)

    def test_migrate_alters_legacy_tables(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE notification_channel ("
            "id INTEGER PRIMARY KEY, user_id INTEGER, platform TEXT, "
            "enabled INTEGER, config TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute(
            "CREATE TABLE automation_task ("
            "id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT)"
        )
        conn.execute(
            "CREATE TABLE automation_run (id INTEGER PRIMARY KEY, status TEXT)"
        )
        _migrate_notification_tables(conn)
        _migrate_automation_runtime(conn)
        ch_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(notification_channel)")
        }
        task_cols = {
            r[1] for r in conn.execute("PRAGMA table_info(automation_task)")
        }
        self.assertIn("is_default", ch_cols)
        self.assertIn("notify_channel", task_cols)
        _migrate_notification_tables(conn)
        _migrate_automation_runtime(conn)
        conn.close()


class FeishuSignTests(unittest.TestCase):
    def test_sign_stable_hmac_sha256(self):
        sig = feishu_webhook_sign("1710000000", "test-secret")
        self.assertEqual(sig, "uwGIsK7rKyRLgQ8KG3x2l2ScpJoWV11zCbp39UuciqA=")
        again = feishu_webhook_sign("1710000000", "test-secret")
        self.assertEqual(sig, again)
        self.assertNotEqual(sig, feishu_webhook_sign("1710000001", "test-secret"))


class FeishuOauthUnitTests(unittest.TestCase):
    def test_authorize_url_contains_signed_state_and_scope(self):
        from app.notify import Channel

        channel = Channel(
            id=42,
            user_id=1,
            platform="feishu",
            enabled=True,
            config=dict(FEISHU_OAUTH_CONFIG),
        )
        url = feishu_authorize_url(channel, "http://127.0.0.1:8010")
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertTrue(url.startswith("https://open.feishu.cn/open-apis/authen/v1/authorize"))
        self.assertEqual(qs["app_id"][0], "cli_demo_app")
        self.assertEqual(qs["scope"][0], FEISHU_OAUTH_SCOPE)
        self.assertEqual(
            qs["redirect_uri"][0],
            "http://127.0.0.1:8010/api/channels/feishu/callback",
        )
        state = qs["state"][0]
        self.assertTrue(state.startswith("42."))
        self.assertEqual(parse_feishu_oauth_state(state), 42)
        self.assertIsNone(parse_feishu_oauth_state("42.deadbeefdeadbeef"))
        self.assertEqual(feishu_oauth_state(42), state)

    def test_oauth_send_success_and_401_retry(self):
        adapter = FeishuWebhookAdapter()
        channel = type("C", (), {})()
        channel.config = dict(FEISHU_OAUTH_CONFIG)
        channel.platform = "feishu"
        binding = type("B", (), {})()
        binding.platform_user_id = "ou_bound"
        from app.notify import Message

        class _Token:
            status_code = 200

            def json(self):
                return {"app_access_token": "app-tok", "expire": 7200}

        class _Msg:
            def __init__(self, status, payload):
                self.status_code = status
                self.text = ""
                self._payload = payload

            def json(self):
                return self._payload

        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.side_effect = [
            _Token(),
            _Msg(401, {"msg": "unauthorized"}),
            _Token(),
            _Msg(200, {"code": 0}),
        ]
        with patch("app.notify.httpx.Client", return_value=fake):
            result = adapter.send(channel, binding, Message("T", "hello", ""))
        self.assertTrue(result.ok)
        self.assertEqual(fake.post.call_count, 4)
        token_url = str(fake.post.call_args_list[0][0][0])
        self.assertIn("/open-apis/auth/v3/app_access_token/internal", token_url)
        msg_call = fake.post.call_args_list[3]
        self.assertIn("/open-apis/im/v1/messages", str(msg_call[0][0]))
        self.assertEqual(msg_call[1]["params"]["receive_id_type"], "open_id")
        self.assertEqual(msg_call[1]["headers"]["Authorization"], "Bearer app-tok")
        self.assertEqual(msg_call[1]["json"]["receive_id"], "ou_bound")
        self.assertEqual(msg_call[1]["json"]["msg_type"], "text")
        self.assertEqual(json.loads(msg_call[1]["json"]["content"])["text"], "hello")
        adapter.invalidate_token()


class DingtalkSignTests(unittest.TestCase):
    def test_sign_stable_hmac_sha256_urlencode(self):
        sig = dingtalk_webhook_sign("1710000000000", "test-secret")
        self.assertEqual(sig, "PY5YVxh7%2FTc90sLFVHz7Sf6nZfG%2F2yrxrPOpBFro05Q%3D")
        again = dingtalk_webhook_sign("1710000000000", "test-secret")
        self.assertEqual(sig, again)
        self.assertNotEqual(sig, dingtalk_webhook_sign("1710000000001", "test-secret"))


class WechatAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = WechatIlinkAdapter()
        self.channel = type("C", (), {})()
        self.channel.config = {"ilink_user_id": "user@im.wechat"}
        self.channel.platform = "wechat"
        self.binding = type("B", (), {})()
        self.binding.platform_user_id = "user@im.wechat"
        from app.notify import Message

        self.message = Message("T", "hello", "")

    def tearDown(self):
        self.adapter.clear_context()

    def test_expired_context_returns_expired(self):
        result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.detail.get("status"), "expired")
        self.assertEqual(result.error, WECHAT_EXPIRED_HINT)

        self.adapter.set_context("user@im.wechat", "tok", expires_at=time.time() - 1)
        result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.detail.get("status"), "expired")
        self.assertIsNone(self.adapter.get_context("user@im.wechat"))

    def test_valid_context_sends_success(self):
        self.adapter.set_context("user@im.wechat", "ctx-live")

        class _Resp:
            status_code = 200

            def json(self):
                return {"ret": 0}

        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.return_value = _Resp()
        with (
            patch("app.notify.resolve_wechat_bot_token", return_value="bot-token"),
            patch("app.notify.httpx.Client", return_value=fake),
        ):
            result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertTrue(result.ok)
        kwargs = fake.post.call_args
        self.assertTrue(str(kwargs[0][0]).endswith("/ilink/bot/sendmessage"))
        self.assertEqual(kwargs[1]["json"]["msg"]["context_token"], "ctx-live")
        self.assertEqual(kwargs[1]["json"]["msg"]["to_user_id"], "user@im.wechat")

    def test_session_expired_clears_token(self):
        self.adapter.set_context("user@im.wechat", "stale-token")

        class _Resp:
            status_code = 200

            def json(self):
                return {"ret": -14, "errmsg": "SESSION_EXPIRED"}

        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.return_value = _Resp()
        with (
            patch("app.notify.resolve_wechat_bot_token", return_value="bot-token"),
            patch("app.notify.httpx.Client", return_value=fake),
        ):
            result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "SESSION_EXPIRED")
        self.assertEqual(result.detail.get("status"), "expired")
        self.assertIsNone(self.adapter.get_context("user@im.wechat"))

    def test_ingest_updates_refreshes_ttl(self):
        self.adapter.ingest_updates(
            {
                "msgs": [
                    {"from_user_id": "u1", "context_token": "fresh"},
                    {"from_user_id": "", "context_token": "x"},
                ]
            }
        )
        self.assertEqual(self.adapter.get_context("u1"), "fresh")
        row = self.adapter._context["u1"]
        self.assertGreater(row["expires_at"], time.time() + CONTEXT_TTL_SEC - 5)


class QrRenderTests(unittest.TestCase):
    def test_empty_returns_none(self):
        self.assertIsNone(render_qr_data_url(""))
        self.assertIsNone(render_qr_data_url(None))

    def test_no_backend_returns_none_without_raise(self):
        with (
            patch("app.notify._render_qr_via_python", return_value=None),
            patch("app.notify._render_qr_via_node", return_value=None),
        ):
            self.assertIsNone(render_qr_data_url("weixin://bind/demo"))

    def test_python_backend_and_env_adaptive(self):
        with patch(
            "app.notify._render_qr_via_python",
            return_value="data:image/png;base64,QQ",
        ):
            self.assertEqual(render_qr_data_url("weixin://x"), "data:image/png;base64,QQ")
        out = render_qr_data_url("weixin://bind/demo")
        if out is not None:
            self.assertTrue(out.startswith("data:image"))


class QqAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = QqOfficialAdapter()
        self.channel = type("C", (), {})()
        self.channel.config = dict(QQ_CONFIG)
        self.channel.platform = "qq"
        self.binding = type("B", (), {})()
        self.binding.platform_user_id = "qq-group-openid"
        from app.notify import Message

        self.message = Message("T", "hello", "")

    def tearDown(self):
        self.adapter.invalidate_token()

    def _token_resp(self, token="tok-a"):
        class _Resp:
            status_code = 200

            def json(self):
                return {"access_token": token, "expires_in": 7200}

        return _Resp()

    def _msg_resp(self, status=200, payload=None):
        class _Resp:
            status_code = status
            text = ""

            def json(self):
                return payload if payload is not None else {"id": "m1"}

        return _Resp()

    def test_missing_group_returns_error(self):
        self.channel.config["groupOpenId"] = ""
        self.binding.platform_user_id = ""
        result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, QQ_NO_GROUP_HINT)

    def test_token_cached_across_sends(self):
        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.side_effect = [
            self._token_resp(),
            self._msg_resp(),
            self._msg_resp(),
        ]
        with patch("app.notify.httpx.Client", return_value=fake):
            r1 = self.adapter.send(self.channel, self.binding, self.message)
            r2 = self.adapter.send(self.channel, self.binding, self.message)
        self.assertTrue(r1.ok)
        self.assertTrue(r2.ok)
        self.assertEqual(fake.post.call_count, 3)
        first_url = fake.post.call_args_list[0][0][0]
        self.assertTrue(str(first_url).startswith("https://bots.qq.com/app/getAppAccessToken"))
        msg_url = fake.post.call_args_list[1][0][0]
        self.assertIn("/v2/groups/qq-group-openid/messages", str(msg_url))
        body = fake.post.call_args_list[1][1]["json"]
        self.assertEqual(body["msg_type"], 0)
        self.assertEqual(body["content"], "hello")
        self.assertEqual(
            fake.post.call_args_list[1][1]["headers"]["Authorization"], "QQBot tok-a"
        )

    def test_send_failure(self):
        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.side_effect = [
            self._token_resp(),
            self._msg_resp(400, {"message": "bad request"}),
        ]
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "bad request")
        self.assertEqual(result.detail.get("status_code"), 400)

    def test_401_refreshes_token_once(self):
        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.side_effect = [
            self._token_resp("tok-1"),
            self._msg_resp(401, {"message": "unauthorized"}),
            self._token_resp("tok-2"),
            self._msg_resp(200, {"id": "m2"}),
        ]
        with patch("app.notify.httpx.Client", return_value=fake):
            result = self.adapter.send(self.channel, self.binding, self.message)
        self.assertTrue(result.ok)
        self.assertEqual(fake.post.call_count, 4)
        self.assertEqual(
            fake.post.call_args_list[3][1]["headers"]["Authorization"], "QQBot tok-2"
        )


class NotifyApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        a = cls.client.post(
            "/api/auth/register",
            json={"username": "notify_owner", "password": "pass1234"},
        )
        if a.status_code >= 400:
            a = cls.client.post(
                "/api/auth/login",
                json={"email": "notify_owner@example.com", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {a.json()['token']}"}
        b = cls.client.post(
            "/api/auth/register",
            json={"username": "notify_other", "password": "pass1234"},
        )
        if b.status_code >= 400:
            b = cls.client.post(
                "/api/auth/login",
                json={"email": "notify_other@example.com", "password": "pass1234"},
            )
        cls.other = {"Authorization": f"Bearer {b.json()['token']}"}
        # 登录仅支持邮箱：注册后补 email（须在两用户都注册完成后执行）
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET email = 'notify_owner@example.com' WHERE username = 'notify_owner'"
            )
            conn.execute(
                "UPDATE user SET email = 'notify_other@example.com' WHERE username = 'notify_other'"
            )

    def setUp(self):
        with get_conn() as conn:
            conn.execute("DELETE FROM notification_outbox")
            conn.execute("DELETE FROM notification_binding")
            conn.execute("DELETE FROM notification_channel")

    def _create_email(self, headers=None, config=None, **extra):
        body = {"platform": "email", "config": config or EMAIL_CONFIG}
        body.update(extra)
        return self.client.post(
            "/api/channels", headers=headers or self.headers, json=body
        )

    def test_list_requires_auth(self):
        res = self.client.get("/api/channels")
        self.assertEqual(res.status_code, 401)

    def test_create_requires_auth(self):
        res = self.client.post(
            "/api/channels", json={"platform": "email", "config": {}}
        )
        self.assertEqual(res.status_code, 401)

    def test_create_email_generates_bindings_and_redacts_secrets(self):
        res = self._create_email()
        self.assertEqual(res.status_code, 201, res.text)
        data = res.json()
        self.assertEqual(data["platform"], "email")
        self.assertTrue(data["enabled"])
        addrs = {b["platform_user_id"] for b in data["bindings"]}
        self.assertEqual(addrs, {"a@example.com", "b@example.com"})
        raw = res.text
        self.assertNotIn("super-secret-auth", raw)
        self.assertNotIn("authCode", raw)
        self.assertEqual(data["config_meta"]["recipient_count"], 2)
        self.assertTrue(data["config_meta"]["has_auth_code"])
        self.assertEqual(data["config_meta"]["smtp_host"], "smtp.example.com")
        listed = self.client.get("/api/channels", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        self.assertNotIn("super-secret-auth", listed.text)
        self.assertNotIn("authCode", listed.text)
        self.assertEqual(len(listed.json()), 1)

    def test_create_duplicate_platform_409(self):
        first = self._create_email()
        self.assertEqual(first.status_code, 201, first.text)
        again = self._create_email()
        self.assertEqual(again.status_code, 409)

    def test_patch_enabled_and_owner_check(self):
        created = self._create_email().json()
        cid = created["id"]
        off = self.client.patch(
            f"/api/channels/{cid}",
            headers=self.headers,
            json={"enabled": False},
        )
        self.assertEqual(off.status_code, 200, off.text)
        self.assertFalse(off.json()["enabled"])
        self.assertEqual(len(off.json()["bindings"]), 2)
        stolen = self.client.patch(
            f"/api/channels/{cid}",
            headers=self.other,
            json={"enabled": True},
        )
        self.assertEqual(stolen.status_code, 404)
        other_get = self.client.get("/api/channels", headers=self.other)
        self.assertEqual(other_get.status_code, 200)
        self.assertEqual(other_get.json(), [])

    def test_patch_email_config_syncs_bindings(self):
        cid = self._create_email().json()["id"]
        nxt = dict(EMAIL_CONFIG)
        nxt["recipients"] = ["c@example.com"]
        nxt["authCode"] = "rotated-secret"
        res = self.client.patch(
            f"/api/channels/{cid}",
            headers=self.headers,
            json={"config": nxt},
        )
        self.assertEqual(res.status_code, 200, res.text)
        addrs = {b["platform_user_id"] for b in res.json()["bindings"]}
        self.assertEqual(addrs, {"c@example.com"})
        self.assertNotIn("rotated-secret", res.text)
        self.assertNotIn("authCode", res.text)

    def test_unbind_binding(self):
        created = self._create_email().json()
        bid = created["bindings"][0]["id"]
        res = self.client.post(
            f"/api/channels/{created['id']}/unbind",
            headers=self.headers,
            json={"binding_id": bid},
        )
        self.assertEqual(res.status_code, 200, res.text)
        listed = self.client.get("/api/channels", headers=self.headers).json()
        ids = {b["id"] for b in listed[0]["bindings"]}
        self.assertNotIn(bid, ids)
        missing = self.client.post(
            f"/api/channels/{created['id']}/unbind",
            headers=self.headers,
            json={"binding_id": bid},
        )
        self.assertEqual(missing.status_code, 404)

    def test_create_qq_empty_config_is_a_connect_placeholder(self):
        # 扫码连接先建渠道、扫完再回填凭据：空配置放行，且未处于连接中。
        res = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "qq", "config": {}},
        )
        self.assertEqual(res.status_code, 201, res.text)
        meta = res.json()["config_meta"]
        self.assertFalse(meta["has_client_secret"])
        self.assertFalse(meta["connect_pending"])
        self.assertEqual(meta["recipient_count"], 0)

    def test_create_qq_partial_credentials_rejected(self):
        # 一旦填了任一凭据就必须完整：缺 clientSecret / 缺接收目标各自 422。
        for cfg, hint in (
            ({"appId": "qq-app-id"}, "clientSecret"),
            ({"appId": "qq-app-id", "clientSecret": "s"}, "openid"),
            ({"clientSecret": "s"}, "appId"),
        ):
            with self.subTest(cfg=cfg):
                res = self.client.post(
                    "/api/channels",
                    headers=self.headers,
                    json={"platform": "qq", "config": cfg},
                )
                self.assertEqual(res.status_code, 422, res.text)
                self.assertIn(hint, res.text)

    def test_create_qq_redacts_secret_and_binds_group(self):
        res = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "qq", "config": QQ_CONFIG},
        )
        self.assertEqual(res.status_code, 201, res.text)
        self.assertNotIn("qq-client-secret", res.text)
        self.assertNotIn("clientSecret", res.text)
        data = res.json()
        self.assertEqual(data["platform"], "qq")
        self.assertEqual(data["bindings"][0]["platform_user_id"], "qq-group-openid")
        self.assertTrue(data["config_meta"]["has_client_secret"])
        self.assertEqual(data["config_meta"]["group_openid"], "qq-group-openid")
        self.assertEqual(data["config_meta"]["app_id"], "qq-app-id")

    def test_qq_test_success_and_failure(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "qq", "config": QQ_CONFIG},
        )
        self.assertEqual(created.status_code, 201, created.text)
        cid = created.json()["id"]
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=True)
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            ok = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue(ok.json()["ok"])
        self.assertEqual(len(ok.json()["sent"]), 1)
        mock.send.return_value = SendResult(ok=False, error="qq HTTP 401")
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            bad = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(bad.json()["ok"])
        self.assertEqual(bad.json()["sent"][0]["error"], "qq HTTP 401")

    def test_email_test_success_writes_outbox(self):
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=True, detail={"recipient": "x"})
        created = self._create_email().json()
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            res = self.client.post(
                f"/api/channels/{created['id']}/test", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["sent"]), 2)
        self.assertEqual(mock.send.call_count, 2)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT status, kind FROM notification_outbox ORDER BY id"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(
            all(r["status"] == "sent" and r["kind"] == "test" for r in rows)
        )

    def test_email_test_failure_marks_outbox(self):
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=False, error="smtp down")
        created = self._create_email().json()
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            res = self.client.post(
                f"/api/channels/{created['id']}/test", headers=self.headers
            )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["sent"][0]["error"], "smtp down")
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT status, last_error FROM notification_outbox"
            ).fetchall()
        self.assertTrue(all(r["status"] == "failed" for r in rows))
        self.assertEqual(rows[0]["last_error"], "smtp down")

    def test_feishu_test_success_and_failure(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "feishu", "config": FEISHU_CONFIG},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertNotIn("feishu-bot-secret", created.text)
        self.assertTrue(created.json()["config_meta"]["has_webhook"])
        self.assertTrue(created.json()["config_meta"]["has_secret"])
        cid = created.json()["id"]
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=True)
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            ok = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue(ok.json()["ok"])
        self.assertEqual(len(ok.json()["sent"]), 1)
        self.assertEqual(mock.send.call_count, 1)
        mock.send.return_value = SendResult(ok=False, error="webhook 403")
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            bad = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(bad.json()["ok"])
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT status FROM notification_outbox ORDER BY id"
            ).fetchall()
        self.assertEqual([r["status"] for r in rows], ["sent", "failed"])

    def test_send_notification_respects_cap_and_disabled(self):
        cfg = dict(EMAIL_CONFIG)
        cfg["recipients"] = [f"u{i}@example.com" for i in range(25)]
        created = self._create_email(config=cfg).json()
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=True)
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            result = send_notification(
                self.client.get("/api/user/me", headers=self.headers).json()["id"],
                "alert",
                {"title": "T", "body": "B", "link": "https://x"},
            )
        self.assertEqual(len(result["sent"]), 20)
        self.assertEqual(mock.send.call_count, 20)
        self.client.patch(
            f"/api/channels/{created['id']}",
            headers=self.headers,
            json={"enabled": False},
        )
        mock.reset_mock()
        uid = self.client.get("/api/user/me", headers=self.headers).json()["id"]
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            skipped = send_notification(uid, "alert", {"title": "T"})
        self.assertEqual(skipped["sent"], [])
        self.assertEqual(mock.send.call_count, 0)

    def test_email_adapter_uses_smtplib(self):
        smtp = MagicMock()
        channel = type("C", (), {})()
        channel.config = EMAIL_CONFIG
        channel.platform = "email"
        binding = type("B", (), {})()
        binding.platform_user_id = "a@example.com"
        from app.notify import Message

        with patch("app.notify.smtplib.SMTP_SSL", return_value=smtp) as ctor:
            result = EmailAdapter().send(
                channel, binding, Message("Hi", "body", "https://l")
            )
        self.assertTrue(result.ok)
        ctor.assert_called_once()
        smtp.login.assert_called_once_with("noreply@example.com", "super-secret-auth")
        smtp.sendmail.assert_called_once()
        args = smtp.sendmail.call_args[0]
        self.assertEqual(args[1], ["a@example.com"])
        parsed = email_lib.message_from_string(args[2])
        self.assertEqual(parsed["Subject"], "Hi")
        body = parsed.get_payload(decode=True).decode()
        self.assertIn("https://l", body)
        self.assertIn("body", body)

    def test_email_adapter_maps_smtp_auth_error(self):
        import smtplib

        smtp = MagicMock()
        smtp.login.side_effect = smtplib.SMTPAuthenticationError(
            535, b"5.7.8 Username and Password not accepted"
        )
        channel = type("C", (), {})()
        channel.config = EMAIL_CONFIG
        channel.platform = "email"
        binding = type("B", (), {})()
        binding.platform_user_id = "a@example.com"
        from app.notify import Message

        with patch("app.notify.smtplib.SMTP_SSL", return_value=smtp):
            result = EmailAdapter().send(
                channel, binding, Message("Hi", "body", "")
            )
        self.assertFalse(result.ok)
        err = result.error or ""
        self.assertTrue(
            ("授权码" in err) or ("认证" in err),
            f"expected auth wording, got {err!r}",
        )

    def test_feishu_adapter_posts_text(self):
        channel = type("C", (), {})()
        channel.config = {"mode": "webhook", "webhook": "https://example.com/hook"}
        channel.platform = "feishu"
        from app.notify import Message

        class _Resp:
            status_code = 200
            text = '{"code":0}'

            def json(self):
                return {"code": 0, "msg": "ok"}

        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.return_value = _Resp()
        with patch("app.notify.httpx.Client", return_value=fake):
            result = FeishuWebhookAdapter().send(
                channel, None, Message("T", "hello", "")
            )
        self.assertTrue(result.ok)
        kwargs = fake.post.call_args
        self.assertEqual(kwargs[0][0], "https://example.com/hook")
        self.assertEqual(kwargs[1]["json"]["msg_type"], "text")
        self.assertEqual(kwargs[1]["json"]["content"]["text"], "hello")

    def test_dingtalk_adapter_posts_text_and_signs(self):
        channel = type("C", (), {})()
        channel.config = {
            "webhook": "https://oapi.dingtalk.com/robot/send?access_token=x",
            "secret": "test-secret",
        }
        channel.platform = "dingtalk"
        from app.notify import Message

        class _Resp:
            status_code = 200

            def json(self):
                return {"errcode": 0, "errmsg": "ok"}

        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.return_value = _Resp()
        with (
            patch("app.notify.time.time", return_value=1710000000.0),
            patch("app.notify.httpx.Client", return_value=fake),
        ):
            result = DingtalkWebhookAdapter().send(
                channel, None, Message("T", "hello", "")
            )
        self.assertTrue(result.ok)
        url = fake.post.call_args[0][0]
        self.assertIn("timestamp=1710000000000", url)
        self.assertIn("sign=PY5YVxh7%2FTc90sLFVHz7Sf6nZfG%2F2yrxrPOpBFro05Q%3D", url)
        self.assertEqual(fake.post.call_args[1]["json"]["msgtype"], "text")
        self.assertEqual(fake.post.call_args[1]["json"]["text"]["content"], "hello")

    def test_dingtalk_test_success_and_failure(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "dingtalk", "config": DINGTALK_CONFIG},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertNotIn("dingtalk-bot-secret", created.text)
        self.assertTrue(created.json()["config_meta"]["has_webhook"])
        self.assertTrue(created.json()["config_meta"]["has_secret"])
        cid = created.json()["id"]
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=True)
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            ok = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertTrue(ok.json()["ok"])
        self.assertEqual(len(ok.json()["sent"]), 1)
        mock.send.return_value = SendResult(ok=False, error="webhook 403")
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            bad = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(bad.json()["ok"])

    def test_wechat_test_without_context_returns_expired(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "wechat", "config": {}},
        )
        self.assertEqual(created.status_code, 201, created.text)
        cid = created.json()["id"]
        unbound = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(unbound.status_code, 200, unbound.text)
        self.assertEqual(unbound.json()["sent"][0]["status"], "expired")
        self.assertIn("绑定", unbound.json()["sent"][0]["error"])

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO notification_binding "
                "(channel_id, platform, platform_user_id, display_name) "
                "VALUES (?, 'wechat', 'user@im.wechat', '张三')",
                (cid,),
            )
        adapter = ADAPTER_REGISTRY.get("wechat")
        adapter.clear_context()
        bound = self.client.post(f"/api/channels/{cid}/test", headers=self.headers)
        self.assertEqual(bound.status_code, 200, bound.text)
        self.assertFalse(bound.json()["ok"])
        self.assertEqual(bound.json()["sent"][0]["status"], "expired")
        self.assertEqual(bound.json()["sent"][0]["error"], WECHAT_EXPIRED_HINT)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT status FROM notification_outbox ORDER BY id"
            ).fetchall()
        self.assertTrue(all(r["status"] == "expired" for r in rows))

    def test_bind_start_requires_bot_token(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "wechat", "config": {}},
        )
        cid = created.json()["id"]
        with patch("app.notify.resolve_wechat_bot_token", return_value=None):
            res = self.client.post(
                f"/api/channels/{cid}/bind-start", headers=self.headers
            )
        self.assertEqual(res.status_code, 409)
        ding = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "dingtalk", "config": DINGTALK_CONFIG},
        )
        skip = self.client.post(
            f"/api/channels/{ding.json()['id']}/bind-start", headers=self.headers
        )
        self.assertEqual(skip.status_code, 400)

    def test_bind_start_and_status_flow(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "wechat", "config": {}},
        )
        cid = created.json()["id"]
        adapter = ADAPTER_REGISTRY.get("wechat")
        self.assertIsInstance(adapter, WechatIlinkAdapter)
        with (
            patch("app.notify.resolve_wechat_bot_token", return_value="bot-token"),
            patch.object(
                adapter,
                "start_bind",
                return_value={"qr_url": "weixin://bind/demo", "session": "qr-sess-1"},
            ),
            patch(
                "app.notify.render_qr_data_url",
                return_value="data:image/png;base64,AAA",
            ),
        ):
            start = self.client.post(
                f"/api/channels/{cid}/bind-start", headers=self.headers
            )
        self.assertEqual(start.status_code, 200, start.text)
        self.assertEqual(start.json()["qr_url"], "weixin://bind/demo")
        self.assertEqual(start.json()["session"], "qr-sess-1")
        self.assertEqual(start.json()["qr_data_url"], "data:image/png;base64,AAA")

        with (
            patch.object(adapter, "poll_bind", return_value={"status": "wait"}),
            patch(
                "app.notify.render_qr_data_url",
                return_value="data:image/png;base64,AAA",
            ),
        ):
            wait = self.client.get(
                f"/api/channels/{cid}/bind-status", headers=self.headers
            )
        self.assertEqual(wait.status_code, 200)
        self.assertEqual(wait.json()["status"], "wait")
        self.assertEqual(wait.json()["qr_url"], "weixin://bind/demo")
        self.assertEqual(wait.json()["qr_data_url"], "data:image/png;base64,AAA")

        with patch.object(adapter, "poll_bind", return_value={"status": "scaned"}):
            scaned = self.client.get(
                f"/api/channels/{cid}/bind-status", headers=self.headers
            )
        self.assertEqual(scaned.json()["status"], "scaned")

        with patch.object(
            adapter,
            "poll_bind",
            return_value={
                "status": "confirmed",
                "ilink_user_id": "wx-user-1",
                "display_name": "张三",
            },
        ):
            done = self.client.get(
                f"/api/channels/{cid}/bind-status", headers=self.headers
            )
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(done.json()["status"], "confirmed")
        self.assertEqual(done.json()["display_name"], "张三")
        listed = self.client.get("/api/channels", headers=self.headers).json()
        wechat = next(x for x in listed if x["platform"] == "wechat")
        self.assertEqual(wechat["bindings"][0]["platform_user_id"], "wx-user-1")
        self.assertEqual(wechat["bindings"][0]["display_name"], "张三")
        self.assertTrue(wechat["config_meta"]["bound"])
        self.assertFalse(wechat["config_meta"]["has_qr_session"])
        self.assertNotIn("bot_token", listed[0] and str(listed))

    def test_feishu_bind_start_oauth_and_webhook_400(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "feishu", "config": FEISHU_OAUTH_CONFIG},
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertNotIn("feishu-app-secret", created.text)
        self.assertNotIn("appSecret", created.text)
        self.assertEqual(created.json()["config_meta"]["mode"], "app_oauth")
        self.assertTrue(created.json()["config_meta"]["has_app_id"])
        cid = created.json()["id"]
        with patch(
            "app.notify.render_qr_data_url",
            return_value="data:image/png;base64,FS",
        ):
            start = self.client.post(
                f"/api/channels/{cid}/bind-start", headers=self.headers
            )
        self.assertEqual(start.status_code, 200, start.text)
        body = start.json()
        self.assertIn("authorize_url", body)
        self.assertEqual(body["qr_data_url"], "data:image/png;base64,FS")
        parsed = urllib.parse.urlparse(body["authorize_url"])
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["scope"][0], FEISHU_OAUTH_SCOPE)
        self.assertEqual(parse_feishu_oauth_state(qs["state"][0]), cid)
        ready = self.client.get(
            f"/api/channels/{cid}/bind-status", headers=self.headers
        )
        self.assertEqual(ready.status_code, 200, ready.text)
        self.assertEqual(ready.json()["status"], "ready")

        hook = self.client.post(
            "/api/channels",
            headers=self.other,
            json={"platform": "feishu", "config": FEISHU_CONFIG},
        )
        self.assertEqual(hook.status_code, 201, hook.text)
        skip = self.client.post(
            f"/api/channels/{hook.json()['id']}/bind-start", headers=self.other
        )
        self.assertEqual(skip.status_code, 400)
        self.assertIn(FEISHU_WEBHOOK_NO_BIND, skip.text)

        with get_conn() as conn:
            conn.execute(
                "UPDATE notification_channel SET config = ? WHERE id = ?",
                (json.dumps({"mode": "app_oauth"}), cid),
            )
        missing = self.client.post(
            f"/api/channels/{cid}/bind-start", headers=self.headers
        )
        self.assertEqual(missing.status_code, 409)
        self.assertIn(FEISHU_OAUTH_NEED_APP, missing.text)

    def test_feishu_oauth_callback_binding_and_errors(self):
        created = self.client.post(
            "/api/channels",
            headers=self.headers,
            json={"platform": "feishu", "config": FEISHU_OAUTH_CONFIG},
        )
        cid = created.json()["id"]
        state = feishu_oauth_state(cid)

        class _Ok:
            status_code = 200

            def json(self):
                return {
                    "user_access_token": "uat",
                    "open_id": "ou_user_1",
                    "union_id": "on_x",
                    "name": "李四",
                }

        fake = MagicMock()
        fake.__enter__.return_value = fake
        fake.post.return_value = _Ok()
        with patch("app.notify.httpx.Client", return_value=fake):
            res = self.client.get(
                f"/api/channels/feishu/callback?code=auth-code&state={state}",
                follow_redirects=False,
            )
        self.assertEqual(res.status_code, 302, res.text)
        loc = res.headers.get("location") or ""
        self.assertIn("feishu=bound", loc)
        self.assertIn("/settings/notifications", loc)
        listed = self.client.get("/api/channels", headers=self.headers).json()
        feishu = next(x for x in listed if x["platform"] == "feishu")
        self.assertEqual(feishu["bindings"][0]["platform_user_id"], "ou_user_1")
        self.assertEqual(feishu["bindings"][0]["display_name"], "李四")
        status = self.client.get(
            f"/api/channels/{cid}/bind-status", headers=self.headers
        )
        self.assertEqual(status.json()["status"], "bound")
        self.assertEqual(status.json()["platform_user_id"], "ou_user_1")

        bad = self.client.get(
            f"/api/channels/feishu/callback?code=x&state={cid}.deadbeefdeadbeef",
            follow_redirects=False,
        )
        self.assertEqual(bad.status_code, 403)

        class _Fail:
            status_code = 400
            text = "bad"

            def json(self):
                return {"code": 999, "msg": "invalid code"}

        fake2 = MagicMock()
        fake2.__enter__.return_value = fake2
        fake2.post.return_value = _Fail()
        with patch("app.notify.httpx.Client", return_value=fake2):
            fail = self.client.get(
                f"/api/channels/feishu/callback?code=bad&state={state}",
                follow_redirects=False,
            )
        self.assertEqual(fail.status_code, 302)
        self.assertIn("feishu=failed", fail.headers.get("location") or "")
        self.assertIn("err=token", fail.headers.get("location") or "")


class NotifyDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        NotifyApiTests.setUpClass()
        cls.client = NotifyApiTests.client
        cls.headers = NotifyApiTests.headers
        cls.other = NotifyApiTests.other

    def setUp(self):
        NotifyApiTests.setUp(self)

    def _create_email(self, headers=None, config=None, **extra):
        return NotifyApiTests._create_email(
            self, headers=headers, config=config, **extra
        )

    def _uid(self):
        return self.client.get("/api/user/me", headers=self.headers).json()["id"]

    def _add(self, platform, config=None, **extra):
        body = {"platform": platform, "config": config or {}}
        body.update(extra)
        res = self.client.post("/api/channels", headers=self.headers, json=body)
        self.assertEqual(res.status_code, 201, res.text)
        return res.json()

    def test_resolve_task_specified(self):
        email = self._create_email().json()
        self._add("wechat")
        uid = self._uid()
        cid, reason = resolve_channel(uid, "email")
        self.assertEqual(cid, email["id"])
        self.assertEqual(reason, "task")

    def test_resolve_default(self):
        email = self._create_email().json()
        self._add("wechat")
        patched = self.client.patch(
            f"/api/channels/{email['id']}",
            headers=self.headers,
            json={"is_default": True},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertTrue(patched.json()["is_default"])
        listed = self.client.get("/api/channels", headers=self.headers).json()
        self.assertTrue(any(c["is_default"] for c in listed))
        cid, reason = resolve_channel(self._uid())
        self.assertEqual(cid, email["id"])
        self.assertEqual(reason, "default")

    def test_resolve_priority_order(self):
        self._create_email()
        self._add("feishu", FEISHU_CONFIG)
        self._add("qq", QQ_CONFIG)
        cid, reason = resolve_channel(self._uid())
        self.assertEqual(reason, "priority")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT platform FROM notification_channel WHERE id = ?", (cid,)
            ).fetchone()
        self.assertEqual(row["platform"], "feishu")

    def test_resolve_task_channel_missing(self):
        self._create_email()
        cid, reason = resolve_channel(self._uid(), "wechat")
        self.assertIsNone(cid)
        self.assertEqual(reason, "task_channel_missing")

    def test_resolve_no_channel(self):
        cid, reason = resolve_channel(self._uid())
        self.assertIsNone(cid)
        self.assertEqual(reason, "no_channel")
        result = send_notification(self._uid(), "alert", {"title": "T"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "no_channel")
        self.assertEqual(result["sent"], [])

    def test_unique_default_switches(self):
        a = self._create_email().json()
        b = self._add("feishu", FEISHU_CONFIG)
        self.client.patch(
            f"/api/channels/{a['id']}",
            headers=self.headers,
            json={"is_default": True},
        )
        self.client.patch(
            f"/api/channels/{b['id']}",
            headers=self.headers,
            json={"is_default": True},
        )
        listed = {
            c["id"]: c
            for c in self.client.get("/api/channels", headers=self.headers).json()
        }
        self.assertFalse(listed[a["id"]]["is_default"])
        self.assertTrue(listed[b["id"]]["is_default"])
        off = self.client.patch(
            f"/api/channels/{b['id']}",
            headers=self.headers,
            json={"is_default": False},
        )
        self.assertEqual(off.status_code, 200)
        self.assertFalse(off.json()["is_default"])

    def test_specified_fail_degrades_default_then_priority(self):
        ding = self._add("dingtalk", DINGTALK_CONFIG)
        email = self._create_email().json()
        feishu = self._add("feishu", FEISHU_CONFIG)
        self.client.patch(
            f"/api/channels/{email['id']}",
            headers=self.headers,
            json={"is_default": True},
        )
        order = []

        def _adapter_for(platform):
            mock = MagicMock()

            def _send(channel, binding, message):
                order.append(channel.platform)
                if channel.platform in ("dingtalk", "email"):
                    return SendResult(ok=False, error=f"{channel.platform} down")
                return SendResult(ok=True)

            mock.send.side_effect = _send
            return mock

        def _get(platform):
            return _adapter_for(platform)

        with patch.object(ADAPTER_REGISTRY, "get", side_effect=_get):
            result = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                task_notify_channel="dingtalk",
                allow_cross_channel_fallback=True,
            )
        self.assertTrue(result["ok"])
        first_seen = [p for i, p in enumerate(order) if p not in order[:i]]
        self.assertEqual(first_seen, ["dingtalk", "email", "feishu"])
        self.assertGreaterEqual(order.count("email"), 1)
        platforms = [x["platform"] for x in result["sent"]]
        self.assertEqual(platforms[0], "dingtalk")
        self.assertIn("email", platforms)
        self.assertEqual(platforms[-1], "feishu")
        self.assertTrue(result["sent"][-1]["ok"])
        self.assertEqual(ding["platform"], "dingtalk")
        self.assertEqual(feishu["platform"], "feishu")

    def test_wechat_expired_skips_to_email(self):
        self._add("wechat")
        self._create_email()
        calls = []

        def _get(platform):
            mock = MagicMock()

            def _send(channel, binding, message):
                calls.append(channel.platform)
                if channel.platform == "wechat":
                    return SendResult(
                        ok=False,
                        error=WECHAT_EXPIRED_HINT,
                        detail={"status": "expired"},
                    )
                return SendResult(ok=True)

            mock.send.side_effect = _send
            return mock

        with patch.object(ADAPTER_REGISTRY, "get", side_effect=_get):
            result = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                task_notify_channel="wechat",
                allow_cross_channel_fallback=True,
            )
        self.assertTrue(result["ok"])
        self.assertEqual(calls.count("wechat"), 1)
        self.assertIn("email", calls)
        self.assertEqual(result["sent"][0]["status"], "expired")
        mailed = [x for x in result["sent"] if x["ok"] and x["platform"] == "email"]
        self.assertTrue(mailed)

    def test_all_fail_marks_failed(self):
        self._add("feishu", FEISHU_CONFIG)
        self._create_email()
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=False, error="down")
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            result = send_notification(
                self._uid(), "alert", {"title": "T"}, max_attempts=1
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("reason"), "all_failed")
        self.assertTrue(result["sent"])
        self.assertTrue(all(not x["ok"] for x in result["sent"]))
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT status, last_error FROM notification_outbox ORDER BY id"
            ).fetchall()
        self.assertTrue(rows)
        self.assertTrue(all(r["status"] == "failed" for r in rows))
        self.assertIn("down", rows[-1]["last_error"] or "")

    def test_primary_failure_does_not_cross_channel_without_opt_in(self):
        self._add("dingtalk", DINGTALK_CONFIG)
        self._create_email()
        calls = []
        mock = MagicMock()

        def _send(channel, _binding, _message):
            calls.append(channel.platform)
            return SendResult(ok=False, error="down")

        mock.send.side_effect = _send
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            result = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                task_notify_channel="dingtalk",
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "retry_scheduled")
        self.assertEqual(calls, ["dingtalk"])
        self.assertEqual([item["platform"] for item in result["sent"]], ["dingtalk"])

    def test_delivery_uses_automation_notification_snapshot(self):
        from types import SimpleNamespace

        self._add("dingtalk", DINGTALK_CONFIG)
        self._create_email(
            config={**EMAIL_CONFIG, "recipients": ["a@example.com"]}
        )
        calls = []
        mock = MagicMock()

        def _send(channel, _binding, _message):
            calls.append(channel.platform)
            return SendResult(ok=channel.platform == "email", error="down")

        mock.send.side_effect = _send
        runtime_config = SimpleNamespace(
            notify={
                "max_attempts": 6,
                "backoff_seconds": 45,
                "cross_channel_fallback": True,
                "retry_poll_interval_sec": 27,
            }
        )
        with (
            patch("app.automation_config.get_automation_config", return_value=runtime_config),
            patch.object(ADAPTER_REGISTRY, "get", return_value=mock),
        ):
            result = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                task_notify_channel="dingtalk",
            )

        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["dingtalk", "email"])
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT max_attempts, backoff_seconds FROM notification_outbox "
                "ORDER BY id"
            ).fetchall()
        self.assertEqual([row["max_attempts"] for row in rows], [6, 6])
        self.assertEqual([row["backoff_seconds"] for row in rows], [45, 45])

    def test_retry_worker_uses_configured_poll_interval(self):
        async def run_once():
            with (
                patch("app.notify.process_notification_outbox", return_value={}),
                patch(
                    "app.notify._notification_delivery_policy",
                    return_value={"retry_poll_interval_sec": 27},
                ),
                patch(
                    "app.notify.asyncio.sleep",
                    new=AsyncMock(side_effect=asyncio.CancelledError),
                ) as sleep,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await notification_retry_loop()
                sleep.assert_awaited_once_with(27.0)

        asyncio.run(run_once())

    def test_outbox_retries_same_delivery_and_honors_idempotency(self):
        self._create_email(config={**EMAIL_CONFIG, "recipients": ["a@example.com"]})
        mock = MagicMock()
        mock.send.side_effect = [
            SendResult(ok=False, error="temporary"),
            SendResult(ok=True),
        ]
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            first = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                max_attempts=2,
                backoff_seconds=1,
                idempotency_key="run-42",
            )
            duplicate = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                max_attempts=2,
                backoff_seconds=1,
                idempotency_key="run-42",
            )
            retried = process_notification_outbox(
                now=datetime.now(timezone.utc) + timedelta(seconds=2)
            )
        self.assertEqual(first["reason"], "retry_scheduled")
        self.assertTrue(duplicate["sent"][0]["idempotent"])
        self.assertEqual(mock.send.call_count, 2)
        self.assertEqual(retried["sent"], 1)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, attempt_count, next_attempt_at, max_attempts, "
                "backoff_seconds, idempotency_key FROM notification_outbox"
            ).fetchone()
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["attempt_count"], 2)
        self.assertIsNone(row["next_attempt_at"])
        self.assertEqual(row["max_attempts"], 2)
        self.assertEqual(row["backoff_seconds"], 1)
        self.assertTrue(row["idempotency_key"])

    def test_send_marks_delivering_before_adapter_and_does_not_resend(self):
        from app.db import get_conn

        self._create_email(config={**EMAIL_CONFIG, "recipients": ["a@example.com"]})
        seen = {}

        def _send(_channel, _binding, _message):
            with get_conn() as conn:
                seen["status"] = conn.execute(
                    "SELECT status FROM notification_outbox ORDER BY id DESC LIMIT 1"
                ).fetchone()["status"]
            return SendResult(ok=True)

        mock = MagicMock()
        mock.send.side_effect = _send
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                idempotency_key="delivering-once",
                automation_run_id=42,
            )
            again = send_notification(
                self._uid(),
                "alert",
                {"title": "T"},
                idempotency_key="delivering-once",
                automation_run_id=42,
            )
        self.assertEqual(seen["status"], "delivering")
        self.assertEqual(mock.send.call_count, 1)
        self.assertTrue(again["sent"][0]["idempotent"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, automation_run_id FROM notification_outbox "
                "WHERE automation_run_id = 42"
            ).fetchone()
        self.assertEqual(row["status"], "sent")
        self.assertEqual(int(row["automation_run_id"]), 42)

    def test_interrupted_delivery_becomes_outcome_unknown_and_is_not_retried(self):
        from app.db import get_conn
        from app.notify import settle_interrupted_deliveries

        self._create_email(config={**EMAIL_CONFIG, "recipients": ["a@example.com"]})
        with get_conn() as conn:
            channel = conn.execute(
                "SELECT id FROM notification_channel WHERE user_id = ? ORDER BY id DESC LIMIT 1",
                (self._uid(),),
            ).fetchone()
            conn.execute(
                "INSERT INTO notification_outbox "
                "(user_id, channel_id, kind, payload, status, attempt_count, "
                "max_attempts, backoff_seconds, idempotency_key, automation_run_id) "
                "VALUES (?, ?, 'alert', '{}', 'delivering', 0, 3, 1, ?, 7)",
                (self._uid(), channel["id"], "inflight-delivery-key"),
            )
        settled = settle_interrupted_deliveries()
        self.assertGreaterEqual(settled, 1)
        mock = MagicMock()
        mock.send.return_value = SendResult(ok=True)
        with patch.object(ADAPTER_REGISTRY, "get", return_value=mock):
            process_notification_outbox()
        mock.send.assert_not_called()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM notification_outbox WHERE idempotency_key = ?",
                ("inflight-delivery-key",),
            ).fetchone()
        self.assertEqual(row["status"], "outcome_unknown")

    def test_extract_notify_channel_aliases_and_invalid(self):
        self.assertEqual(extract_notify_channel("请推送到微信"), "wechat")
        self.assertEqual(extract_notify_channel("通知渠道：iLink"), "wechat")
        self.assertEqual(extract_notify_channel("推送渠道 feishu"), "feishu")
        self.assertEqual(extract_notify_channel("推送到丁丁"), "dingtalk")
        self.assertEqual(extract_notify_channel("通知渠道邮箱"), "email")
        self.assertEqual(extract_notify_channel("推送到QQ"), "qq")
        self.assertEqual(extract_notify_channel("推送到电报"), "telegram")
        self.assertEqual(extract_notify_channel("通知渠道 Telegram"), "telegram")
        self.assertIsNone(extract_notify_channel("用微信提醒我"))
        self.assertIsNone(extract_notify_channel("推送到短信"))
        self.assertIsNone(extract_notify_channel(""))
        self.assertEqual(
            pick_notify_channel("email", "正文里写了推送到微信"),
            "email",
        )
        self.assertEqual(
            pick_notify_channel(None, "正文里写了推送到微信"),
            "wechat",
        )
        self.assertEqual(
            pick_notify_channel("", "通知渠道钉钉"),
            "dingtalk",
        )

    def test_task_crud_notify_channel_and_invalid_400(self):
        prompt = (
            "## 目标\n测\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz\n"
            "推送到微信"
        )
        created = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": "渠道任务",
                "description": "测",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "prompt": prompt,
                "notify_channel": "email",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["notify_channel"], "email")
        self.assertTrue(created.json()["notify_configured"])
        tid = activate_created(created.json())["id"]
        got = self.client.get(f"/api/automations/{tid}", headers=self.headers)
        self.assertEqual(got.json()["notify_channel"], "email")

        parsed = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": "解析渠道",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "prompt": prompt,
            },
        )
        self.assertEqual(parsed.status_code, 201, parsed.text)
        self.assertEqual(parsed.json()["notify_channel"], "wechat")
        activate_created(parsed.json())

        legal_unbound = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": "未配置平台",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "prompt": "## 目标\n\n## 任务内容\n\n## 自检方式\n\n## 输出约束\n",
                "notify_channel": "qq",
            },
        )
        self.assertEqual(legal_unbound.status_code, 201, legal_unbound.text)
        self.assertEqual(legal_unbound.json()["notify_channel"], "qq")
        activate_created(legal_unbound.json())

        missing = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": "未配置通知",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "prompt": "## 目标\n测\n## 任务内容\nx\n## 自检方式\ny\n## 输出约束\nz",
            },
        )
        self.assertEqual(missing.status_code, 201, missing.text)
        missing_body = missing.json()
        self.assertFalse(missing_body["notify_configured"])
        self.assertIn(
            "parameters.通知渠道",
            {item["field"] for item in missing_body["creator_unresolved"]},
        )
        missing_id = activate_created(missing_body)["id"]
        configured = self.client.patch(
            f"/api/automations/{missing_id}",
            headers=self.headers,
            json={"notify_channel": "email"},
        )
        self.assertEqual(configured.status_code, 200, configured.text)
        self.assertTrue(configured.json()["notify_configured"])
        self.assertNotIn(
            "parameters.通知渠道",
            {item["field"] for item in configured.json()["creator_unresolved"]},
        )
        self.assertEqual(
            configured.json()["definition"]["notification_config"]["status"],
            "configured",
        )

        cleared = self.client.patch(
            f"/api/automations/{missing_id}",
            headers=self.headers,
            json={"notify_channel": None},
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertFalse(cleared.json()["notify_configured"])
        self.assertIn(
            "parameters.通知渠道",
            {item["field"] for item in cleared.json()["creator_unresolved"]},
        )

        bad = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": "非法渠道",
                "task_type": "W6_SCHEDULED_REPORT",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "prompt": "## 目标\n\n## 任务内容\n\n## 自检方式\n\n## 输出约束\n",
                "notify_channel": "sms",
            },
        )
        self.assertEqual(bad.status_code, 400, bad.text)
        self.assertIn("非法通知渠道", bad.text)
        self.assertIn("telegram", bad.text)

        patched = self.client.patch(
            f"/api/automations/{tid}",
            headers=self.headers,
            json={"notify_channel": "feishu"},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["notify_channel"], "feishu")

        bad_patch = self.client.patch(
            f"/api/automations/{tid}",
            headers=self.headers,
            json={"notify_channel": "sms"},
        )
        self.assertEqual(bad_patch.status_code, 400, bad_patch.text)

    @patch("app.notify.send_notification")
    @patch("app.automation_runner.invoke_agent")
    @patch("app.automation_runner.write_artifact")
    @patch("app.automation_runner._read_output_content")
    def test_runner_triggers_send_notification(
        self, mock_read, mock_art, mock_ask, mock_send
    ):
        from app.automation_runner import run_automation_task

        mock_ask.return_value = {"ok": True, "answer": "报告正文", "error": ""}
        mock_art.return_value = {"name": "demo.md", "path": "demo.md"}
        mock_read.return_value = (
            "现价 40.69 元（2026-08-27 收盘 +1.40%），未达任何买点档位，建议等回踩；"
            "理想买点 38.0-38.6 元（缩量企稳），可接受买点 34.5-35.5 元；放量站稳 43 元上方为突破买点。"
            "统一止损：收盘跌破 31.6 元全仓离场。基本面 H1 预增 169%-198%，动态 PE 约 19 倍，"
            "银锡涨价加并购催化，但上方 42-43 元有套牢盘。\n" * 3
        )
        mock_send.return_value = {"ok": True, "sent": []}
        created = post_automation_ready(
            self.client,
            self.headers,
            {
                "name": "runner通知",
                "task_type": "W2_WATCH_REASON",
                "schedule_type": "daily",
                "schedule_value": "08:30",
                "prompt": "## 目标\n\n## 任务内容\n\n## 自检方式\n\n## 输出约束\n",
                "notify_channel": "email",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        with tempfile.TemporaryDirectory(prefix="notify-artifacts-") as artifacts, patch(
            "app.config.ARTIFACTS_ROOT", artifacts
        ):
            out = run_automation_task(activate_created(created.json())["id"], "manual")
        self.assertEqual(out["status"], "partial", out)
        self.assertEqual(mock_send.call_count, 1)
        args, kwargs = mock_send.call_args
        self.assertEqual(kwargs.get("task_notify_channel"), "email")
        self.assertEqual(args[1], "run_partial")
        payload = args[2]
        self.assertEqual(payload["task_name"], "runner通知")
        self.assertEqual(payload["link"], "")


if __name__ == "__main__":
    unittest.main()


class HumanizedNotificationTests(unittest.TestCase):
    """推送内容人话化：结论段提取 / 提案一句话 / 标题带状态。"""

    SAMPLE_MD = (
        "# 兴业银锡（000426.SZ）买点监控方案\n\n"
        "## 结论\n\n现价 40.69 元（2026-08-27 收盘 +1.40%），"
        "趋势转多但短线位置不低。不建议现价追入，建议回踩 36.5-37.7 元分档介入。\n\n"
        "## 分项分析\n\n### 技术面\n\n...\n\n"
        '{"ask_user": {"question": "是否继续?", "choices": ["是","否"]}}'
    )
    SAMPLE_PROPOSAL = (
        '{"name": "盯到兴业银锡买点", "task_type": "W1_WATCH_TIME", '
        '"schedule_type": "interval", "schedule_value": "30m", '
        '"description": "监控买点：盘中每30分钟检查一次，触发立即提醒。"}'
    )

    def test_extract_human_summary_prefers_conclusion(self):
        from app.automation_runner import _extract_human_summary

        out = _extract_human_summary(self.SAMPLE_MD)
        self.assertIn("不建议现价追入", out)
        self.assertIn("36.5-37.7", out)
        self.assertNotIn('{"ask_user"', out)
        self.assertNotIn("技术面", out)

    def test_extract_human_summary_fallback_first_paragraph(self):
        from app.automation_runner import _extract_human_summary

        out = _extract_human_summary("## 其他\n\n这是一段足够长的自然语言内容，用于验证回退逻辑。")
        self.assertIn("自然语言内容", out)

    def test_extract_human_summary_empty_and_json_only(self):
        from app.automation_runner import _extract_human_summary

        self.assertEqual(_extract_human_summary(""), "")
        self.assertEqual(_extract_human_summary(None), "")
        self.assertEqual(_extract_human_summary('{"name": "x"}'), "")

    def test_is_valid_output_marks_half_results_invalid(self):
        from app.automation_runner import _is_valid_output

        self.assertFalse(_is_valid_output(""))
        self.assertFalse(_is_valid_output("🛑 本轮已被取消（未完成）。可回「重试」重新发起。"))
        self.assertFalse(
            _is_valid_output("数据已确认：现价 40.69 元。先读技能正文拿准确路径。\n技能已读。现在批量拉取技术因子。")
        )
        self.assertTrue(_is_valid_output("# 结论\n现价 40.69 元。"))  # 短结论也是有效交付（不再按长度拒绝）
        self.assertTrue(
            _is_valid_output(
                "# 结论\n现价 40.69 元（2026-08-27 收盘 +1.40%），未达任何买点档位，建议等回踩。\n"
                + "理想买点 38.0-38.6 元，可接受买点 34.5-35.5 元；放量站稳 43 元上方为突破买点。\n" * 10
            )
        )

    @patch("app.notify.send_notification")
    def test_humanize_waiting_proposal_not_sent(self, mock_send):
        from app.automation_runner import _notify_run_result

        task = {"id": 19, "user_id": 15, "name": "盯到兴业银锡买点", "notify_channel": "dingtalk"}
        _notify_run_result(
            task, "waiting_proposal", 40, "艺术.md", "艺术.md",
            None, pending_proposal=self.SAMPLE_PROPOSAL,
        )
        mock_send.assert_not_called()

    @patch("app.automation_runner._read_output_content", return_value=SAMPLE_MD)
    @patch("app.automation_runner.invoke_agent", return_value={"ok": False, "answer": "", "error": "x"})
    @patch("app.notify.send_notification")
    def test_notify_run_result_success_uses_conclusion(self, mock_send, _mock_invoke, _mock_read):
        from app.automation_runner import _notify_run_result

        task = {"id": 19, "user_id": 15, "name": "兴业银锡买点监控", "notify_channel": None}
        _notify_run_result(task, "success", 41, "x.md", "x.md", None)
        payload = mock_send.call_args[0][2]
        self.assertEqual(payload["title"], "【完成】兴业银锡买点监控")
        self.assertIn("不建议现价追入", payload["body"])
        self.assertIn("不构成投资建议", payload["body"])
        self.assertNotIn('{"ask_user"', payload["body"])

    @patch("app.automation_runner._read_output_content", return_value=SAMPLE_MD)
    @patch("app.automation_runner.invoke_agent", return_value={"ok": False, "answer": "", "error": "x"})
    @patch("app.notify.send_notification")
    def test_notify_run_result_warning_title_body(self, mock_send, _mock_invoke, _mock_read):
        from app.automation_runner import _notify_run_result

        task = {"id": 19, "user_id": 15, "name": "兴业银锡买点监控", "notify_channel": None}
        _notify_run_result(
            task, "success", 41, "x.md", "x.md", None, warning="脚本超时：行情接口",
        )
        payload = mock_send.call_args[0][2]
        self.assertEqual(payload["title"], "【预警】兴业银锡买点监控")
        self.assertIn("不建议现价追入", payload["body"])
        self.assertNotIn("脚本超时", payload["body"])
        self.assertIn("部分数据当日未能取得", payload["body"])
        self.assertIn("预警：", payload["body"])

    @patch("app.automation_runner.invoke_agent", return_value={"ok": True, "answer": "现价40.69元，未触及任何买点档位；距理想买点36.0-37.0元尚有约9%空间，距突破买点43.0元尚有5.7%。" + "补充说明：即便内容较长，也应完整输出不截断。" * 10, "error": ""})
    def test_summarize_for_push_uses_llm_rewrite(self, mock_invoke):
        from app.automation_runner import _summarize_for_push

        out = _summarize_for_push(self.SAMPLE_MD)
        self.assertIn("现价40.69元", out)
        self.assertIn("9%", out)
        self.assertGreater(len(out), 200)  # 不硬截断
        mock_invoke.assert_called_once()
        self.assertEqual(mock_invoke.call_args.kwargs.get("role"), "summarize")
        self.assertEqual(mock_invoke.call_args.kwargs.get("mode"), "automation_notification")

    @patch("app.automation_runner.invoke_agent", return_value={"ok": False, "answer": "", "error": "boom"})
    def test_summarize_for_push_fallback_on_failure(self, mock_invoke):
        from app.automation_runner import _summarize_for_push

        out = _summarize_for_push(self.SAMPLE_MD)
        self.assertIn("不建议现价追入", out)
        self.assertNotIn('{"ask_user"', out)
