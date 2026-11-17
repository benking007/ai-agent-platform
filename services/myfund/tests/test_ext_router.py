"""Real HTTP/payment/DB integration with generated config and offline SDK/analysis."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from Crypto.PublicKey import RSA
from fastapi.testclient import TestClient

from myfund_legacy.ext_pay import (
    SANDBOX_GATEWAY,
    MySQLOrderRepository,
    base64url_decode,
    base64url_encode,
)

RESOURCE_ID = "/ext/v1/analyze"
QUESTION = "帮我分析一下茅台"
ANALYSIS = {
    "answer": "贵州茅台短线偏强，注意波动风险。",
    "symbol": "600519.SH",
    "name": "贵州茅台",
    "generated_at": "2026-09-22T10:00:00+08:00",
    "disclaimer": "仅供信息参考，不构成投资建议。",
}

INVSTBOT = Path(__file__).resolve().parents[2] / "invstbot"


class ExtRouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if (
            os.environ.get("DB_ENGINE") != "mysql"
            or os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("MYFUND_DB_HOST") not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Use run_tests.sh against local myfund_test_local only")
        from app import config
        from app.db import get_conn

        if (
            config.MYFUND_DB_NAME != "myfund_test_local"
            or config.MYFUND_DB_HOST not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError("Resolved DB configuration is not local test DB")
        cls.get_conn = staticmethod(get_conn)
        with get_conn() as conn:
            if conn.execute("SELECT DATABASE()").fetchone()[0] != "myfund_test_local":
                raise RuntimeError("Unexpected connected DB")
            migration = (
                INVSTBOT
                / "migrations/20260923_ext_pay_order.sql"
            )
            conn.executescript_native(migration.read_text())
            channel_migration = (
                INVSTBOT
                / "migrations/20260923_ext_channel_usage.sql"
            )
            conn.executescript_native(channel_migration.read_text())
            # CREATE IF NOT EXISTS leaves existing test tables unchanged.
            # Check each addition so this suite can run repeatedly on an old DB.
            for table, column, definition in (
                ("user", "account_kind", "VARCHAR(16) NOT NULL DEFAULT 'local'"),
                ("user", "external_id_hash", "CHAR(64) NULL"),
                ("user", "external_id_masked", "VARCHAR(24) NULL"),
                ("user", "last_seen_at", "VARCHAR(32) NULL"),
                ("ext_channel_usage", "user_id", "BIGINT NULL"),
            ):
                exists = conn.execute(
                    "SELECT COUNT(*) FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA = DATABASE() "
                    "AND TABLE_NAME = ? AND COLUMN_NAME = ?",
                    (table, column),
                ).fetchone()[0]
                if not exists:
                    conn.execute(
                        f"ALTER TABLE `{table}` ADD COLUMN `{column}` {definition}"
                    )
            if not conn.execute(
                "SELECT COUNT(*) FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user' "
                "AND INDEX_NAME = 'uk_user_ext_hash'"
            ).fetchone()[0]:
                conn.execute(
                    "ALTER TABLE `user` ADD UNIQUE KEY uk_user_ext_hash (external_id_hash)"
                )
        cls.key = RSA.generate(2048)

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        sandbox_file = Path(directory) / "generated-sandbox.json"
        sandbox_file.write_text(
            json.dumps(
                {
                    "appIds": [
                        {
                            "appId": "router-test-app",
                            "appPrivatePkcsKey": self.key.export_key().decode(),
                            "alipayPublicKey": self.key.public_key()
                            .export_key()
                            .decode(),
                        }
                    ],
                    "sandboxAccounts": {"partner": {"userId": "2088000000000000"}},
                }
            ),
            encoding="utf-8",
        )
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("MYFUND_EXT_PAY_")
        }
        env["MYFUND_EXT_PAY_SANDBOX_FILE"] = str(sandbox_file)
        env["MYFUND_EXT_PAY_MODE"] = "per_call"
        env["MYFUND_EXT_CHANNEL_GUARD"] = "off"
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.sdk = self.enterContext(patch("myfund_legacy.ext_pay.DefaultAlipayClient"))
        self.sdk.return_value.execute.side_effect = self.gateway
        self.analysis = self.enterContext(
            patch("myfund_legacy.ext_router.run_analysis", side_effect=self.generate_analysis)
        )
        # Exercise registration in the real app, without starting lifespan jobs.
        from myfund_legacy.main import app

        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.repo = MySQLOrderRepository()
        self.orders = []
        self.addCleanup(self.clean_orders)
        self.channel_hashes = []
        self.addCleanup(self.clean_channels)
        self.trade_no = "ROUTER_" + uuid.uuid4().hex
        self.verify_response = {}
        self.confirm_code = "10000"
        self.confirm_calls = 0

    def channel_id(self):
        external_id = "/" + base64url_encode(os.urandom(32))
        self.channel_hashes.append(hashlib.sha256(external_id.encode()).hexdigest())
        return external_id

    def clean_channels(self):
        if self.channel_hashes:
            with self.get_conn() as conn:
                for ext_id_hash in self.channel_hashes:
                    conn.execute(
                        "DELETE FROM ext_channel_usage WHERE ext_id_hash = ?",
                        (ext_id_hash,),
                    )
                    conn.execute(
                        "DELETE FROM `user` WHERE external_id_hash = ?",
                        (ext_id_hash,),
                    )

    def clean_orders(self):
        with self.get_conn() as conn:
            for order_no in self.orders:
                conn.execute(
                    "DELETE FROM ext_pay_order WHERE out_trade_no = ?", (order_no,)
                )

    def assert_worker_thread(self):
        # Fail if either blocking SDK work or the analyzer runs on the ASGI loop.
        with self.assertRaises(RuntimeError):
            asyncio.get_running_loop()

    def generate_analysis(self, question, symbol, idempotency_key=None):
        self.assert_worker_thread()
        return dict(ANALYSIS)

    def resource_for(self, body=None):
        from myfund_legacy.ext_billing_port import Sale, canonical_input_json, derived_resource_id

        if body is None:
            body = {"question": QUESTION, "symbol": "600519"}
        return derived_resource_id(
            Sale(
                skill_id="myfund-stock-analysis",
                subject="",
                canonical_input=canonical_input_json(
                    {"question": body["question"], "symbol": body.get("symbol")}
                ),
                amount="0.10",
                goods_name="myfund 股票分析",
            )
        )

    def gateway(self, request):
        self.assert_worker_thread()
        model = request.biz_model
        if type(model).__name__ == "AlipayAipayAgentPaymentVerifyModel":
            self.assertEqual(model.trade_no, self.trade_no)
            self.assertEqual(model.payment_proof, "router-test-proof")
            return json.dumps(self.verify_response)
        self.assertEqual(
            type(model).__name__, "AlipayAipayAgentFulfillmentConfirmModel"
        )
        self.assertEqual(model.trade_no, self.trade_no)
        self.confirm_calls += 1
        return json.dumps({"code": self.confirm_code})

    def proof(self):
        return base64url_encode(
            json.dumps(
                {
                    "protocol": {
                        "trade_no": self.trade_no,
                        "payment_proof": "router-test-proof",
                    }
                }
            )
        )

    def post(self, proof=None, body=None):
        response = self.client.post(
            RESOURCE_ID,
            json={"question": QUESTION, "symbol": "600519"} if body is None else body,
            headers={} if proof is None else {"Payment-Proof": proof},
        )
        if response.status_code == 402:
            self.orders.append(response.json()["out_trade_no"])
        return response

    def bill(self, proof=None, expected_amount="0.10", body=None):
        response = self.post(proof, body)
        self.assertEqual(response.status_code, 402)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Payment-Validation", response.headers)
        bill = json.loads(base64url_decode(response.headers["Payment-Needed"]))
        order_no = bill["protocol"]["out_trade_no"]
        self.assertEqual(
            response.json(), {"code": "Payment-Needed", "out_trade_no": order_no}
        )
        row = self.repo.find_by_out_trade_no(order_no)
        self.assertIsNotNone(row)
        self.assertEqual(Decimal(str(row["amount"])), Decimal(expected_amount))
        self.assertEqual(row["currency"], "CNY")
        self.assertEqual(row["resource_id"], self.resource_for(body))
        self.assertNotEqual(row["resource_id"], RESOURCE_ID)
        self.assertEqual(row["goods_name"], "myfund 股票分析")
        self.assertEqual(row["order_status"], "PENDING_PAYMENT")
        self.assertEqual(row["fulfill_status"], "UNFULFILLED")
        self.assertIsNone(row["service_result"])
        self.assertEqual(bill["protocol"]["amount"], expected_amount)
        for field in ("currency", "resource_id"):
            self.assertEqual(bill["protocol"][field], str(row[field]))
        self.assertEqual(bill["method"]["goods_name"], "myfund 股票分析")
        self.analysis.assert_not_called()
        return order_no

    def verified_bill(self, body=None):
        order_no = self.bill(body=body)
        row = self.repo.find_by_out_trade_no(order_no)
        self.verify_response = {
            "code": "10000",
            "active": True,
            "amount": "0.10",
            "currency": "CNY",
            "out_trade_no": order_no,
            "trade_no": self.trade_no,
            "resource_id": row["resource_id"],
        }
        return order_no

    def assert_success(self, response, order_no, replay=False):
        resource_id = self.repo.find_by_out_trade_no(order_no)["resource_id"]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "resource_id": resource_id,
                "content": ANALYSIS,
                "trade_no": self.trade_no,
                "out_trade_no": order_no,
                "already_fulfilled": replay,
                "fulfillment_confirmed": True,
            },
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Payment-Needed", response.headers)
        self.assertEqual(
            json.loads(base64url_decode(response.headers["Payment-Validation"])),
            {
                "validated": True,
                "resource_id": resource_id,
                "trade_no": self.trade_no,
                "out_trade_no": order_no,
                "fulfillment_confirmed": True,
            },
        )

    def test_default_direct_mode_without_payment_config(self):
        clean = {
            k: v for k, v in os.environ.items() if not k.startswith("MYFUND_EXT_PAY_")
        }
        with patch.dict(os.environ, clean, clear=True):
            response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"resource_id": RESOURCE_ID, "content": ANALYSIS}
        )
        self.assertNotIn("Payment-Needed", response.headers)
        self.analysis.assert_called_once_with(QUESTION, "600519")
        self.sdk.return_value.execute.assert_not_called()

    def test_direct_mode_overrides_configured_payment(self):
        with patch.dict(os.environ, {"MYFUND_EXT_PAY_MODE": "direct"}):
            response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Payment-Needed", response.headers)
        self.analysis.assert_called_once_with(QUESTION, "600519")

    def test_channel_guard_requires_external_id(self):
        external_id = self.channel_id()
        with patch.dict(
            os.environ,
            {
                "MYFUND_EXT_CHANNEL_GUARD": "on",
                "MYFUND_EXT_CHANNEL_DAILY_LIMIT": "50",
                "MYFUND_EXT_PAY_MODE": "direct",
            },
        ):
            for mode in ("direct", "per_call"):
                with (
                    self.subTest(mode=mode),
                    patch.dict(os.environ, {"MYFUND_EXT_PAY_MODE": mode}),
                ):
                    response = self.post()
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json()["code"], "CHANNEL_FORBIDDEN")
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.analysis.assert_not_called()
            self.sdk.return_value.execute.assert_not_called()
            response = self.client.post(
                RESOURCE_ID,
                json={"question": QUESTION, "symbol": "600519"},
                headers={"externalId": external_id},
            )
        self.assertEqual(response.status_code, 200)
        self.analysis.assert_called_once_with(QUESTION, "600519")

    def test_channel_diagnostics_redact_headers_in_all_guard_modes(self):
        valid_id = self.channel_id()
        cases = (
            (None, "absent", False),
            ("", "len=0 head3='' re_ok=False", False),
            ("invalid-channel", "len=15 head3='inv' re_ok=False", False),
            (
                valid_id,
                f"len={len(valid_id)} head3={valid_id[:3]!r} re_ok=True",
                True,
            ),
        )
        for mode in ("off", "on", "observe"):
            for external_id, diag, valid in cases:
                headers = {
                    "Authorization": "Bearer diagnostic-secret",
                    "Cookie": "session=diagnostic-cookie",
                    "X-Diagnostic-Test": "private-header-value",
                }
                if external_id is not None:
                    headers["ExTeRnAlId"] = external_id
                with (
                    self.subTest(mode=mode, diag=diag),
                    patch.dict(
                        os.environ,
                        {
                            "MYFUND_EXT_CHANNEL_GUARD": mode,
                            "MYFUND_EXT_CHANNEL_DAILY_LIMIT": "50",
                            "MYFUND_EXT_PAY_MODE": "direct",
                        },
                    ),
                    self.assertLogs("myfund_legacy.ext_router", level="WARNING") as logs,
                ):
                    response = self.client.post(
                        RESOURCE_ID, json={"question": QUESTION}, headers=headers
                    )
                self.assertEqual(
                    response.status_code, 200 if mode == "off" or valid else 403
                )
                names = "|".join(sorted(response.request.headers))
                self.assertEqual(
                    logs.records[0].getMessage(),
                    f"ext channel diag: names={names} externalId={diag}",
                )
                self.assertEqual(logs.records[0].levelname, "WARNING")
                output = " ".join(logs.output)
                for name, value in headers.items():
                    if name != "ExTeRnAlId" or len(value) > 3:
                        self.assertNotIn(value, output)

    def test_channel_user_created_reused_and_usage_linked(self):
        external_id = self.channel_id()
        ext_id_hash = hashlib.sha256(external_id.encode()).hexdigest()
        masked_id = external_id[:6] + "***"
        timezone = ZoneInfo("Asia/Shanghai")
        before = datetime.now(timezone).strftime("%Y-%m-%d %H:%M:%S")
        with patch.dict(
            os.environ,
            {
                "MYFUND_EXT_CHANNEL_GUARD": "on",
                "MYFUND_EXT_CHANNEL_DAILY_LIMIT": "50",
                "MYFUND_EXT_PAY_MODE": "direct",
            },
        ):
            with self.get_conn() as conn:
                self.assertEqual(
                    conn.execute(
                        "SELECT COUNT(*) FROM `user` WHERE external_id_hash = ?",
                        (ext_id_hash,),
                    ).fetchone()[0],
                    0,
                )
            user_id = None
            for attempt in (1, 2):
                with self.subTest(attempt=attempt):
                    with self.assertLogs("myfund_legacy.ext_router", level="INFO") as logs:
                        response = self.client.post(
                            RESOURCE_ID,
                            json={"question": QUESTION},
                            headers={"externalId": external_id},
                        )
                    self.assertEqual(response.status_code, 200)
                    with self.get_conn() as conn:
                        rows = conn.execute(
                            "SELECT * FROM `user` WHERE external_id_hash = ?",
                            (ext_id_hash,),
                        ).fetchall()
                        self.assertEqual(len(rows), 1)
                        user = rows[0]
                        if user_id is None:
                            user_id = user["id"]
                        self.assertEqual(user["id"], user_id)
                        self.assertEqual(
                            user["username"], "skillpay-" + ext_id_hash[:20]
                        )
                        self.assertEqual(user["role"], "user")
                        self.assertEqual(user["account_kind"], "skillpay")
                        self.assertEqual(user["password_hash"], "!no-password!")
                        self.assertEqual(user["external_id_hash"], ext_id_hash)
                        self.assertEqual(user["external_id_masked"], masked_id)
                        self.assertEqual(
                            user["display_name"], "SkillPay 用户 " + masked_id
                        )
                        self.assertGreaterEqual(user["last_seen_at"], before)
                        self.assertLessEqual(
                            user["last_seen_at"],
                            datetime.now(timezone).strftime("%Y-%m-%d %H:%M:%S"),
                        )
                        usage = conn.execute(
                            "SELECT cnt, user_id FROM ext_channel_usage "
                            "WHERE ext_id_hash = ? AND usage_date = ?",
                            (ext_id_hash, datetime.now(timezone).date()),
                        ).fetchone()
                        self.assertEqual(usage["cnt"], attempt)
                        self.assertEqual(usage["user_id"], user_id)
                        if attempt == 1:
                            conn.execute(
                                "UPDATE `user` SET last_seen_at = ? WHERE id = ?",
                                ("2000-01-01 00:00:00", user_id),
                            )
                            # Existing usage rows must acquire the association too.
                            conn.execute(
                                "UPDATE ext_channel_usage SET user_id = NULL "
                                "WHERE ext_id_hash = ?",
                                (ext_id_hash,),
                            )
                    self.assertIn(f"user_id={user_id}", " ".join(logs.output))
                    self.assertNotIn(external_id, " ".join(logs.output))

    def test_channel_user_database_failure_fails_open(self):
        external_id = self.channel_id()
        with (
            patch.dict(
                os.environ,
                {"MYFUND_EXT_CHANNEL_GUARD": "on", "MYFUND_EXT_PAY_MODE": "direct"},
            ),
            patch("myfund_legacy.ext_router.get_conn", side_effect=RuntimeError(external_id)),
            self.assertLogs("myfund_legacy.ext_router", level="WARNING") as logs,
        ):
            response = self.client.post(
                RESOURCE_ID,
                json={"question": QUESTION},
                headers={"externalId": external_id},
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(external_id, " ".join(logs.output))
        self.analysis.assert_called_once()

    def test_channel_usage_database_failure_fails_open(self):
        external_id = self.channel_id()
        with (
            patch.dict(
                os.environ,
                {"MYFUND_EXT_CHANNEL_GUARD": "on", "MYFUND_EXT_PAY_MODE": "direct"},
            ),
            patch(
                "myfund_legacy.ext_router.get_conn",
                side_effect=[self.get_conn(), RuntimeError(external_id)],
            ),
            self.assertLogs("myfund_legacy.ext_router", level="WARNING") as logs,
        ):
            response = self.client.post(
                RESOURCE_ID,
                json={"question": QUESTION},
                headers={"externalId": external_id},
            )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(external_id, " ".join(logs.output))
        self.analysis.assert_called_once()

    def test_channel_daily_limit_enforced(self):
        external_id = self.channel_id()
        other_external_id = self.channel_id()
        with patch.dict(
            os.environ,
            {
                "MYFUND_EXT_CHANNEL_GUARD": "on",
                "MYFUND_EXT_CHANNEL_DAILY_LIMIT": "3",
                "MYFUND_EXT_PAY_MODE": "direct",
            },
        ):
            for attempt in range(3):
                with self.subTest(attempt=attempt + 1):
                    response = self.client.post(
                        RESOURCE_ID,
                        json={"question": QUESTION},
                        headers={"externalId": external_id},
                    )
                    self.assertEqual(response.status_code, 200)
            response = self.client.post(
                RESOURCE_ID,
                json={"question": QUESTION},
                headers={"externalId": external_id},
            )
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.json()["code"], "CHANNEL_DAILY_LIMIT")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(self.analysis.call_count, 3)
            response = self.client.post(
                RESOURCE_ID,
                json={"question": QUESTION},
                headers={"externalId": other_external_id},
            )
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.analysis.call_count, 4)

    def test_trailing_slash_post_same_contract(self):
        with patch.dict(os.environ, {"MYFUND_EXT_PAY_MODE": "direct"}):
            response = self.client.post(
                "/ext/v1/analyze/",
                json={"question": QUESTION, "symbol": "600519"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"resource_id": RESOURCE_ID, "content": ANALYSIS}
        )
        self.analysis.assert_called_once_with(QUESTION, "600519")

    def test_get_returns_method_hint_not_html(self):
        for path in (
            "/ext/v1/analyze",
            "/ext/v1/analyze/",
            "/ext/v1/analyze/600570",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 405)
                self.assertEqual(response.headers["Allow"], "POST")
                self.assertIn("POST /ext/v1/analyze", response.json()["detail"])
                self.assertEqual(response.headers["content-type"], "application/json")

    def test_missing_proof_creates_order_and_payment_needed(self):
        self.bill()
        self.sdk.return_value.execute.assert_not_called()
        sdk_config = self.sdk.call_args.kwargs["alipay_client_config"]
        self.assertEqual(sdk_config.server_url, SANDBOX_GATEWAY)
        self.assertEqual(sdk_config.app_id, "router-test-app")

    def test_configured_analyze_amount_in_payment_needed(self):
        with patch.dict(os.environ, {"MYFUND_EXT_PAY_ANALYZE_AMOUNT": "0.01"}):
            self.bill(expected_amount="0.01")
        self.sdk.return_value.execute.assert_not_called()

    def test_malformed_proof_returns_402(self):
        self.bill("invalid-proof!")
        self.sdk.return_value.execute.assert_not_called()

    def test_sdk_rejected_proof_returns_402(self):
        self.verified_bill()
        self.verify_response["active"] = False
        self.bill(self.proof())
        self.assertEqual(self.confirm_calls, 0)

    def test_paid_analysis_and_same_order_replay_generate_once(self):
        order_no = self.verified_bill()
        self.assert_success(self.post(self.proof()), order_no)
        self.assert_success(self.post(self.proof()), order_no, replay=True)
        # 同一张证明不能换一份输入重放第一次的分析结果。
        changed = self.post(
            self.proof(), {"question": "分析平安银行", "symbol": "000001"}
        )
        self.assertEqual(changed.status_code, 402)
        self.assertNotIn("content", changed.json())
        self.analysis.assert_called_once_with(
            QUESTION, "600519", idempotency_key=order_no
        )
        self.assertEqual(self.confirm_calls, 1)
        row = self.repo.find_by_out_trade_no(order_no)
        self.assertEqual(row["order_status"], "PAID")
        self.assertEqual(row["fulfill_status"], "FULFILLED")
        self.assertEqual(json.loads(row["service_result"]), ANALYSIS)

    def test_optional_symbol_omitted_or_null(self):
        for body in ({"question": QUESTION}, {"question": QUESTION, "symbol": None}):
            with self.subTest(body=body):
                self.analysis.reset_mock()
                self.trade_no = "ROUTER_" + uuid.uuid4().hex
                order_no = self.verified_bill(body)
                self.assert_success(self.post(self.proof(), body), order_no)
                self.analysis.assert_called_once_with(
                    QUESTION, None, idempotency_key=order_no
                )

    def test_confirmation_failure_retries_saved_analysis(self):
        order_no = self.verified_bill()
        self.confirm_code = "40004"
        response = self.post(self.proof())
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("Payment-Validation", response.headers)
        self.assertNotIn("content", response.json())
        self.assertEqual(
            self.repo.find_by_out_trade_no(order_no)["fulfill_status"],
            "PENDING_CONFIRM",
        )
        self.confirm_code = "10000"
        self.assert_success(self.post(self.proof()), order_no)
        self.analysis.assert_called_once_with(
            QUESTION, "600519", idempotency_key=order_no
        )

    def test_analysis_exception_is_sanitized(self):
        self.verified_bill()
        self.analysis.side_effect = RuntimeError("test-sensitive-detail")
        response = self.post(self.proof())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"code": "PAYMENT_SERVICE_UNAVAILABLE"})
        self.assertNotIn("Payment-Validation", response.headers)
        self.assertNotIn("test-sensitive-detail", response.text)
        self.assertEqual(self.confirm_calls, 0)

    def test_invalid_request_body_is_rejected_before_billing(self):
        with patch("myfund_legacy.ext_pay.MySQLOrderRepository.create_pending") as create:
            for body in ({}, {"question": None}, {"question": "分析", "symbol": []}):
                with self.subTest(body=body):
                    self.assertEqual(self.post(body=body).status_code, 422)
            create.assert_not_called()
        self.analysis.assert_not_called()
        self.sdk.return_value.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
