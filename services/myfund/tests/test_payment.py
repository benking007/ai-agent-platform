"""Payment contract and transaction regressions; run only via run_tests.sh."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app import config, payment
from app.db import get_conn, init_db
from app.main import app
from app.schema_sqlite import SCHEMA


class PaymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if config.DB_ENGINE != "mysql" or config.MYFUND_DB_NAME != "myfund_test_local":
            raise RuntimeError("Run via run_tests.sh against myfund_test_local only")
        init_db()

    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "MYFUND_PAY_TOKEN": "payment-test-secret",
                "MYFUND_PAY_POINTS_PER_YUAN": "200",
                "MYFUND_PAY_MONEY_UNIT": "yuan",
                "MYFUND_PAY_GATEWAY_PROBE": "pay.1234500000.cn",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        with get_conn() as conn:
            self.user_id = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                ("payment_" + uuid.uuid4().hex,),
            ).lastrowid
        self.ref = "pay_" + uuid.uuid4().hex

    def payload(self, **changes):
        payload = {
            "money": "50",
            "title": "充值点数",
            "ordernum": self.ref,
            "ex": str(self.user_id),
            **changes,
        }
        # Independent provider-side oracle, deliberately not verify_signature.
        raw = "payment-test-secret" + payload["money"] + payload["title"]
        raw += payload["ordernum"] + payload["ex"]
        payload["sign"] = hashlib.md5(
            raw.encode("utf-8", "surrogateescape")
        ).hexdigest()
        return payload

    def post(self, payload=None):
        return self.client.post("/api/pay/callback", data=payload or self.payload())

    def assert_text(self, response, text=payment.SUCCESS, status=200):
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.content, text.encode("utf-8"))
        self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")

    def order(self):
        with get_conn() as conn:
            return conn.execute(
                "SELECT * FROM payment_order WHERE ordernum = ?", (self.ref,)
            ).fetchone()

    def account(self, user_id=None):
        with get_conn() as conn:
            row = conn.execute(
                "SELECT balance, total_granted FROM user_point_account WHERE user_id = ?",
                (user_id or self.user_id,),
            ).fetchone()
            return tuple(row) if row else (0, 0)

    def ledger_count(self):
        with get_conn() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM user_point_transaction WHERE ref_id = ?",
                (self.ref,),
            ).fetchone()[0]

    def test_credit(self):
        self.assert_text(self.post())
        self.assertEqual(self.account(), (10000, 10000))
        order = self.order()
        self.assertEqual(order["status"], "credited")
        self.assertEqual(order["money_raw"], "50")
        self.assertEqual(float(order["money_yuan"]), 50)
        self.assertEqual(order["points"], 10000)
        self.assertEqual(order["user_id"], self.user_id)
        self.assertEqual(self.ledger_count(), 1)
        self.assertTrue(order["created_at"] and order["updated_at"])

    def test_credit_replays_pending_aux_charge(self):
        from app.pending_charges import KIND_AUX, record_pending_charge

        record_pending_charge(
            ref_id="pay-replay-aux",
            user_id=self.user_id,
            kind=KIND_AUX,
            payload={
                "user_id": self.user_id,
                "result": {
                    "ok": True,
                    "answer": "摘要",
                    "model": "flash",
                    "usage": {"input_tokens": 1000, "output_tokens": 1000},
                },
                "prompt": "p",
                "ref_id": "pay-replay-aux",
            },
        )
        self.assert_text(self.post())
        with get_conn() as conn:
            consumed = conn.execute(
                "SELECT COUNT(*) FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'consume' AND ref_id = ?",
                (self.user_id, "pay-replay-aux"),
            ).fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM pending_point_charge WHERE ref_id = ?",
                ("pay-replay-aux",),
            ).fetchone()[0]
        self.assertEqual(consumed, 1)
        self.assertEqual(pending, 0)

    def set_username(self, username):
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET username = ? WHERE id = ?",
                (username, self.user_id),
            )

    def assert_user_credit(self):
        self.assertEqual(self.order()["status"], "credited")
        self.assertEqual(self.order()["user_id"], self.user_id)
        self.assertEqual(self.account(), (10000, 10000))
        self.assertEqual(self.ledger_count(), 1)

    def test_english_username_credit(self):
        self.set_username("benking")
        self.assert_text(self.post(self.payload(ex="benking")))
        self.assert_user_credit()

    def test_chinese_username_utf8_credit(self):
        self.set_username("充值用户")
        self.assert_text(self.post(self.payload(ex="充值用户")))
        self.assert_user_credit()

    def test_username_length_boundary(self):
        username = "中" * 191
        self.set_username(username)
        self.assert_text(self.post(self.payload(ex=username)))
        self.assert_user_credit()

    def test_numeric_id_precedes_same_named_username(self):
        with get_conn() as conn:
            second = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                (str(self.user_id),),
            ).lastrowid
        self.assert_text(self.post())
        self.assert_user_credit()
        self.assertEqual(self.account(second), (0, 0))

    def test_numeric_ref_never_falls_back_to_username(self):
        for ex in (
            str(payment.MAX_BIGINT),
            "0",
            str(payment.MAX_BIGINT + 1),
            "0" * 19 + str(self.user_id),
        ):
            with self.subTest(ex=ex):
                self.set_username(ex)
                self.assert_text(self.post(self.payload(ex=ex)))
                self.assertEqual(self.order()["status"], "unknown_user")
                self.assertIsNone(self.order()["user_id"])
                self.assertEqual(self.account(), (0, 0))
                self.assertEqual(self.ledger_count(), 0)

    def test_ex_must_not_be_normalized_before_signature(self):
        payload = self.payload(ex=f"{self.user_id:019d}")
        payload["ex"] = str(self.user_id)
        self.assert_text(self.post(payload), payment.SIGN_FAILED)
        self.assertEqual(self.ledger_count(), 0)
        self.assert_text(self.post(self.payload(ex=f"{self.user_id:019d}")))
        self.assert_user_credit()

    def test_duplicate(self):
        self.assert_text(self.post())
        self.assert_text(self.post())
        self.assertEqual(self.account(), (10000, 10000))
        self.assertEqual(self.ledger_count(), 1)
        self.assertEqual(self.order()["status"], "duplicate")

    def test_cross_user_duplicate_preserves_original_payment(self):
        self.assert_text(self.post())
        with get_conn() as conn:
            second = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                ("payment_" + uuid.uuid4().hex,),
            ).lastrowid
        self.assert_text(self.post(self.payload(ex=str(second), money="99")))
        self.assertEqual(self.account(second), (0, 0))
        self.assertEqual(self.order()["user_id"], self.user_id)
        self.assertEqual(self.order()["money_raw"], "50")
        self.assertEqual(self.ledger_count(), 1)

    def test_concurrent_duplicate(self):
        barrier = threading.Barrier(6)
        payload = self.payload()

        # No lifespan: production scheduler/startup is unrelated to callback races.
        def call_without_lifespan(_):
            client = TestClient(app)
            try:
                barrier.wait(timeout=15)
                return client.post("/api/pay/callback", data=payload)
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(call_without_lifespan, range(6)))
        for response in responses:
            self.assert_text(response)
        self.assertEqual(self.ledger_count(), 1)
        self.assertEqual(self.account(), (10000, 10000))
        self.assertEqual(self.order()["status"], "duplicate")

    def test_concurrent_cross_user_order(self):
        with get_conn() as conn:
            second = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, 'unused')",
                ("payment_" + uuid.uuid4().hex,),
            ).lastrowid
        barrier = threading.Barrier(2)

        def call(user_id):
            client = TestClient(app)
            try:
                barrier.wait(timeout=15)
                return client.post(
                    "/api/pay/callback", data=self.payload(ex=str(user_id))
                )
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(call, (self.user_id, second)))
        for response in responses:
            self.assert_text(response)
        self.assertEqual(self.ledger_count(), 1)
        self.assertEqual(self.account()[0] + self.account(second)[0], 10000)
        self.assertEqual(self.order()["status"], "duplicate")

    def test_concurrent_distinct_orders_same_account(self):
        barrier = threading.Barrier(4)

        def call(index):
            client = TestClient(app)
            try:
                barrier.wait(timeout=15)
                return client.post(
                    "/api/pay/callback",
                    data=self.payload(ordernum=f"{self.ref}_{index}"),
                )
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(call, range(4)))
        for response in responses:
            self.assert_text(response)
        self.assertEqual(self.account(), (40000, 40000))

    def test_money_must_not_be_normalized_before_signature(self):
        payload = self.payload(money="050")
        payload["money"] = "50"
        self.assert_text(self.post(payload), payment.SIGN_FAILED)
        self.assertEqual(self.ledger_count(), 0)

    def test_wrong_and_missing_sign(self):
        for sign in ("incorrect", None, "签名", "A" * 32):
            with self.subTest(sign=sign):
                payload = self.payload()
                if sign is None:
                    del payload["sign"]
                else:
                    payload["sign"] = sign
                self.assert_text(self.post(payload), payment.SIGN_FAILED)
                self.assertEqual(self.order()["status"], "sign_failed")
        self.assertEqual(self.account(), (0, 0))
        self.assertEqual(self.ledger_count(), 0)

    def test_token_missing_and_empty(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                os.environ.pop("MYFUND_PAY_TOKEN", None)
                if not missing:
                    os.environ["MYFUND_PAY_TOKEN"] = ""
                payload = self.payload()
                payload["sign"] = hashlib.md5(
                    "".join(payload[k] for k in payment.FIELDS).encode()
                ).hexdigest()
                with self.assertLogs("app.payment", level="WARNING") as logs:
                    self.assert_text(self.post(payload), payment.SIGN_FAILED)
                self.assertIn("MYFUND_PAY_TOKEN missing or empty", logs.output[0])
        self.assertEqual(self.account(), (0, 0))

    def test_invalid_amount(self):
        for money in ("0", "-50", "abc", "0.99", "", "1e99999", "99999999999999999999"):
            with self.subTest(money=money):
                self.assert_text(self.post(self.payload(money=money)))
                self.assertEqual(self.order()["status"], "invalid_amount")
                self.assertEqual(self.account(), (0, 0))
                self.assertEqual(self.ledger_count(), 0)

    def test_unknown_user(self):
        for ex in (
            "9223372036854775807",
            "abc",
            "用户",
            "１",
            "0",
            "9" * 100,
            "",
            "x" * 192,
            "中" * 192,
            "x" * 1000,
            "bad\x00name",
            "bad\nname",
            "bad\x7fname",
            "bad\x85name",
        ):
            with self.subTest(ex=ex), self.assertLogs("app.payment", level="WARNING"):
                self.assert_text(self.post(self.payload(ex=ex)))
                self.assertEqual(self.order()["status"], "unknown_user")
                self.assertIsNone(self.order()["user_id"])
        self.assertEqual(self.ledger_count(), 0)
        self.assertEqual(self.account(), (0, 0))

    def test_control_character_username_is_rejected_even_if_present(self):
        for ex in ("bad\x00name", "bad\nname", "bad\x7fname", "bad\x85name"):
            with self.subTest(ex=ex):
                self.set_username(ex)
                self.assert_text(self.post(self.payload(ex=ex)))
                self.assertEqual(self.order()["status"], "unknown_user")
                self.assertIsNone(self.order()["user_id"])
                self.assertEqual(self.account(), (0, 0))
                self.assertEqual(self.ledger_count(), 0)

    def test_fen_formula(self):
        os.environ["MYFUND_PAY_MONEY_UNIT"] = "fen"
        self.assert_text(self.post(self.payload(money="5000")))
        self.assertEqual(float(self.order()["money_yuan"]), 50)
        self.assertEqual(self.account(), (10000, 10000))

    def test_fen_ten_yuan(self):
        os.environ["MYFUND_PAY_MONEY_UNIT"] = "fen"
        self.assert_text(self.post(self.payload(money="1000")))
        self.assertEqual(self.account(), (2000, 2000))

    def test_custom_rate(self):
        os.environ["MYFUND_PAY_POINTS_PER_YUAN"] = "40"
        self.assert_text(self.post())
        self.assertEqual(self.account(), (2000, 2000))

    def test_php_intval_and_original_signature(self):
        payload = self.payload(money="  +050.99suffix")
        self.assert_text(self.post(payload))
        self.assertEqual(self.account(), (10000, 10000))
        self.assertEqual(self.order()["money_raw"], "  +050.99suffix")

    def test_signature_order_sensitive(self):
        payload = self.payload()
        raw = "payment-test-secret" + payload["title"] + payload["money"]
        raw += payload["ordernum"] + payload["ex"]
        payload["sign"] = hashlib.md5(raw.encode()).hexdigest()
        self.assert_text(self.post(payload), payment.SIGN_FAILED)
        self.assertEqual(self.ledger_count(), 0)

    def test_probe_and_override(self):
        self.assert_text(self.client.get("/api/pay/callback"), "pay.1234500000.cn")
        os.environ["MYFUND_PAY_GATEWAY_PROBE"] = "custom.gateway"
        self.assert_text(self.client.get("/api/pay/callback"), "custom.gateway")

    def test_maintenance_allows_callback(self):
        with patch("app.main.is_maintenance_mode", return_value=True):
            self.assert_text(self.post())
            self.assert_text(self.client.get("/api/pay/callback"), "pay.1234500000.cn")

    def test_failed_signature_cannot_poison_order(self):
        payload = self.payload()
        payload["sign"] = "bad"
        self.assert_text(self.post(payload), payment.SIGN_FAILED)
        self.assert_text(self.post())
        self.assertEqual(self.order()["status"], "credited")
        payload["money"] = "999"
        self.assert_text(self.post(payload), payment.SIGN_FAILED)
        self.assertEqual(self.order()["status"], "credited")
        self.assertEqual(self.order()["money_raw"], "50")
        self.assertEqual(self.account(), (10000, 10000))

    def test_gbk_bytes_sign_before_user_decode(self):
        self.set_username("充值用户GBK")
        raw_ex = "充值用户GBK".encode("gbk")
        payload = self.payload(ex=raw_ex.decode("utf-8", "surrogateescape"))
        wire = {**payload, "ex": raw_ex}
        response = self.client.post(
            "/api/pay/callback",
            content=urlencode(wire),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assert_text(response)
        self.assert_user_credit()
        stored = json.loads(self.order()["raw_payload"])
        self.assertEqual(stored["ex"].encode("utf-8", "surrogateescape"), raw_ex)

    def test_gbk_ex_signature_rejects_utf8_reencoding(self):
        username = "中文签名用户"
        self.set_username(username)
        payload = self.payload(ex=username)  # Incorrectly signed as UTF-8.
        response = self.client.post(
            "/api/pay/callback",
            content=urlencode({**payload, "ex": username.encode("gbk")}),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assert_text(response, payment.SIGN_FAILED)
        self.assertEqual(self.order()["status"], "sign_failed")
        self.assertEqual(self.account(), (0, 0))
        self.assertEqual(self.ledger_count(), 0)

    def test_undecodable_ex_is_unknown_user(self):
        raw_ex = b"\xff"
        payload = self.payload(ex=raw_ex.decode("utf-8", "surrogateescape"))
        response = self.client.post(
            "/api/pay/callback",
            content=urlencode({**payload, "ex": raw_ex}),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assert_text(response)
        self.assertEqual(self.order()["status"], "unknown_user")
        self.assertIsNone(self.order()["user_id"])
        self.assertEqual(self.account(), (0, 0))
        self.assertEqual(self.ledger_count(), 0)

    def test_user_lookup_failure_is_unknown_user(self):
        @contextmanager
        def failing_lookup():
            with get_conn() as conn:

                def execute(sql, params=()):
                    if sql.startswith("SELECT id FROM user WHERE"):
                        raise RuntimeError("lookup failed")
                    return conn.execute(sql, params)

                yield Mock(execute=execute)

        with patch("app.payment.get_conn", failing_lookup):
            self.assert_text(self.post(self.payload(ex="lookup_user")))
        self.assertEqual(self.order()["status"], "unknown_user")
        self.assertIsNone(self.order()["user_id"])
        self.assertEqual(self.account(), (0, 0))
        self.assertEqual(self.ledger_count(), 0)

    def test_logs_and_payload_do_not_include_token(self):
        payload = {**self.payload(), "token": "never-persist-me"}
        with self.assertLogs("app.payment", level="INFO") as logs:
            self.assert_text(self.post(payload))
        self.assertEqual(len(logs.records), 1)
        event = json.loads(logs.records[0].message)
        self.assertEqual(
            (event["ordernum"], event["money_raw"], event["status"]),
            (self.ref, "50", "credited"),
        )
        for text in (logs.output[0], self.order()["raw_payload"]):
            self.assertNotIn("payment-test-secret", text)
            self.assertNotIn("never-persist-me", text)

    def test_malformed_requests(self):
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        responses = [
            self.client.post("/api/pay/callback", json=self.payload()),
            self.client.post(
                "/api/pay/callback", content=b"x" * 17000, headers=headers
            ),
            self.client.post(
                "/api/pay/callback",
                content=urlencode(self.payload()) + "&money=1",
                headers=headers,
            ),
        ]
        for response in responses:
            self.assert_text(response, payment.SIGN_FAILED)
        self.assertEqual(self.ledger_count(), 0)

    def test_invalid_order_references(self):
        for ref in ("", " ", "x" * 192, "ref "):
            with self.subTest(ref=ref):
                self.assert_text(
                    self.post(self.payload(ordernum=ref)),
                    "处理失败，请重试",
                    503,
                )
        self.assertEqual(self.account(), (0, 0))
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT status FROM payment_order WHERE status = 'invalid_payload'"
            ).fetchall()
        self.assertGreaterEqual(len(rows), 4)

    def test_invalid_configuration_retries(self):
        for key, value in (
            ("MYFUND_PAY_MONEY_UNIT", "bad"),
            ("MYFUND_PAY_POINTS_PER_YUAN", "0"),
        ):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}):
                self.assert_text(self.post(), "处理失败，请重试", 503)
                self.assertIsNone(self.order())
        self.assertEqual(self.ledger_count(), 0)

    def test_db_failure_still_returns_signature_failure(self):
        payload = self.payload()
        payload["sign"] = "bad"
        with patch(
            "app.payment.get_conn", side_effect=RuntimeError("database offline")
        ):
            self.assert_text(self.post(payload), payment.SIGN_FAILED)

    def test_deadlock_is_retried_then_credited(self):
        real_get_conn = get_conn
        calls = {"n": 0}

        @contextmanager
        def flaky_conn():
            calls["n"] += 1
            if calls["n"] < 3:
                raise sqlite3.OperationalError(
                    1213, "Deadlock found when trying to get lock"
                )
            with real_get_conn() as conn:
                yield conn

        with patch("app.payment.get_conn", flaky_conn):
            self.assert_text(self.post())
        self.assertEqual(calls["n"], 3)
        self.assertEqual(self.account(), (10000, 10000))
        self.assertEqual(self.order()["status"], "credited")

    def test_atomic_rollback_then_retry(self):
        real_get_conn = get_conn

        class FailingConnection:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, sql, params=()):
                if sql.startswith("UPDATE payment_order SET user_id"):
                    raise RuntimeError("failure after ledger and balance writes")
                return self.conn.execute(sql, params)

        @contextmanager
        def failing_conn():
            with real_get_conn() as conn:
                yield FailingConnection(conn)

        with patch("app.payment.get_conn", failing_conn):
            self.assert_text(self.post(), "处理失败，请重试", 503)
        self.assertEqual(self.ledger_count(), 0)
        self.assertEqual(self.account(), (0, 0))
        self.assertIsNone(self.order())
        self.assert_text(self.post())
        self.assertEqual(self.account(), (10000, 10000))

    def test_existing_grant_unique_key(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user_point_account (user_id, balance, total_granted) "
                "VALUES (?, 10000, 10000)",
                (self.user_id,),
            )
            conn.execute(
                "INSERT INTO user_point_transaction (user_id, delta, type, points, ref_id) "
                "VALUES (?, 10000, 'grant', 10000, ?)",
                (self.user_id, self.ref),
            )
        self.assert_text(self.post())
        self.assertEqual(self.account(), (10000, 10000))
        self.assertEqual(self.order()["status"], "duplicate")
        self.assertEqual(self.ledger_count(), 1)

    def test_account_overflow_rolls_back(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user_point_account (user_id, balance, total_granted) "
                "VALUES (?, ?, ?)",
                (self.user_id, payment.MAX_BIGINT, payment.MAX_BIGINT),
            )
        self.assert_text(self.post(), "处理失败，请重试", 503)
        self.assertEqual(self.ledger_count(), 0)
        self.assertIsNone(self.order())

    def test_sqlite_ddl_and_transaction(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        conn.executescript(SCHEMA)  # Idempotent DDL, no persistent SQLite database.
        conn.execute(
            "INSERT INTO user (id, username, password_hash) VALUES (?, 'sqlite', 'x')",
            (self.user_id,),
        )
        conn.commit()
        with patch("app.payment.get_conn", return_value=conn):
            self.assertEqual(
                payment._persist(self.payload(), True), ("credited", self.user_id)
            )
            self.assertEqual(payment._persist(self.payload(), True), ("duplicate", None))
        self.assertEqual(
            tuple(
                conn.execute(
                    "SELECT balance, total_granted FROM user_point_account"
                ).fetchone()
            ),
            (10000, 10000),
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM payment_order").fetchone()[0], 1
        )


class PaymentConversionTests(unittest.TestCase):
    def test_php_numeric_prefix(self):
        cases = {
            "abc": 0,
            "0x10": 0,
            "12.99": 12,
            "-12.99": -12,
            "5e1": 50,
            "12junk": 12,
            "+5": 5,
            "0.99": 0,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(payment.php_intval(raw), expected)

    def test_fen_fractional_yuan(self):
        yuan, points = payment.convert_money("101.99", "fen", 200)
        self.assertEqual(str(yuan), "1.01")
        self.assertEqual(points, 202)
