"""盯盘宝：仅本地 MySQL 集成 + 离线行情、webhook、CLI 协议测试。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote_plus, urlsplit

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

SERVICE = Path(__file__).resolve().parents[1]
DING = {
    "type": "dingtalk",
    "webhook": "https://oapi.dingtalk.com/robot/send?access_token=fixture-token",
    "secret": "fixture-sign-secret",
}
FEISHU = {
    "type": "feishu",
    "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/fixture-hook",
    "secret": "fixture-sign-secret",
}


def cli_module():
    spec = importlib.util.spec_from_file_location(
        "myfund_watch_test_cli",
        SERVICE.parent / "invstbot" / "skills" / "myfund-watch" / "scripts" / "myfund_watch.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mock_connect_http(handler):
    from myfund_legacy import ext_watch_connect as connect

    client = httpx.Client
    return patch.object(
        connect.httpx,
        "Client",
        side_effect=lambda **kwargs: client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )


class ExtWatchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("DB_ENGINE") != "mysql"
            or os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("MYFUND_DB_HOST") not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Use run_tests.sh against local myfund_test_local only")
        from app import config, ext_watch_store
        from myfund_legacy import ext_watch_engine
        from app.db import get_conn
        from myfund_legacy.main import app
        from app.schema_mysql import EXT_WATCH_MYSQL_DDL

        if (
            config.MYFUND_DB_NAME != "myfund_test_local"
            or config.MYFUND_DB_HOST not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Resolved DB configuration is not local test DB")
        cls.store, cls.engine = ext_watch_store, ext_watch_engine
        cls.get_conn = staticmethod(get_conn)
        cls.app = app
        with get_conn() as conn:
            if conn.execute("SELECT DATABASE()").fetchone()[0] != "myfund_test_local":
                raise RuntimeError("Unexpected connected DB")
            historical = (SERVICE.parent / "invstbot" / "migrations/20260924_ext_watch.sql").read_text()
            historical_install = historical.split(
                "CREATE TABLE IF NOT EXISTS ext_watch", 1
            )[0]
            if "quota_watch" not in historical_install:
                raise AssertionError(
                    "historical install migration must keep quota_watch"
                )
            conn.executescript_native(EXT_WATCH_MYSQL_DDL)
            from app.ext_install import migrate_legacy_install_columns

            migrate_legacy_install_columns(conn)
            columns = {
                row[0]
                for row in conn.execute("SHOW COLUMNS FROM ext_install").fetchall()
            }
            leftover = {
                name
                for name in columns
                if name == "quota_watch" or name.startswith(("qq_", "fs_"))
            }
            if leftover:
                raise AssertionError(
                    "ext_install still has watch columns: "
                    + ", ".join(sorted(leftover))
                )

    def setUp(self):
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.ids = []
        self.addCleanup(self.clean)
        self.install, self.secret = self.new_install()

    def clean(self):
        with self.get_conn() as conn:
            for install in self.ids:
                for table in (
                    "ext_watch_event",
                    "ext_watch",
                    "ext_watch_install",
                    "ext_install",
                ):
                    conn.execute(
                        f"DELETE FROM {table} WHERE install_id = ?", (install,)
                    )

    def new_install(self):
        install, secret = "ins_" + uuid.uuid4().hex[:16], uuid.uuid4().hex
        self.ids.append(install)
        response = self.client.post(
            "/ext/v1/install/register", json={"install_id": install, "secret": secret}
        )
        self.assertEqual(response.status_code, 200, response.text)
        return install, secret

    def call(
        self,
        method="GET",
        path="/ext/v1/watch",
        data=None,
        install=None,
        secret=None,
        ts=None,
        sign=None,
    ):
        body = (
            json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
            if data is not None
            else b""
        )
        ts = str(ts if ts is not None else int(time.time()))
        key = hashlib.sha256((secret or self.secret).encode()).hexdigest().encode()
        canonical = f"{ts}\n{method}\n{path.split('?', 1)[0]}\n{hashlib.sha256(body).hexdigest()}".encode()
        signature = (
            sign
            or base64.b64encode(
                hmac.new(key, canonical, hashlib.sha256).digest()
            ).decode()
        )
        return self.client.request(
            method,
            path,
            content=body,
            headers={
                "X-Install-Id": install or self.install,
                "X-Install-Ts": ts,
                "X-Install-Sign": signature,
                "Content-Type": "application/json",
            },
        )

    def create(self, **overrides):
        data = {
            "symbol": "600570",
            "condition": {"type": "price_below", "value": 20},
            "condition_text": "跌破20",
            "notify": DING,
            "interval_sec": 60,
            **overrides,
        }
        return self.call("POST", data=data)

    def watch(self, **overrides):
        response = self.create(**overrides)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["data"]

    def tick(self, now, quotes=None, sender="ok"):
        with (
            patch.object(
                self.engine,
                "fetch_quotes",
                return_value=quotes
                if quotes is not None
                else {("600570", "A"): {"price": 19, "change_pct": -3}},
            ) as fetch,
            patch.object(self.engine, "send_notification", return_value=sender) as send,
        ):
            self.engine.tick(now)
        return fetch, send

    def test_register_idempotent_conflict_and_hash_only(self):
        data = {"install_id": self.install, "secret": self.secret}
        self.assertEqual(
            self.client.post("/ext/v1/install/register", json=data).status_code, 200
        )
        data["secret"] = "different-secret"
        response = self.client.post("/ext/v1/install/register", json=data)
        self.assertEqual(
            (response.status_code, response.json()["code"]), (409, "INSTALL_CONFLICT")
        )
        with self.get_conn() as conn:
            row = dict(
                conn.execute(
                    "SELECT * FROM ext_install WHERE install_id = ?", (self.install,)
                ).fetchone()
            )
        self.assertEqual(
            row["secret_hash"], hashlib.sha256(self.secret.encode()).hexdigest()
        )
        self.assertNotIn(self.secret, json.dumps(row))

    def test_install_record_can_omit_watch_quota(self):
        from app.ext_install import register_install

        install = "ins_" + uuid.uuid4().hex[:16]
        self.ids.append(install)
        with self.get_conn() as conn:
            register_install(conn, install, "b" * 64, "无配额安装")
            columns = {
                row[0]
                for row in conn.execute("SHOW COLUMNS FROM ext_install").fetchall()
            }
            self.assertNotIn("quota_watch", columns)
            self.assertIsNone(
                conn.execute(
                    "SELECT install_id FROM ext_watch_install WHERE install_id = ?",
                    (install,),
                ).fetchone()
            )
        with self.assertRaises(self.store.WatchError) as caught:
            self.store.create_watch(
                install,
                {
                    "symbol": "600570",
                    "condition": {"type": "price_below", "value": 20},
                    "condition_text": "跌破20",
                    "notify": DING,
                    "interval_sec": 60,
                },
            )
        self.assertEqual(caught.exception.code, "WATCH_QUOTA_EXCEEDED")
        with self.get_conn() as conn:
            self.assertIsNone(
                conn.execute(
                    "SELECT watch_id FROM ext_watch WHERE install_id = ?",
                    (install,),
                ).fetchone()
            )

    def test_signature_errors_and_query_exclusion(self):
        cases = [
            ({}, 200, "ok"),
            ({"sign": "wrong"}, 401, "INVALID_SIGN"),
            ({"ts": int(time.time()) - 301}, 401, "SIGN_EXPIRED"),
            ({"ts": int(time.time()) + 301}, 401, "SIGN_EXPIRED"),
            ({"ts": "bad"}, 401, "INVALID_SIGN"),
            ({"install": "ins_unknown"}, 401, "UNKNOWN_INSTALL"),
        ]
        for kwargs, status, code in cases:
            with self.subTest(kwargs=kwargs):
                response = self.call(path="/ext/v1/watch?include_deleted=1", **kwargs)
                self.assertEqual(
                    (response.status_code, response.json()["code"]), (status, code)
                )
        with patch("app.ext_install.time.time", return_value=2000000000):
            for ts in (1999999700, 2000000300):
                self.assertEqual(self.call(ts=ts).status_code, 200)

    def test_body_tampering_and_wrong_key_rejected(self):
        cli = cli_module()
        path = "/ext/v1/watch"
        body = b'{"note":"original"}'
        credentials = {"install_id": self.install, "secret": self.secret}
        headers = cli.signed_headers(credentials, "POST", path, body)
        response = self.client.post(
            path, content=b'{"note":"tampered"}', headers=headers
        )
        self.assertEqual(response.json()["code"], "INVALID_SIGN")
        self.assertEqual(
            self.call(secret="wrong-secret").json()["code"], "INVALID_SIGN"
        )

    def test_crud_idempotency_and_soft_delete(self):
        first = self.watch(client_ref="client-one")
        duplicate = self.watch(client_ref="client-one", symbol="600519")
        self.assertEqual(duplicate["watch_id"], first["watch_id"])
        self.assertTrue(duplicate["idempotent"])
        path = "/ext/v1/watch/" + first["watch_id"]
        self.assertEqual(len(self.call().json()["data"]["items"]), 1)
        self.assertEqual(self.call(path=path).json()["data"]["symbol"], "600570")
        for status in ("paused", "enabled"):
            response = self.call("PATCH", path, {"status": status})
            self.assertEqual(response.json()["data"]["status"], status)
        response = self.call(
            "PATCH",
            path,
            {
                "condition": {"type": "price_above", "value": 30},
                "condition_text": "突破30",
                "notify": FEISHU,
                "note": "备注",
                "interval_sec": 86400,
            },
        )
        self.assertEqual(response.json()["data"]["condition"]["value"], 30)
        self.assertEqual(self.call("DELETE", path).json()["data"]["status"], "deleted")
        self.assertEqual(self.call("DELETE", path).status_code, 200)
        self.assertEqual(self.call().json()["data"]["items"], [])
        self.assertEqual(
            len(
                self.call(path="/ext/v1/watch?include_deleted=1").json()["data"][
                    "items"
                ]
            ),
            1,
        )
        self.assertEqual(
            self.call("PATCH", path, {"status": "enabled"}).status_code, 409
        )
        self.assertTrue(self.watch(client_ref="client-one")["idempotent"])

    def test_install_isolation_for_all_watch_operations_and_events(self):
        watch = self.watch()
        now = datetime.now(self.store.TZ)
        self.tick(now)
        other, secret = self.new_install()
        path = "/ext/v1/watch/" + watch["watch_id"]
        for method in ("GET", "PATCH", "DELETE"):
            response = self.call(
                method,
                path,
                {"status": "paused"} if method == "PATCH" else None,
                install=other,
                secret=secret,
            )
            self.assertEqual(response.status_code, 404)
        for path in (
            "/ext/v1/watch",
            "/ext/v1/watch/events?watch_id=" + watch["watch_id"],
        ):
            self.assertEqual(
                self.call(path=path, install=other, secret=secret).json()["data"][
                    "items"
                ],
                [],
            )

    def test_validation_and_safe_errors(self):
        cases = [
            (
                {"condition": {"type": "price_below", "value": True}},
                "INVALID_CONDITION",
            ),
            (
                {"condition": {"type": "price_between", "low": 22, "high": 18}},
                "INVALID_CONDITION",
            ),
            (
                {
                    "condition": {
                        "type": "change_pct",
                        "op": "<=",
                        "value": -3,
                        "window": "5d",
                    }
                },
                "INVALID_CONDITION",
            ),
            ({"interval_sec": 59}, "INVALID_INTERVAL"),
            ({"interval_sec": 86401}, "INVALID_INTERVAL"),
            ({"interval_sec": True}, "INVALID_INTERVAL"),
            (
                {
                    "notify": {
                        "type": "dingtalk",
                        "webhook": "http://127.0.0.1/private-secret",
                    }
                },
                "INVALID_NOTIFY",
            ),
        ]
        for values, code in cases:
            response = self.create(**values)
            self.assertEqual(
                (response.status_code, response.json()["code"]), (422, code)
            )
            self.assertNotIn("private-secret", response.text)
        path = "/ext/v1/watch/" + self.watch()["watch_id"]
        for body in ({"status": "deleted"}, {"symbol": "600519"}, {"note": "a" * 256}):
            self.assertEqual(self.call("PATCH", path, body).status_code, 422)
        for query in ("limit=x", "limit=0", "since=bad"):
            self.assertEqual(
                self.call(path="/ext/v1/watch/events?" + query).status_code, 422
            )
        with patch.object(
            self.store, "list_watches", side_effect=RuntimeError(DING["webhook"])
        ):
            response = self.call()
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(DING["webhook"], response.text)

    def test_quota_paused_counts_delete_frees_idempotency_precedes_quota(self):
        watches = [self.watch(client_ref=str(i)) for i in range(10)]
        self.assertEqual(self.create().json()["code"], "WATCH_QUOTA_EXCEEDED")
        self.assertTrue(self.watch(client_ref="0")["idempotent"])
        path = "/ext/v1/watch/" + watches[0]["watch_id"]
        self.call("PATCH", path, {"status": "paused"})
        self.assertEqual(self.create().status_code, 403)
        self.call("DELETE", path)
        self.watch()

    def test_concurrent_creates_serialize_quota_and_idempotency(self):
        for _ in range(9):
            self.watch()
        data = {
            "symbol": "600570",
            "condition": {"type": "price_below", "value": 20},
            "condition_text": "跌破20",
            "notify": DING,
            "client_ref": "race",
        }
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: self.store.create_watch(self.install, data), range(4)
                )
            )
        self.assertEqual(len({r["watch_id"] for r in results}), 1)
        self.assertEqual(sum(bool(r.get("idempotent")) for r in results), 3)
        self.assertEqual(self.create().status_code, 403)

    def test_concurrent_distinct_creates_cannot_exceed_quota(self):
        for _ in range(9):
            self.watch()
        data = {
            "symbol": "600570",
            "condition": {"type": "price_below", "value": 20},
            "condition_text": "跌破20",
            "notify": DING,
        }

        def create_one(index):
            try:
                self.store.create_watch(
                    self.install, {**data, "client_ref": str(index)}
                )
                return "ok"
            except self.store.WatchError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(create_one, range(4)))
        self.assertEqual(results.count("ok"), 1)
        self.assertEqual(results.count("WATCH_QUOTA_EXCEEDED"), 3)

    def test_malformed_conditions_and_json_have_uniform_errors(self):
        for condition in (
            {"type": [], "value": 20},
            {"type": "price_below", "value": 10**400},
            {"type": "price_above", "value": float("inf")},
        ):
            with self.subTest(condition=condition):
                response = self.create(condition=condition)
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["code"], "INVALID_CONDITION")
        for raw in (b"[1]", b"not-json", b"\xff"):
            response = self.client.post("/ext/v1/install/register", content=raw)
            self.assertEqual(response.json()["code"], "INVALID_REQUEST")
            self.assertEqual(response.status_code, 422)

    def test_engine_due_batch_limit_and_event_24h_default(self):
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_watch_install SET quota_watch = 60 WHERE install_id = ?",
                (self.install,),
            )
        watches = [self.watch() for _ in range(51)]
        now = datetime.now(self.store.TZ).replace(microsecond=0)
        self.assertEqual(len(self.store.due_watches(now)), 50)
        self.store.record_check(
            watches[0], now - timedelta(days=2), "error", {"code": "QUOTE_UNAVAILABLE"}
        )
        self.assertEqual(self.store.list_events(self.install)["items"], [])
        self.assertEqual(
            len(
                self.store.list_events(
                    self.install, (now - timedelta(days=3)).isoformat()
                )["items"]
            ),
            1,
        )

    def test_engine_hit_miss_cooldown_and_interval(self):
        watch = self.watch()
        now = datetime.now(self.store.TZ).replace(microsecond=0)
        fetch, send = self.tick(now)
        send.assert_called_once()
        fetch.assert_called_once_with([("600570", "A")])
        row = self.store.get_watch(self.install, watch["watch_id"])
        self.assertEqual((row["hit_count"], row["notify_count_today"]), (1, 1))
        event = self.store.list_events(self.install)["items"][0]
        self.assertEqual(
            (event["result"], event["notified"], event["notify_result"]),
            ("hit", 1, "ok"),
        )
        fetch, send = self.tick(now + timedelta(seconds=59))
        fetch.assert_not_called()
        _, send = self.tick(now + timedelta(seconds=60))
        send.assert_not_called()
        self.assertEqual(
            self.store.get_watch(self.install, watch["watch_id"])["hit_count"], 2
        )
        # last_hit_at includes suppressed hits: cooldown restarts at the most recent hit.
        _, send = self.tick(now + timedelta(seconds=1860))
        send.assert_called_once()
        count = len(self.store.list_events(self.install)["items"])
        self.tick(now + timedelta(seconds=1920), {("600570", "A"): {"price": 21}})
        self.assertEqual(len(self.store.list_events(self.install)["items"]), count)

    def test_engine_daily_limit_rollover_and_failed_delivery(self):
        watch = self.watch()
        now = datetime.now(self.store.TZ).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        for i in range(6):
            _, send = self.tick(
                now + timedelta(minutes=31 * i), sender="failed:network"
            )
            self.assertEqual(send.call_count, int(i < 5))
        row = self.store.get_watch(self.install, watch["watch_id"])
        self.assertEqual((row["hit_count"], row["notify_count_today"]), (6, 5))
        _, send = self.tick(now + timedelta(days=1))
        send.assert_called_once()
        self.assertEqual(
            self.store.get_watch(self.install, watch["watch_id"])["notify_count_today"],
            1,
        )

    def test_engine_errors_update_due_and_pause_delete_excluded(self):
        watch = self.watch()
        now = datetime.now(self.store.TZ)
        _, send = self.tick(now, {})
        send.assert_not_called()
        events = self.store.list_events(self.install)["items"]
        self.assertEqual(events[0]["result"], "error")
        self.tick(now + timedelta(seconds=60), {})
        self.assertEqual(len(self.store.list_events(self.install)["items"]), 2)
        path = "/ext/v1/watch/" + watch["watch_id"]
        self.call("PATCH", path, {"status": "paused"})
        fetch, _ = self.tick(now + timedelta(seconds=120))
        fetch.assert_not_called()
        self.call("DELETE", path)
        fetch, _ = self.tick(now + timedelta(seconds=180))
        fetch.assert_not_called()

    def test_event_filter_and_order_and_stale_edit(self):
        first, second = self.watch(), self.watch()
        now = datetime.now(self.store.TZ).replace(microsecond=0)
        self.tick(now)
        self.tick(now + timedelta(seconds=60))
        response = self.call(
            path="/ext/v1/watch/events?limit=1&watch_id=" + first["watch_id"]
        )
        self.assertEqual(
            response.json()["data"]["items"][0]["watch_id"], first["watch_id"]
        )
        self.assertEqual(len(response.json()["data"]["items"]), 1)
        self.store.update_watch(
            self.install,
            second["watch_id"],
            {"condition": {"type": "price_above", "value": 20}},
        )
        self.assertEqual(
            self.store.record_check(second, now, "hit", {"price": 19}), (None, False)
        )
        self.assertEqual(
            self.store.list_events(
                self.install, (now + timedelta(hours=1)).isoformat()
            )["items"],
            [],
        )

    def test_due_limit_and_cross_worker_lock(self):
        self.watch()
        now = datetime.now(self.store.TZ)
        self.assertEqual(len(self.store.due_watches(now, limit=1)), 1)
        with self.get_conn() as conn:
            self.assertEqual(
                conn.execute("SELECT GET_LOCK('myfund_ext_watch_tick', 0)").fetchone()[
                    0
                ],
                1,
            )
            try:
                with patch.object(self.engine, "fetch_quotes") as fetch:
                    self.assertEqual(self.engine.tick(now), 0)
                    fetch.assert_not_called()
            finally:
                conn.execute("SELECT RELEASE_LOCK('myfund_ext_watch_tick')")

    def test_connect_qq_lifecycle_encryption_isolation_and_engine(self):
        from app import config
        from app.secret_store import decrypt_secret

        self.enterContext(patch.object(config, "KEY_ENC_KEY", "connect-test-key"))
        requests, task = [], {}

        def upstream(request):
            requests.append(request)
            body = json.loads(request.content)
            if request.url.path == "/lite/create_bind_task":
                task["key"] = body["key"]
                self.assertEqual(len(base64.b64decode(task["key"])), 32)
                data = {"task_id": "task/中文+?&"}
            else:
                self.assertEqual(body, {"task_id": "task/中文+?&"})
                data = {"status": task.get("status", 0)}
                if data["status"] == 2:
                    nonce = b"123456789012"
                    encrypted = AESGCM(base64.b64decode(task["key"])).encrypt(
                        nonce, b"qq-private-secret", None
                    )
                    data.update(
                        bot_appid="qq-app",
                        user_openid="5B15-private-openid",
                        bot_encrypt_secret=base64.b64encode(nonce + encrypted).decode(),
                    )
            return httpx.Response(200, json={"retcode": 0, "data": data})

        with mock_connect_http(upstream) as client:
            start = self.call(
                "POST", "/ext/v1/install/connect/start", {"platform": "qq"}
            )
            self.assertEqual(start.status_code, 200, start.text)
            result = start.json()["data"]
            self.assertEqual(set(result), {"platform", "qr_url", "expires_hint"})
            self.assertEqual(
                parse_qs(urlsplit(result["qr_url"]).query)["task_id"], ["task/中文+?&"]
            )
            row = self.store.read_connection(self.install, "qq")
            self.assertTrue(row["qq_bind_key"].startswith("enc:v1:"))
            self.assertEqual(decrypt_secret(row["qq_bind_key"]), task["key"])
            status_path = "/ext/v1/install/connect/status?platform=qq"
            self.assertEqual(
                self.call(path=status_path).json()["data"]["status"], "pending"
            )
            task["status"] = 2
            connected = self.call(path=status_path)
            self.assertEqual(
                connected.json()["data"],
                {
                    "platform": "qq",
                    "status": "connected",
                    "account": "5B15***",
                },
            )
            row = self.store.read_connection(self.install, "qq")
            self.assertTrue(row["qq_secret_enc"].startswith("enc:v1:"))
            self.assertIsNone(row["qq_bind_key"])
            self.assertIsNone(row["qq_bind_task_id"])
            self.assertEqual(
                self.store.connection_credentials(self.install, "qq"),
                ("qq-app", "qq-private-secret", "5B15-private-openid"),
            )
            before = len(requests)
            self.call(path=status_path)
            self.assertEqual(len(requests), before)
            for call in client.call_args_list:
                self.assertEqual(
                    call.kwargs, {"timeout": 10.0, "follow_redirects": False}
                )

        second, secret = self.new_install()
        listing = self.call(
            path="/ext/v1/install/connect", install=second, secret=secret
        )
        self.assertTrue(
            all(item["status"] == "expired" for item in listing.json()["data"]["items"])
        )
        listing = self.call(path="/ext/v1/install/connect")
        self.assertNotIn("private", listing.text)
        watch = self.watch(notify={"type": "qq"})
        _, send = self.tick(datetime.now(self.store.TZ))
        self.assertEqual(send.call_args.kwargs, {"install": self.install})
        self.assertEqual(send.call_args.args[0], {"type": "qq"})
        removed = self.call("DELETE", "/ext/v1/install/connect?platform=qq")
        self.assertEqual(removed.status_code, 200)
        self.assertTrue(
            all(
                value is None
                for value in self.store.read_connection(self.install, "qq").values()
            )
        )
        self.assertEqual(
            self.call(
                "PATCH", "/ext/v1/watch/" + watch["watch_id"], {"status": "enabled"}
            ).status_code,
            422,
        )

    def test_connect_feishu_lifecycle_switch_domain_and_credentials(self):
        from app import config
        from app.secret_store import decrypt_secret

        self.enterContext(patch.object(config, "KEY_ENC_KEY", "connect-test-key"))
        seen = []

        def upstream(request):
            body = parse_qs(request.content.decode())
            seen.append((str(request.url), body))
            self.assertIn(
                "application/x-www-form-urlencoded", request.headers["content-type"]
            )
            if body["action"] == ["begin"]:
                self.assertEqual(
                    body,
                    {
                        "action": ["begin"],
                        "archetype": ["PersonalAgent"],
                        "auth_method": ["client_secret"],
                        "request_user_info": ["open_id"],
                    },
                )
                return httpx.Response(
                    200,
                    json={
                        "device_code": "device-private",
                        "user_code": "ABCD",
                        "verification_uri_complete": "https://open.feishu.cn/page/launcher?code=one&from=old",
                    },
                )
            self.assertEqual(
                body,
                {
                    "action": ["poll"],
                    "device_code": ["device-private"],
                    "tp": ["ob_cli_app"],
                },
            )
            if len(seen) == 2:
                return httpx.Response(400, json={"error": "authorization_pending"})
            if request.url.host == "accounts.feishu.cn":
                return httpx.Response(200, json={"user_info": {"tenant_brand": "lark"}})
            return httpx.Response(
                200,
                json={
                    "client_id": "fs-app",
                    "client_secret": "fs-private-secret",
                    "user_info": {
                        "open_id": "ou_private_openid",
                        "tenant_brand": "lark",
                    },
                },
            )

        with mock_connect_http(upstream):
            start = self.call(
                "POST", "/ext/v1/install/connect/start", {"platform": "feishu"}
            )
            self.assertEqual(start.status_code, 200, start.text)
            result = start.json()["data"]
            self.assertEqual(result["user_code"], "ABCD")
            self.assertEqual(
                parse_qs(urlsplit(result["qr_url"]).query),
                {"code": ["one"], "from": ["oc_onboard"], "tp": ["ob_cli_app"]},
            )
            row = self.store.read_connection(self.install, "feishu")
            self.assertTrue(row["fs_bind_device_code"].startswith("enc:v1:"))
            path = "/ext/v1/install/connect/status?platform=feishu"
            self.assertEqual(self.call(path=path).json()["data"]["status"], "pending")
            self.assertEqual(self.call(path=path).json()["data"]["status"], "pending")
            task = json.loads(
                decrypt_secret(
                    self.store.read_connection(self.install, "feishu")[
                        "fs_bind_device_code"
                    ]
                )
            )
            self.assertEqual(task["domain"], "lark")
            result = self.call(path=path)
            self.assertEqual(result.json()["data"]["status"], "connected")
            self.assertNotIn("private", result.text)
        self.assertEqual(
            seen[-1][0], "https://accounts.larksuite.com/oauth/v1/app/registration"
        )
        self.assertEqual(
            self.store.connection_credentials(self.install, "feishu"),
            ("fs-app", "fs-private-secret", "ou_private_openid"),
        )
        self.assertIsNone(
            self.store.read_connection(self.install, "feishu")["fs_bind_device_code"]
        )

    def test_connect_notify_validation_defaults_update_and_channel_clear(self):
        for platform in ("qq", "feishu"):
            with self.subTest(platform=platform):
                result = self.create(notify={"type": platform})
                self.assertEqual(result.status_code, 422)
                self.assertIn(
                    "myfund-watch connect " + platform, result.json()["detail"]
                )
                watch = self.watch()
                path = "/ext/v1/watch/" + watch["watch_id"]
                self.assertEqual(
                    self.call(
                        "PATCH", path, {"notify": {"type": platform}}
                    ).status_code,
                    422,
                )
                columns = self.store.CONNECT_COLUMNS[platform]
                self.store.write_connection(
                    self.install,
                    platform,
                    dict(zip(columns[:3], ("app", "secret", "openid"))),
                )
                self.assertEqual(
                    self.create(notify={"type": platform}).status_code, 200
                )
                self.assertEqual(
                    self.call(
                        "PATCH", path, {"notify": {"type": platform}}
                    ).status_code,
                    200,
                )
                with self.get_conn() as conn:
                    conn.execute(
                        "UPDATE ext_install SET notify_default = ? WHERE install_id = ?",
                        (json.dumps({"type": platform}), self.install),
                    )
                data = {
                    "symbol": "600570",
                    "condition": {"type": "price_below", "value": 20},
                    "condition_text": "低于20",
                }
                self.assertEqual(self.call("POST", data=data).status_code, 200)
                self.store.clear_connection(self.install, platform)
                self.assertEqual(self.call("POST", data=data).status_code, 422)
        self.store.write_connection(self.install, "qq", {"qq_app_id": "keep"})
        self.store.clear_connection(self.install, "feishu")
        self.assertEqual(
            self.store.read_connection(self.install, "qq")["qq_app_id"], "keep"
        )

    def test_connect_auth_errors_expiry_and_stale_poll(self):
        from myfund_legacy import ext_watch_connect as connect

        for method, path, data in (
            ("POST", "/ext/v1/install/connect/start", {"platform": "qq"}),
            ("GET", "/ext/v1/install/connect/status?platform=qq", None),
            ("GET", "/ext/v1/install/connect", None),
            ("DELETE", "/ext/v1/install/connect?platform=qq", None),
        ):
            self.assertEqual(
                self.call(method, path, data, sign="invalid").status_code, 401
            )
        for platform in ("telegram", None, [], 2):
            self.assertEqual(
                self.call(
                    "POST", "/ext/v1/install/connect/start", {"platform": platform}
                ).status_code,
                422,
            )
        with mock_connect_http(
            lambda req: httpx.Response(
                200, json={"retcode": 1, "msg": "private-secret"}
            )
        ):
            result = self.call(
                "POST", "/ext/v1/install/connect/start", {"platform": "qq"}
            )
            self.assertEqual(result.status_code, 502)
            self.assertNotIn("private", result.text)
        self.store.write_connection(
            self.install, "qq", {"qq_bind_task_id": "old", "qq_bind_key": "key"}
        )
        with mock_connect_http(
            lambda req: httpx.Response(200, json={"retcode": 0, "data": {"status": 3}})
        ):
            self.assertEqual(connect.status(self.install, "qq")["status"], "expired")
        self.assertTrue(
            all(
                v is None
                for v in self.store.read_connection(self.install, "qq").values()
            )
        )
        # Finish a real decrypted poll after DELETE; its compare-and-set must fail.
        key, nonce = b"k" * 32, b"n" * 12
        self.store.write_connection(
            self.install,
            "qq",
            {"qq_bind_task_id": "old", "qq_bind_key": base64.b64encode(key).decode()},
        )

        def late_response(req):
            self.store.clear_connection(self.install, "qq")
            return httpx.Response(
                200,
                json={
                    "retcode": 0,
                    "data": {
                        "status": 2,
                        "bot_appid": "late",
                        "user_openid": "private",
                        "bot_encrypt_secret": base64.b64encode(
                            nonce + AESGCM(key).encrypt(nonce, b"secret", None)
                        ).decode(),
                    },
                },
            )

        with mock_connect_http(late_response):
            self.assertEqual(connect.status(self.install, "qq")["status"], "expired")
        self.assertTrue(
            all(
                v is None
                for v in self.store.read_connection(self.install, "qq").values()
            )
        )


class WatchPureTests(unittest.TestCase):
    def test_install_notify_shapes_reject_extra_fields(self):
        from app.ext_watch_store import WatchError, validate_notify

        for platform in ("qq", "feishu"):
            self.assertEqual(validate_notify({"type": platform}), {"type": platform})
            for key in ("secret", "extra", "user_id", "channel_id", "openid", "app_id"):
                with (
                    self.subTest(platform=platform, key=key),
                    self.assertRaises(WatchError),
                ):
                    validate_notify({"type": platform, key: "bad"})

    def test_install_senders_protocol_success_and_qq_401_retry(self):
        from myfund_legacy import ext_watch_connect as connect
        from myfund_legacy import ext_watch_notify as notify

        for platform in ("qq", "feishu"):
            seen = []

            def upstream(request, seen=seen, platform=platform):
                seen.append(request)
                body = json.loads(request.content)
                if request.url.path == "/app/getAppAccessToken":
                    self.assertEqual(body, {"appId": "app", "clientSecret": "secret"})
                    self.assertEqual(
                        str(request.url), "https://bots.qq.com/app/getAppAccessToken"
                    )
                    return httpx.Response(
                        200, json={"access_token": "fresh" if len(seen) > 2 else "old"}
                    )
                if request.url.path.endswith("tenant_access_token/internal"):
                    self.assertEqual(body, {"app_id": "app", "app_secret": "secret"})
                    self.assertEqual(str(request.url), connect.FEISHU_TOKEN_URL)
                    return httpx.Response(
                        200, json={"code": 0, "tenant_access_token": "tenant-token"}
                    )
                if platform == "qq":
                    self.assertEqual(
                        str(request.url),
                        "https://api.sgroup.qq.com/v2/users/openid/messages",
                    )
                    self.assertEqual(body, {"msg_type": 0, "content": "中文提醒"})
                    self.assertEqual(request.headers["X-Union-Appid"], "app")
                    if len(seen) == 2:
                        self.assertEqual(request.headers["Authorization"], "QQBot old")
                        return httpx.Response(
                            401, text="non-json private upstream failure"
                        )
                    self.assertEqual(request.headers["Authorization"], "QQBot fresh")
                    return httpx.Response(200, json={"id": "message-id"})
                self.assertEqual(str(request.url), connect.FEISHU_MESSAGE_URL)
                self.assertEqual(
                    request.headers["Authorization"], "Bearer tenant-token"
                )
                self.assertEqual(
                    body,
                    {
                        "receive_id": "openid",
                        "msg_type": "text",
                        "content": '{"text": "中文提醒"}',
                    },
                )
                return httpx.Response(200, json={"code": 0})

            with (
                patch.object(
                    connect.store,
                    "connection_credentials",
                    return_value=("app", "secret", "openid"),
                ) as creds,
                mock_connect_http(upstream) as client,
                patch.object(notify, "site_send_notification") as site,
            ):
                self.assertEqual(
                    notify.send_notification(
                        {"type": platform}, "中文提醒", install="ins_test"
                    ),
                    "ok",
                )
                creds.assert_called_once_with("ins_test", platform)
                site.assert_not_called()
                self.assertEqual(len(seen), 4 if platform == "qq" else 2)
                for call in client.call_args_list:
                    self.assertEqual(call.kwargs["timeout"], 10.0)

    def test_install_senders_failures_are_contained_and_sanitized(self):
        from myfund_legacy import ext_watch_connect as connect
        from myfund_legacy import ext_watch_notify as notify

        for platform in ("qq", "feishu"):
            for kind, expected in (
                ("token", "failed:http_500"),
                ("business", "failed:123"),
                ("unauthorized", "failed:http_401"),
                ("network", "failed:network"),
                ("malformed", "failed:response"),
            ):
                seen = []

                def upstream(request, seen=seen, kind=kind):
                    seen.append(request)
                    if kind == "network":
                        raise httpx.ConnectError("private secret", request=request)
                    if kind == "token":
                        return httpx.Response(500, json={"msg": "private secret"})
                    if "token" in request.url.path.lower():
                        return httpx.Response(
                            200,
                            json={
                                "code": 0,
                                "access_token": "token",
                                "tenant_access_token": "token",
                            },
                        )
                    if kind == "unauthorized":
                        return httpx.Response(401, json=["private secret"])
                    if kind == "malformed":
                        return httpx.Response(200, text="not JSON: private secret")
                    return httpx.Response(
                        200, json={"code": 123, "msg": "private secret"}
                    )

                with (
                    self.subTest(platform=platform, kind=kind),
                    patch.object(
                        connect.store,
                        "connection_credentials",
                        return_value=("app", "secret", "openid"),
                    ),
                    mock_connect_http(upstream),
                ):
                    result = notify.send_notification(
                        {"type": platform}, "text", install="ins_test"
                    )
                    self.assertEqual(result, expected)
                    if kind == "unauthorized":
                        self.assertEqual(len(seen), 4 if platform == "qq" else 2)
            with patch.object(
                connect.store,
                "connection_credentials",
                side_effect=ValueError("private"),
            ):
                self.assertEqual(
                    notify.send_notification(
                        {"type": platform}, "text", install="ins_test"
                    ),
                    "failed:ValueError",
                )

    def test_connect_protocol_invalid_secrets_and_feishu_terminal_states(self):
        from myfund_legacy import ext_watch_connect as connect

        key, nonce = b"k" * 32, b"n" * 12
        ciphertext = base64.b64encode(
            nonce + AESGCM(key).encrypt(nonce, b"secret", None)
        ).decode()
        for encrypted, encoded_key in (
            ("invalid", base64.b64encode(key).decode()),
            (ciphertext, base64.b64encode(b"x" * 32).decode()),
            (ciphertext, base64.b64encode(b"short").decode()),
        ):
            with self.assertRaises(connect.ConnectError):
                connect.qq_decrypt_secret(encrypted, encoded_key)
        for error, status in (
            ("authorization_pending", "pending"),
            ("slow_down", "pending"),
            ("access_denied", "expired"),
            ("expired_token", "expired"),
        ):
            with mock_connect_http(
                lambda req, error=error: httpx.Response(400, json={"error": error})
            ):
                self.assertEqual(connect.feishu_poll("device")["status"], status)
        for payload in (
            {"error": "unknown", "error_description": "private"},
            {"client_id": "app", "client_secret": "private", "user_info": {}},
        ):
            with (
                mock_connect_http(
                    lambda req, payload=payload: httpx.Response(200, json=payload)
                ),
                self.assertRaises(connect.ConnectError),
            ):
                connect.feishu_poll("device")

    def test_condition_boundaries(self):
        from myfund_legacy.ext_watch_engine import evaluate

        cases = [
            ({"type": "price_below", "value": 20}, 20, False),
            ({"type": "price_above", "value": 20}, 20, False),
            ({"type": "price_between", "low": 18, "high": 22}, 18, True),
            ({"type": "price_between", "low": 18, "high": 22}, 22, True),
            ({"type": "change_pct", "op": "<=", "value": -3}, 19, True),
        ]
        for condition, price, expected in cases:
            self.assertEqual(
                evaluate(condition, {"price": price, "change_pct": -3}), expected
            )
        with self.assertRaises(ValueError):
            evaluate({"type": "price_above", "value": 20}, {"price": float("nan")})
        with self.assertRaises(ValueError):
            evaluate({"type": "change_pct", "op": ">", "value": 2}, {"price": 20})

    def test_batch_quote_adapter_deduplicates_and_handles_partial_response(self):
        from myfund_legacy import ext_watch_engine as engine

        tech = engine.tech_module()
        keys = [("600570", "A"), ("600570.SH", "A"), ("00700", "HK"), ("AAPL", "US")]
        payload = {
            "items": [
                {"symbol": "sh600570", "last": 19, "prev_close": 20},
                {"symbol": "usAAPL", "price": 200, "change_pct": 2},
            ]
        }
        with patch.object(tech, "fetch_json", return_value=payload) as fetch:
            result = engine.fetch_quotes(keys)
        fetch.assert_called_once_with(
            "/api/v1/realtime/quotes", {"symbols": "hk00700,sh600570,usAAPL"}
        )
        self.assertAlmostEqual(result[("600570", "A")]["change_pct"], -5)
        self.assertEqual(result[("600570.SH", "A")]["price"], 19)
        self.assertNotIn(("00700", "HK"), result)
        self.assertEqual(result[("AAPL", "US")]["price"], 200)

    def test_dingtalk_and_feishu_signatures_and_body(self):
        from myfund_legacy import ext_watch_notify as notify
        from app.notify import dingtalk_webhook_sign, feishu_webhook_sign

        for config in (DING, FEISHU):
            with (
                patch.object(notify, "build_opener") as opener,
                patch.object(notify.time, "time", return_value=1000),
            ):
                response = opener.return_value.open.return_value.__enter__.return_value
                response.read.return_value = (
                    b'{"errcode":0}' if config is DING else b'{"code":0}'
                )
                self.assertEqual(notify.send_notification(config, "中文提醒"), "ok")
                args, kwargs = opener.return_value.open.call_args
                self.assertEqual(kwargs["timeout"], 10)
                req = args[0]
                body = json.loads(req.data)
                if config is DING:
                    query = parse_qs(urlsplit(req.full_url).query)
                    self.assertEqual(query["timestamp"], ["1000000"])
                    self.assertEqual(
                        query["sign"],
                        [
                            unquote_plus(
                                dingtalk_webhook_sign("1000000", config["secret"])
                            )
                        ],
                    )
                    self.assertEqual(body["markdown"]["text"], "中文提醒")
                else:
                    self.assertEqual(
                        body["sign"], feishu_webhook_sign("1000", config["secret"])
                    )
                    self.assertEqual(body["content"]["text"], "中文提醒")

    def test_sender_retries_once_and_redacts_failures(self):
        from myfund_legacy import ext_watch_notify as notify

        for error in (
            URLError(DING["webhook"]),
            HTTPError(DING["webhook"], 503, "secret", {}, None),
        ):
            with patch.object(notify, "build_opener") as opener:
                opener.return_value.open.side_effect = error
                result = notify.send_notification(DING, "提醒")
                self.assertTrue(result.startswith("failed:"))
                self.assertEqual(opener.return_value.open.call_count, 2)
                self.assertNotIn(DING["webhook"], result)
        with patch.object(notify, "build_opener") as opener:
            self.assertEqual(
                notify.send_notification({"type": "qq"}, "提醒"),
                "failed:invalid_notify",
            )
            self.assertEqual(
                notify.send_notification(
                    {"type": "feishu", "webhook": "http://localhost"}, "提醒"
                ),
                "failed:invalid_notify",
            )
            opener.assert_not_called()
        with patch.object(notify, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.read.side_effect = [b'{"errcode":123}', b'{"errcode":0}']
            self.assertEqual(notify.send_notification(DING, "提醒"), "ok")
            self.assertEqual(opener.return_value.open.call_count, 2)

    def test_qq_sender_success(self):
        from myfund_legacy import ext_watch_notify as notify

        with patch.object(
            notify, "site_send_notification", return_value={"ok": True, "sent": []}
        ) as send:
            self.assertEqual(
                notify.send_notification(
                    {"type": "qq", "user_id": 7, "channel_id": 12}, "中文提醒"
                ),
                "ok",
            )
        send.assert_called_once_with(
            user_id=7,
            kind="watch_alert",
            payload={"title": "盯盘宝提醒", "body": "中文提醒", "link": ""},
            channel_id=12,
            ignore_enabled=False,
            max_attempts=1,
        )

    def test_qq_sender_failure(self):
        from myfund_legacy import ext_watch_notify as notify

        for result, expected in (
            ({"ok": False, "error": "send_error"}, "failed:send_error"),
            ({"ok": False, "reason": "no_channel"}, "failed:no_channel"),
            ({"ok": False, "sent": []}, "failed:unknown"),
        ):
            with (
                self.subTest(result=result),
                patch.object(
                    notify, "site_send_notification", return_value=result
                ) as send,
            ):
                self.assertEqual(
                    notify.send_notification(
                        {"type": "qq", "user_id": 7, "channel_id": 12}, "中文提醒"
                    ),
                    expected,
                )
                send.assert_called_once_with(
                    user_id=7,
                    kind="watch_alert",
                    payload={"title": "盯盘宝提醒", "body": "中文提醒", "link": ""},
                    channel_id=12,
                    ignore_enabled=False,
                    max_attempts=1,
                )

    def test_qq_sender_exception_is_contained(self):
        from myfund_legacy import ext_watch_notify as notify

        with patch.object(
            notify, "site_send_notification", side_effect=RuntimeError("private detail")
        ) as send:
            self.assertEqual(
                notify.send_notification(
                    {"type": "qq", "user_id": 7, "channel_id": 12}, "提醒"
                ),
                "failed:RuntimeError",
            )
        send.assert_called_once()

    def test_validate_notify_qq_valid(self):
        from app.ext_watch_store import validate_notify

        config = {"type": "qq", "user_id": 7, "channel_id": 12}
        self.assertEqual(validate_notify(config), config)

    def test_validate_notify_qq_missing_ids(self):
        from app.ext_watch_store import WatchError, validate_notify

        for config in (
            {"type": "qq", "channel_id": 12},
            {"type": "qq", "user_id": 7},
        ):
            with self.subTest(config=config), self.assertRaises(WatchError) as caught:
                validate_notify(config)
            self.assertEqual(caught.exception.code, "INVALID_NOTIFY")

    def test_validate_notify_qq_requires_positive_integers(self):
        from app.ext_watch_store import WatchError, validate_notify

        for key in ("user_id", "channel_id"):
            for value in (0, -1, True, False, 1.5, "7", None):
                config = {"type": "qq", "user_id": 7, "channel_id": 12, key: value}
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaises(WatchError) as caught,
                ):
                    validate_notify(config)
                self.assertEqual(caught.exception.code, "INVALID_NOTIFY")

    def test_engine_switch_and_cancellation_joins_worker(self):
        from myfund_legacy import ext_watch_engine as engine
        from app.background_tasks import set_background_tasks_accepting

        async def exercise():
            set_background_tasks_accepting(True)
            with patch.dict(os.environ, {"MYFUND_EXT_WATCH_ENGINE": "off"}):
                self.assertIsNone(engine.start_engine())
            with patch.dict(os.environ, {"MYFUND_EXT_WATCH_ENGINE": "on"}):
                task = engine.start_engine()
                await engine.stop_engine(task)
                self.assertTrue(task.done())
            started, finished = threading.Event(), threading.Event()

            def blocking_tick(*, stop):
                started.set()
                stop.wait(timeout=2)
                finished.set()

            with (
                patch.object(engine, "TICK_SECONDS", 0),
                patch.object(engine, "tick", side_effect=blocking_tick),
            ):
                task = asyncio.create_task(engine.engine_loop())
                for _ in range(100):
                    if started.is_set():
                        break
                    await asyncio.sleep(0.01)
                self.assertTrue(started.is_set())
                await engine.stop_engine(task)
                self.assertTrue(finished.is_set())

        asyncio.run(exercise())


class WatchCLITests(unittest.TestCase):
    def setUp(self):
        self.cli = cli_module()
        self.monkeypatch = self.enterContext(MonkeyPatch.context())
        self.monkeypatch.delenv("MYFUND_WATCH_HTTP_CMD", raising=False)
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(
            patch.object(self.cli.Path, "home", return_value=Path(self.temp))
        )

    def test_cli_connect_status_remove_links_and_notify_shapes(self):
        self.cli.save(
            "credentials.json",
            {
                "install_id": "ins_test",
                "secret": "private",
                "server_base": "https://test",
            },
        )
        for platform in ("qq", "feishu"):
            self.assertEqual(self.cli.parse_notify(platform), {"type": platform})
            response = {
                "platform": platform,
                "qr_url": "https://accounts.feishu.cn/connect?code=test",
                "expires_hint": "请尽快完成",
                "user_code": "ABCD" if platform == "feishu" else "",
                "secret": "private",
                "openid": "private",
            }
            for machine in (False, True):
                with (
                    patch.object(self.cli, "request", return_value=response) as request,
                    redirect_stdout(io.StringIO()) as output,
                ):
                    args = ["connect", platform] + (["--json"] if machine else [])
                    self.assertEqual(self.cli.main(args), 0)
                    self.assertEqual(
                        request.call_args.args[1:],
                        (
                            "POST",
                            "/ext/v1/install/connect/start",
                            {"platform": platform},
                        ),
                    )
                    shown = output.getvalue()
                    self.assertIn(response["qr_url"], shown)
                    self.assertNotIn("private", shown)
                    if not machine:
                        self.assertIn(
                            "在手机浏览器打开或扫码完成，然后运行 connect-status 确认",
                            shown,
                        )
                        if platform == "feishu":
                            self.assertIn("ABCD", shown)
            removed = {"platform": platform, "status": "expired", "account": ""}
            with (
                patch.object(self.cli, "request", return_value=removed) as request,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(self.cli.main(["connect-remove", platform]), 0)
                self.assertEqual(
                    request.call_args.args[1:],
                    ("DELETE", "/ext/v1/install/connect?platform=" + platform),
                )
        statuses = [
            {"platform": "qq", "status": "connected", "account": "ABCD***"},
            {"platform": "feishu", "status": "pending", "account": ""},
        ]
        with (
            patch.object(self.cli, "request", side_effect=statuses) as request,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(self.cli.main(["connect-status"]), 0)
            self.assertIn("已绑定", output.getvalue())
            self.assertIn("等待扫码", output.getvalue())
            self.assertEqual(
                [call.args[2] for call in request.call_args_list],
                [
                    "/ext/v1/install/connect/status?platform=qq",
                    "/ext/v1/install/connect/status?platform=feishu",
                ],
            )
        for platform in ("qq", "feishu"):
            watch = {
                "watch_id": "w_test",
                "symbol": "600570",
                "condition_text": "price<20",
                "status": "enabled",
                "interval_sec": 300,
                "notify": {"type": platform},
            }
            with (
                patch.object(self.cli, "request", return_value=watch) as request,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    self.cli.main(
                        [
                            "create",
                            "--symbol",
                            "600570",
                            "--cond",
                            "price<20",
                            "--notify",
                            platform,
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    request.call_args.args[3]["notify"], {"type": platform}
                )
                self.assertEqual(
                    self.cli.main(["update", "w_test", "--notify", platform]), 0
                )
                self.assertEqual(
                    request.call_args.args[3]["notify"], {"type": platform}
                )

    def test_parsers_all_conditions_and_notify_port(self):
        for text, kind in (
            ("price<20", "price_below"),
            ("price>30", "price_above"),
            ("price in [18,22]", "price_between"),
            ("chg<=-3", "change_pct"),
            ("chg>2", "change_pct"),
        ):
            self.assertEqual(self.cli.parse_condition(text)["type"], kind)
        for text in ("price=20", "price in [22,18]", "price<-1", "price>inf"):
            with self.assertRaises(self.cli.CLIError):
                self.cli.parse_condition(text)
        parsed = self.cli.parse_notify(
            "dingtalk:https://oapi.dingtalk.com:443/robot/send?access_token=test:SEC123"
        )
        self.assertEqual(parsed["secret"], "SEC123")
        self.assertIn(":443/", parsed["webhook"])
        self.assertEqual(
            self.cli.parse_notify("feishu:" + FEISHU["webhook"])["webhook"],
            FEISHU["webhook"],
        )

    def test_parse_notify_qq_valid(self):
        for text, user_id, channel_id in (("qq:7:12", 7, 12), ("qq:001:002", 1, 2)):
            with self.subTest(text=text):
                self.assertEqual(
                    self.cli.parse_notify(text),
                    {"type": "qq", "user_id": user_id, "channel_id": channel_id},
                )

    def test_parse_notify_qq_invalid(self):
        for text in (
            "qq:",
            "qq:7",
            "qq::12",
            "qq:7:",
            "qq:7:12:34",
            "qq:abc:12",
            "qq:7:abc",
            "qq:1.5:12",
            "qq:7:1.5",
            "qq:0:12",
            "qq:7:0",
            "qq:-1:12",
            "qq:7:-1",
            "qq: 7:12",
            "qq:7:12\n",
        ):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(self.cli.CLIError, "正整数.*qq:7:12"),
            ):
                self.cli.parse_notify(text)

    def test_qq_create_update_and_safe_display(self):
        self.cli.save(
            "credentials.json",
            {"install_id": "ins_fixture", "secret": "private-secret"},
        )
        notify = {"type": "qq", "user_id": 123456, "channel_id": 654321}
        watch = {
            "watch_id": "w_fixture",
            "symbol": "600570",
            "status": "enabled",
            "condition_text": "price<20",
            "interval_sec": 300,
            "notify": notify,
        }
        for args, method in (
            (["create", "--symbol", "600570", "--cond", "price<20"], "POST"),
            (["update", "w_fixture"], "PATCH"),
        ):
            with (
                self.subTest(command=args[0]),
                patch.object(self.cli, "request", return_value=watch) as req,
                redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(
                    self.cli.main([*args, "--notify", "qq:123456:654321", "--json"]),
                    0,
                )
                self.assertEqual(req.call_args.args[1], method)
                self.assertEqual(req.call_args.args[3]["notify"], notify)
                self.assertEqual(
                    json.loads(output.getvalue())["data"]["notify"], {"type": "qq"}
                )
        with redirect_stdout(io.StringIO()) as output:
            self.cli.display(watch, False)
        self.assertIn("w_fixture", output.getvalue())
        self.assertNotIn("123456", output.getvalue())
        self.assertNotIn("654321", output.getvalue())
        self.assertEqual(watch["notify"], notify)

    def test_register_retry_reuses_credentials_and_private_files(self):
        with (
            patch.object(
                self.cli, "request", side_effect=self.cli.CLIError("网络失败")
            ),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(self.cli.main(["register"]), 1)
        credentials = self.cli.load("credentials.json")
        with patch.object(
            self.cli,
            "request",
            return_value={"install_id": credentials["install_id"], "quota_watch": 10},
        ) as req:
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(self.cli.main(["register", "--json"]), 0)
            self.assertEqual(req.call_args.args[0], credentials)
            self.assertNotIn(credentials["secret"], output.getvalue())
        self.assertEqual(
            (Path(self.temp) / ".myfund-watch/credentials.json").stat().st_mode & 0o777,
            0o600,
        )
        self.assertEqual(
            (Path(self.temp) / ".myfund-watch").stat().st_mode & 0o777, 0o700
        )

    def test_commands_cache_sync_and_redacted_json(self):
        credentials = {
            "install_id": "ins_fixture",
            "secret": "private-secret",
            "server_base": "http://localhost",
        }
        self.cli.save("credentials.json", credentials)
        watch = {
            "watch_id": "w_fixture",
            "symbol": "600570",
            "status": "enabled",
            "condition_text": "price<20",
            "interval_sec": 300,
            "notify": DING,
        }
        with patch.object(self.cli, "request", return_value=watch) as req:
            for args in (
                [
                    "create",
                    "--symbol",
                    "600570",
                    "--cond",
                    "price<20",
                    "--notify",
                    "dingtalk:" + DING["webhook"] + ":" + DING["secret"],
                ],
                ["show", "w_fixture"],
                ["pause", "w_fixture"],
                ["resume", "w_fixture"],
                ["update", "w_fixture", "--cond", "chg>2"],
                ["delete", "w_fixture", "--yes"],
            ):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(self.cli.main([*args, "--json"]), 0)
                self.assertNotIn(DING["webhook"], output.getvalue())
                self.assertNotIn(DING["secret"], output.getvalue())
            self.assertEqual(req.call_args.args[1], "DELETE")
        self.cli.save("watches.json", {"w_stale": watch})
        with patch.object(self.cli, "request", return_value={"items": [watch]}):
            for command in ("list", "sync", "events"):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(self.cli.main([command, "--json"]), 0)
        self.assertTrue(self.cli.load("watches.json")["w_stale"]["_stale"])
        self.assertIn("last_sync_at", self.cli.load("state.json"))

    def test_cli_http_signs_exact_wire_bytes_and_disables_redirect(self):
        credentials = {
            "install_id": "ins_fixture",
            "secret": "private-secret",
            "server_base": "https://example.test",
        }
        with patch.object(self.cli, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"code":"ok","data":{}}'
            self.cli.request(
                credentials, "PATCH", "/ext/v1/watch/w_fixture", {"note": "中文"}
            )
            req = opener.return_value.open.call_args.args[0]
            headers = {k.lower(): v for k, v in req.header_items()}
            from app.ext_watch_store import signature

            expected = signature(
                hashlib.sha256(credentials["secret"].encode()).hexdigest(),
                headers["x-install-ts"],
                "PATCH",
                "/ext/v1/watch/w_fixture",
                req.data,
            )
            self.assertEqual(headers["x-install-sign"], expected)
            self.assertIsInstance(opener.call_args.args[0], self.cli.NoRedirect)

    def test_cli_safe_argparse_errors(self):
        with redirect_stderr(io.StringIO()) as output, self.assertRaises(SystemExit):
            self.cli.main(
                [
                    "create",
                    "--symbol",
                    "600570",
                    "--cond",
                    "price<20",
                    "--interval",
                    DING["webhook"],
                ]
            )
        self.assertNotIn(DING["webhook"], output.getvalue())

    def test_cli_wrapper_command_and_signed_wire_bytes(self):
        from app.ext_watch_store import signature

        credentials = {
            "install_id": "ins_fixture",
            "secret": "private-secret",
            "server_base": "https://example.test/api/",
        }
        self.monkeypatch.setenv(
            "MYFUND_WATCH_HTTP_CMD", '"/opt/platform tools/alipay-bot" curl-proxy --'
        )
        self.monkeypatch.setattr(self.cli.time, "time", lambda: 1700000000)
        for method, path, data, authenticated in (
            ("GET", "/ext/v1/watch?include_deleted=1", None, True),
            ("PATCH", "/ext/v1/watch/w_fixture", {"note": "中文 $(id); '"}, True),
            ("POST", "/ext/v1/watch", {}, True),
            (
                "POST",
                "/ext/v1/install/register",
                {"install_id": "ins_fixture", "secret": "private-secret"},
                False,
            ),
        ):
            raw = (
                json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
                if data is not None
                else b""
            )
            expected = [
                # alipay-bot 分支：curl-proxy 后直接跟 curl 参数，不再多带 "curl" 可执行名。
                "/opt/platform tools/alipay-bot",
                "curl-proxy",
                "--",
                "-s",
                "-S",
                "-X",
                method,
                "-H",
                "Content-Type: application/json",
            ]
            if authenticated:
                sign = signature(
                    hashlib.sha256(credentials["secret"].encode()).hexdigest(),
                    "1700000000",
                    method,
                    "/api" + path.split("?", 1)[0],
                    raw,
                )
                expected.extend(
                    [
                        "-H",
                        "X-Install-Id: ins_fixture",
                        "-H",
                        "X-Install-Ts: 1700000000",
                        "-H",
                        f"X-Install-Sign: {sign}",
                    ]
                )
            if data is not None:
                expected.extend(["--data-binary", raw.decode()])
            expected.append("https://example.test/api" + path)
            calls = []

            def run(command, calls=calls, **kwargs):
                calls.append((command, kwargs))
                return subprocess.CompletedProcess(
                    command, 0, '{"code":"ok","data":{"items":[]}}', ""
                )

            self.monkeypatch.setattr(self.cli.subprocess, "run", run)
            with (
                self.subTest(method=method, data=data),
                patch.object(self.cli, "build_opener") as opener,
                redirect_stderr(io.StringIO()) as output,
            ):
                self.assertEqual(
                    self.cli.request(credentials, method, path, data, authenticated),
                    {"items": []},
                )
                opener.assert_not_called()
                self.assertEqual(output.getvalue(), "")
            self.assertEqual(
                calls,
                [
                    (
                        expected,
                        {
                            "capture_output": True,
                            "text": True,
                            "timeout": 60,
                            "check": False,
                        },
                    )
                ],
            )

    def test_cli_wrapper_failures_and_redacted_stderr(self):
        credentials = {
            "install_id": "ins_fixture",
            "secret": "private-secret",
            "server_base": "https://example.test",
        }
        self.monkeypatch.setenv(
            "MYFUND_WATCH_HTTP_CMD", "alipay-bot curl-proxy --token wrapper-token --"
        )

        def failed(command, **kwargs):
            sign_header = next(v for v in command if v.startswith("X-Install-Sign:"))
            self.sign = sign_header.split(": ", 1)[1]
            return subprocess.CompletedProcess(
                command,
                7,
                '{"code":"ok","data":{}}',
                "proxy failed "
                + " ".join(
                    [
                        credentials["secret"],
                        sign_header,
                        DING["secret"],
                        DING["webhook"],
                        "wrapper-token",
                        "x" * 300,
                    ]
                ),
            )

        self.monkeypatch.setattr(self.cli.subprocess, "run", failed)
        with (
            patch.object(self.cli, "build_opener") as opener,
            self.assertRaisesRegex(
                self.cli.CLIError, "退出码 7，proxy failed"
            ) as caught,
        ):
            self.cli.request(credentials, "POST", "/ext/v1/watch", {"notify": DING})
        opener.assert_not_called()
        detail = str(caught.exception)
        # 详情除脱敏后的代理错误外，还带 MYFUND_WATCH_HTTP_CMD 排查提示，长度上限据此放宽；
        # 关键是下方断言仍保证不泄漏凭证。
        self.assertLessEqual(len(detail.split("，", 1)[1]), 400)
        self.assertIn("退出码 7", detail)
        self.assertIn("MYFUND_WATCH_HTTP_CMD", detail)
        for secret in (
            credentials["secret"],
            self.sign,
            DING["secret"],
            DING["webhook"],
            "wrapper-token",
        ):
            self.assertNotIn(secret, detail)

        for stdout in (
            "not JSON",
            "[]",
            "null",
            '{"code":"error","data":{}}',
            '{"code":"ok"}',
            '{"code":"ok","data":[]}',
        ):
            self.monkeypatch.setattr(
                self.cli.subprocess,
                "run",
                lambda *args, stdout=stdout, **kwargs: subprocess.CompletedProcess(
                    [], 0, stdout, ""
                ),
            )
            with self.subTest(stdout=stdout), self.assertRaises(self.cli.CLIError):
                self.cli.request(credentials, "GET", "/ext/v1/watch")

        for error in (FileNotFoundError("private"), subprocess.TimeoutExpired([], 60)):

            def raises(*args, error=error, **kwargs):
                raise error

            self.monkeypatch.setattr(self.cli.subprocess, "run", raises)
            with self.subTest(error=error), self.assertRaises(self.cli.CLIError):
                self.cli.request(credentials, "GET", "/ext/v1/watch")

        # 空白 wrapper 视为「未设置」：走自动探测（无 alipay-bot 时直连），不再报格式错误。
        self.monkeypatch.setenv("MYFUND_WATCH_HTTP_CMD", "   ")
        with self.subTest(wrapper="blank"):
            try:
                self.cli.request(credentials, "GET", "/ext/v1/watch")
            except self.cli.CLIError as exc:
                self.assertNotIn("HTTP_CMD 格式错误", str(exc))

        # 非法引用才会报格式错误。
        self.monkeypatch.setenv("MYFUND_WATCH_HTTP_CMD", "'unclosed")
        with (
            self.subTest(wrapper="unclosed-quote"),
            self.assertRaisesRegex(self.cli.CLIError, "HTTP_CMD 格式错误"),
        ):
            self.cli.request(credentials, "GET", "/ext/v1/watch")


if __name__ == "__main__":
    unittest.main()
