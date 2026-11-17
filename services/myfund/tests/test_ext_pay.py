"""Offline Alipay mocks plus real, local-only MySQL transaction tests.

Run with ./run_tests.sh tests/test_ext_pay.py. No sandbox file or real SDK
network call is permitted. The DB gate runs before opening any connection.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pkcs1_15
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from myfund_legacy.ext_pay import (
    SANDBOX_GATEWAY,
    ExtPay,
    MySQLOrderRepository,
    PaymentConfig,
    PaymentConfigError,
    PaymentRejected,
    base64url_decode,
    base64url_encode,
    get_ext_pay,
    normalize_amount,
    parse_payment_proof,
)

INVSTBOT = Path(__file__).resolve().parents[2] / "invstbot"


def encoded(value):
    return base64url_encode(json.dumps(value))


def proof(trade="TRADE_test", session=None):
    value = {"protocol": {"trade_no": trade, "payment_proof": "test-only-proof"}}
    if session is not None:
        value["method"] = {"client_session": session}
    return encoded(value)


class CryptoFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = RSA.generate(2048)
        cls.config = PaymentConfig(
            app_id="test-app",
            private_key=base64.b64encode(
                cls.key.export_key(format="DER", pkcs=1)
            ).decode(),
            alipay_public_key=cls.key.public_key().export_key().decode(),
            seller_id="2088000000000000",
            service_id="test-production-service",
        )


class ProtocolTests(CryptoFixture):
    def setUp(self):
        self.repository = Mock()
        self.client = Mock()
        self.pay = ExtPay(self.config, self.repository, self.client)

    def test_bill_fields_signature_and_persistence(self):
        bill = self.pay.build_payment_needed(
            "ORDER_test", "0.1", "/ext/report?a=中&b=2", "报告 & AI"
        )
        self.assertEqual(set(bill), {"protocol", "method"})
        self.assertEqual(
            set(bill["protocol"]),
            {
                "out_trade_no",
                "amount",
                "currency",
                "resource_id",
                "pay_before",
                "seller_signature",
                "seller_sign_type",
                "seller_unique_id",
            },
        )
        self.assertEqual(
            set(bill["method"]),
            {
                "seller_name",
                "seller_id",
                "seller_app_id",
                "goods_name",
                "seller_unique_id_key",
                "service_id",
            },
        )
        p, m = bill["protocol"], bill["method"]
        self.assertEqual(p["amount"], "0.10")
        self.assertEqual(p["currency"], "CNY")
        self.assertEqual(p["seller_sign_type"], "RSA2")
        self.assertEqual(p["seller_unique_id"], m["seller_id"])
        self.assertEqual(m["seller_unique_id_key"], "seller_id")
        self.assertEqual(m["seller_app_id"], self.config.app_id)
        self.assertGreater(
            datetime.fromisoformat(p["pay_before"]), datetime.now(timezone.utc)
        )
        # Independent canonical order, not the implementation's SIGN_FIELDS.
        message = (
            f"amount=0.10&currency=CNY&goods_name=报告 & AI&out_trade_no=ORDER_test"
            f"&pay_before={p['pay_before']}&resource_id=/ext/report?a=中&b=2"
            f"&seller_id={m['seller_id']}&service_id={m['service_id']}"
        )
        pkcs1_15.new(self.key.public_key()).verify(
            SHA256.new(message.encode()), base64.b64decode(p["seller_signature"])
        )
        with self.assertRaises(ValueError):
            pkcs1_15.new(self.key.public_key()).verify(
                SHA256.new(message.replace("amount=0.10", "amount=0.20").encode()),
                base64.b64decode(p["seller_signature"]),
            )
        self.repository.create_pending.assert_called_once()
        self.assertEqual(
            self.repository.create_pending.call_args.args[0]["pay_before"],
            p["pay_before"],
        )

    def test_no_bill_on_persistence_failure(self):
        self.repository.create_pending.side_effect = RuntimeError("db unavailable")
        with self.assertRaises(RuntimeError):
            self.pay.build_payment_needed("ORDER_test", "1.00", "/r", "report")

    def test_base64url_roundtrip_and_padding(self):
        for text in ("中文", "x", "xy", "xyz"):
            raw = base64url_encode(text)
            self.assertEqual(base64url_decode(raw), text)
            self.assertEqual(base64url_decode(raw + "=" * (-len(raw) % 4)), text)
        for text in ("", "a", "a+b/", "YQ=", "YQ====", "Y Q=="):
            with self.subTest(text=text), self.assertRaises(ValueError):
                base64url_decode(text)

    def test_proof_optional_session_and_malformed_values(self):
        self.assertIsNone(parse_payment_proof(proof()).client_session)
        self.assertEqual(
            parse_payment_proof(proof(session="session-test")).client_session,
            "session-test",
        )
        invalid = [
            None,
            "",
            "!!!",
            encoded([]),
            encoded(None),
            encoded({}),
            encoded({"protocol": []}),
            encoded({"protocol": None}),
            encoded({"protocol": {"trade_no": 1, "payment_proof": "p"}}),
            encoded({"protocol": {"trade_no": "T", "payment_proof": " "}}),
            encoded({"protocol": {"trade_no": "T", "payment_proof": []}}),
            base64url_encode("{"),
            base64url_encode(b"\xff"),
            "A" * 16385,
        ]
        valid = {"protocol": {"trade_no": "T", "payment_proof": "p"}}
        invalid += [
            encoded(dict(valid, method=v))
            for v in ([], None, "s", {"client_session": 7})
        ]
        for value in invalid:
            with (
                self.subTest(value=str(value)[:60]),
                self.assertRaises(PaymentRejected),
            ):
                parse_payment_proof(value)
        self.client.execute.assert_not_called()

    def test_invalid_amounts(self):
        for value in (
            None,
            True,
            0,
            -1,
            "NaN",
            "Infinity",
            "0.001",
            "1e2",
            "10000000000000000",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_amount(value)

    def test_config_env_only_and_secret_repr(self):
        env = {"MYFUND_EXT_PAY_" + k.upper(): v for k, v in vars(self.config).items()}
        with patch(
            "myfund_legacy.ext_pay.Path.read_text",
            side_effect=AssertionError("must not read file"),
        ):
            config = PaymentConfig.from_env(env)
        self.assertEqual(config, self.config)
        self.assertNotIn(self.config.private_key, repr(config))
        self.assertNotIn(self.config.alipay_public_key, repr(config))
        with self.assertRaises(PaymentConfigError):
            PaymentConfig.from_env({})

    def test_sandbox_file_and_env_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "generated-test-config.json"
            path.write_text(
                json.dumps(
                    {
                        "appIds": [
                            {
                                "appId": "file-app",
                                "appPrivatePkcsKey": self.config.private_key,
                                "alipayPublicKey": self.config.alipay_public_key,
                            }
                        ],
                        "sandboxAccounts": {
                            "partner": {"userId": self.config.seller_id}
                        },
                    }
                )
            )
            env = {
                "MYFUND_EXT_PAY_SANDBOX_FILE": str(path),
                "MYFUND_EXT_PAY_APP_ID": "override-app",
            }
            config = PaymentConfig.from_env(env)
            self.assertEqual(config.app_id, "override-app")
            self.assertEqual(config.gateway, SANDBOX_GATEWAY)
            self.assertEqual(config.service_id, "api_mock_service_id")
            path.write_text("malformed JSON")
            with self.assertRaisesRegex(
                PaymentConfigError, "^Cannot load sandbox payment configuration$"
            ):
                PaymentConfig.from_env(env)

    def test_bad_config_fails_closed_without_echo(self):
        for changes in (
            {"private_key": "SECRET_INVALID"},
            {"seller_id": "123"},
            {"gateway": "http://example.com"},
            {"gateway": SANDBOX_GATEWAY},
            {"service_id": "api_mock_service_id"},
        ):
            with (
                self.subTest(fields=list(changes)),
                self.assertRaises(PaymentConfigError) as raised,
            ):
                replace(self.config, **changes)
            self.assertNotIn("SECRET_INVALID", str(raised.exception))

    def test_sdk_configuration_and_model_classes(self):
        with patch("myfund_legacy.ext_pay.DefaultAlipayClient") as sdk:
            ExtPay(self.config)
        config = sdk.call_args.kwargs["alipay_client_config"]
        self.assertEqual(config.server_url, self.config.gateway)
        self.assertEqual(config.sign_type, "RSA2")
        self.assertEqual(config.timeout, 15)
        self.assertIsNone(sdk.call_args.kwargs["logger"])
        # Verify normalized key is accepted by the installed SDK signing utility.
        from alipay.aop.api.util.SignatureUtils import sign_with_rsa2

        sig = sign_with_rsa2(config.app_private_key, "test-message", "utf-8")
        pkcs1_15.new(self.key.public_key()).verify(
            SHA256.new(b"test-message"), base64.b64decode(sig)
        )
        self.client.execute.return_value = json.dumps({"code": "10000"})
        self.assertTrue(self.pay.confirm_fulfillment("TRADE_test"))
        request = self.client.execute.call_args.args[0]
        self.assertEqual(
            type(request.biz_model).__name__, "AlipayAipayAgentFulfillmentConfirmModel"
        )
        self.assertEqual(request.biz_model.to_alipay_dict(), {"trade_no": "TRADE_test"})

    def test_confirmation_errors_are_false(self):
        for response in ("[]", "{}", "invalid", json.dumps({"code": "40004"})):
            self.client.execute.return_value = response
            self.assertFalse(self.pay.confirm_fulfillment("TRADE_test"))
        self.client.execute.side_effect = RuntimeError("sensitive SDK message")
        self.assertFalse(self.pay.confirm_fulfillment("TRADE_test"))
        self.assertFalse(self.pay.confirm_fulfillment(""))


class DatabaseTests(CryptoFixture):
    @classmethod
    def setUpClass(cls):
        # Hard fail, never skip or fall back to .env/remote/production credentials.
        if (
            os.environ.get("DB_ENGINE") != "mysql"
            or os.environ.get("MYFUND_DB_NAME") != "myfund_test_local"
            or os.environ.get("MYFUND_DB_HOST") not in ("localhost", "127.0.0.1", "::1")
        ):
            raise RuntimeError(
                "Run through run_tests.sh against local myfund_test_local only"
            )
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
            conn.executescript_native(migration.read_text())  # DDL is idempotent.
        super().setUpClass()

    def setUp(self):
        self.prefix = "TEST_" + uuid.uuid4().hex
        self.order_no = self.prefix + "_order"
        self.trade_no = self.prefix + "_trade"
        self.repo = MySQLOrderRepository()
        self.client = Mock()
        self.pay = ExtPay(self.config, self.repo, self.client)
        self.pay.build_payment_needed(self.order_no, "0.10", "/ext/test", "test report")
        self.factory = Mock(return_value={"report": "generated once"})
        self.args = {
            "out_trade_no": self.order_no,
            "trade_no": self.trade_no,
            "expected_amount": "0.10",
            "expected_resource_id": "/ext/test",
            "create_resource": self.factory,
        }
        self.response = {
            "code": "10000",
            "active": True,
            "amount": "0.10",
            "out_trade_no": self.order_no,
            "trade_no": self.trade_no,
            "resource_id": "/ext/test",
        }
        self.client.execute.side_effect = self.gateway
        self.addCleanup(self.clean_rows)
        # Guard the *real* SDK even if an implementation accidentally ignores the injected mock.
        self.network = patch(
            "myfund_legacy.ext_pay.DefaultAlipayClient.execute",
            side_effect=AssertionError("network forbidden"),
        )
        self.network.start()
        self.addCleanup(self.network.stop)

    def clean_rows(self):
        with self.get_conn() as conn:
            conn.execute(
                "DELETE FROM ext_pay_order WHERE LEFT(out_trade_no, ?) = ?",
                (len(self.prefix), self.prefix),
            )
            # deliver() uses EXT_ IDs: only delete those made by this test instance.
            for order_no in getattr(self, "billed_orders", []):
                conn.execute(
                    "DELETE FROM ext_pay_order WHERE out_trade_no = ?", (order_no,)
                )

    def gateway(self, request):
        if type(request.biz_model).__name__ == "AlipayAipayAgentPaymentVerifyModel":
            return json.dumps(self.response)
        return json.dumps({"code": "10000"})

    def update(self, **values):
        with self.get_conn() as conn:
            conn.execute(
                "UPDATE ext_pay_order SET "
                + ", ".join(f"{key} = ?" for key in values)
                + " WHERE out_trade_no = ?",
                (*values.values(), self.order_no),
            )

    def deliver(self, payment=None, **kwargs):
        options = {
            "amount": "0.10",
            "resource_id": "/ext/test",
            "goods_name": "test report",
            "create_resource": self.factory,
        }
        options.update(kwargs)
        result = self.pay.deliver(payment, **options)
        if result.status_code == 402:
            bill = json.loads(base64url_decode(result.headers["Payment-Needed"]))
            self.billed_orders = getattr(self, "billed_orders", []) + [
                bill["protocol"]["out_trade_no"]
            ]
        return result

    def test_verify_success_flat_and_nested_model(self):
        for nested in (False, True):
            payload = (
                {"alipay_aipay_agent_payment_verify_response": self.response}
                if nested
                else self.response
            )
            self.client.execute.side_effect = None
            self.client.execute.return_value = json.dumps(payload)
            result = self.pay.verify_payment(
                proof(self.trade_no, "session-test"), self.order_no
            )
            self.assertTrue(result.valid)
            self.assertEqual(result.amount, "0.10")
            request = self.client.execute.call_args.args[0]
            self.assertEqual(
                type(request.biz_model).__name__, "AlipayAipayAgentPaymentVerifyModel"
            )
            self.assertEqual(
                request.biz_model.to_alipay_dict(),
                {
                    "trade_no": self.trade_no,
                    "payment_proof": "test-only-proof",
                    "client_session": "session-test",
                },
            )

    def test_verify_rejections(self):
        original = self.response.copy()
        for change in (
            {"active": False},
            {"active": "true"},
            {"active": 1},
            {"amount": "0.11"},
            {"amount": None},
            {"amount": "NaN"},
            {"out_trade_no": "unknown"},
            {"out_trade_no": None},
            {"trade_no": "other"},
            {"trade_no": None},
            {"resource_id": "/other"},
            {"resource_id": None},
            {"currency": "USD"},
            {"code": "40004"},
        ):
            with self.subTest(change=change):
                self.response = dict(original, **change)
                self.assertFalse(
                    self.pay.verify_payment(proof(self.trade_no), self.order_no).valid
                )
        self.response = original
        self.assertFalse(
            self.pay.verify_payment(proof(self.trade_no), "different-local-order").valid
        )
        self.assertFalse(self.pay.verify_payment("malformed").valid)
        self.factory.assert_not_called()

    def test_verify_missing_fields_not_relaxed_in_sandbox(self):
        self.pay.config = replace(
            self.config, gateway=SANDBOX_GATEWAY, service_id="api_mock_service_id"
        )
        original = self.response.copy()
        for key in ("active", "amount", "out_trade_no", "resource_id", "trade_no"):
            self.response = {k: v for k, v in original.items() if k != key}
            self.assertFalse(self.pay.verify_payment(proof(self.trade_no)).valid)

    def test_invalid_gateway_response_and_exception(self):
        self.client.execute.side_effect = None
        for response in (
            "[]",
            "null",
            "invalid",
            '{"alipay_aipay_agent_payment_verify_response":[]}',
        ):
            self.client.execute.return_value = response
            self.assertFalse(self.pay.verify_payment(proof(self.trade_no)).valid)
        self.client.execute.side_effect = RuntimeError("sensitive SDK message")
        result = self.deliver(proof(self.trade_no))
        self.assertEqual(result.status_code, 402)
        self.assertNotIn(b"sensitive", result.body)
        self.factory.assert_not_called()

    def test_state_machine_and_idempotence_including_falsey_results(self):
        self.factory.return_value = None
        first = self.repo.prepare_fulfillment(self.args)
        second = self.repo.prepare_fulfillment(self.args)
        self.assertEqual(first, {"state": "PENDING_CONFIRM", "service_result": None})
        self.assertEqual(first, second)
        self.repo.mark_fulfilled(self.order_no, self.trade_no)
        self.repo.mark_fulfilled(self.order_no, self.trade_no)
        self.assertEqual(self.repo.prepare_fulfillment(self.args)["state"], "FULFILLED")
        self.factory.assert_called_once()

    def test_concurrent_same_order_only_generates_once(self):
        start = threading.Barrier(6)

        def run():
            start.wait(timeout=10)
            return self.repo.prepare_fulfillment(self.args)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(run) for _ in range(6)]
            results = [future.result(timeout=20) for future in futures]
        self.assertTrue(all(result == results[0] for result in results))
        self.factory.assert_called_once()

    def test_trade_reuse_across_orders_rejected_before_generation(self):
        self.repo.prepare_fulfillment(self.args)
        second_order = self.prefix + "_second"
        self.pay.build_payment_needed(second_order, "0.10", "/ext/test", "second")
        second_factory = Mock()
        with self.assertRaises(PaymentRejected):
            self.repo.prepare_fulfillment(
                dict(
                    self.args, out_trade_no=second_order, create_resource=second_factory
                )
            )
        second_factory.assert_not_called()
        self.response["out_trade_no"] = second_order
        self.assertEqual(
            self.pay.verify_payment(proof(self.trade_no)).reason, "TRADE_REUSED"
        )

    def test_concurrent_trade_claim_across_orders_only_one_factory_runs(self):
        second_order = self.prefix + "_second"
        self.pay.build_payment_needed(second_order, "0.10", "/ext/test", "second")
        barrier = threading.Barrier(2)

        def run(order_no):
            barrier.wait(timeout=10)
            try:
                self.repo.prepare_fulfillment(dict(self.args, out_trade_no=order_no))
                return "prepared"
            except PaymentRejected:
                return "rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(run, order_no) for order_no in (self.order_no, second_order)
            ]
            results = [future.result(timeout=20) for future in futures]
        self.assertCountEqual(results, ["prepared", "rejected"])
        self.factory.assert_called_once()

    def test_same_order_different_trade_rejected(self):
        self.repo.prepare_fulfillment(self.args)
        with self.assertRaises(PaymentRejected):
            self.repo.prepare_fulfillment(dict(self.args, trade_no="different-trade"))
        self.response["trade_no"] = "different-trade"
        self.assertFalse(self.pay.verify_payment(proof("different-trade")).valid)
        self.factory.assert_called_once()

    def test_expired_cancelled_and_revalidation_inside_lock(self):
        self.assertTrue(self.pay.verify_payment(proof(self.trade_no)).valid)
        for change in (
            {"order_status": "CANCELLED"},
            {
                "pay_before": (
                    datetime.now(timezone.utc) - timedelta(seconds=1)
                ).isoformat()
            },
        ):
            self.update(**change)
            self.assertFalse(self.pay.verify_payment(proof(self.trade_no)).valid)
            with self.assertRaises(PaymentRejected):
                self.repo.prepare_fulfillment(self.args)
            self.update(order_status="PENDING_PAYMENT")
        self.factory.assert_not_called()

    def test_prepare_rechecks_amount_and_resource(self):
        for change in ({"expected_amount": "0.11"}, {"expected_resource_id": "/other"}):
            with self.assertRaises(PaymentRejected):
                self.repo.prepare_fulfillment(dict(self.args, **change))
        self.factory.assert_not_called()

    def test_generation_failure_rolls_back(self):
        self.factory.side_effect = RuntimeError("generation failed")
        with self.assertRaises(RuntimeError):
            self.repo.prepare_fulfillment(self.args)
        row = self.repo.find_by_out_trade_no(self.order_no)
        self.assertIsNone(row["trade_no"])
        self.assertEqual(row["fulfill_status"], "UNFULFILLED")
        self.factory.side_effect = None
        self.assertEqual(
            self.repo.prepare_fulfillment(self.args)["state"], "PENDING_CONFIRM"
        )

    def test_mark_fulfilled_cannot_skip_prepare_or_change_trade(self):
        with self.assertRaises(PaymentRejected):
            self.repo.mark_fulfilled(self.order_no, self.trade_no)
        self.repo.prepare_fulfillment(self.args)
        with self.assertRaises(PaymentRejected):
            self.repo.mark_fulfilled(self.order_no, "other-trade")
        self.assertEqual(
            self.repo.find_by_out_trade_no(self.order_no)["fulfill_status"],
            "PENDING_CONFIRM",
        )

    def test_confirm_failure_retry_after_expiry_and_fulfilled_replay(self):
        original_gateway = self.gateway

        def fail_confirm(request):
            if (
                type(request.biz_model).__name__
                == "AlipayAipayAgentFulfillmentConfirmModel"
            ):
                return json.dumps({"code": "40004"})
            return original_gateway(request)

        self.client.execute.side_effect = fail_confirm
        first = self.deliver(proof(self.trade_no))
        self.assertEqual(first.status_code, 502)
        self.assertNotIn(b"generated once", first.body)
        self.assertEqual(
            self.repo.find_by_out_trade_no(self.order_no)["fulfill_status"],
            "PENDING_CONFIRM",
        )
        self.update(
            pay_before=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        )
        self.client.execute.side_effect = original_gateway
        second = self.deliver(proof(self.trade_no))
        third = self.deliver(proof(self.trade_no))
        self.assertEqual(second.status_code, 200)
        self.assertEqual(third.status_code, 200)
        self.assertEqual(
            json.loads(second.body)["content"], {"report": "generated once"}
        )
        self.assertTrue(json.loads(third.body)["already_fulfilled"])
        self.factory.assert_called_once()
        confirm_count = sum(
            type(call.args[0].biz_model).__name__
            == "AlipayAipayAgentFulfillmentConfirmModel"
            for call in self.client.execute.call_args_list
        )
        self.assertEqual(confirm_count, 2)

    def test_current_route_resource_must_match(self):
        response = self.deliver(proof(self.trade_no), resource_id="/ext/different")
        self.assertEqual(response.status_code, 402)
        self.factory.assert_not_called()

    def test_confirmation_success_but_db_mark_failure_retries_saved_result(self):
        with patch.object(
            self.repo, "mark_fulfilled", side_effect=RuntimeError("db unavailable")
        ):
            self.assertEqual(self.deliver(proof(self.trade_no)).status_code, 503)
        self.assertEqual(
            self.repo.find_by_out_trade_no(self.order_no)["fulfill_status"],
            "PENDING_CONFIRM",
        )
        self.assertEqual(self.deliver(proof(self.trade_no)).status_code, 200)
        self.factory.assert_called_once_with(self.order_no)

    def test_callback_error_no_sensitive_response(self):
        self.factory.side_effect = RuntimeError("sensitive-internal-detail")
        response = self.deliver(proof(self.trade_no))
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"sensitive", response.body)
        self.assertIsNone(self.repo.find_by_out_trade_no(self.order_no)["trade_no"])

    def test_fastapi_dependency_and_402_header(self):
        app = FastAPI()
        app.dependency_overrides[get_ext_pay] = lambda: self.pay

        @app.get("/test-paid-resource")
        def route(request: Request, pay: ExtPay = Depends(get_ext_pay)):  # noqa: B008 - FastAPI dependency
            return pay.deliver(
                request.headers.get("Payment-Proof"),
                amount="0.10",
                resource_id="/ext/test",
                goods_name="test report",
                create_resource=self.factory,
            )

        with TestClient(app) as client:
            response = client.get("/test-paid-resource")
            self.assertEqual(response.status_code, 402)
            bill = json.loads(base64url_decode(response.headers["Payment-Needed"]))
            order_no = bill["protocol"]["out_trade_no"]
            self.billed_orders = [order_no]
            self.assertIsNotNone(self.repo.find_by_out_trade_no(order_no))
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.factory.assert_not_called()
            response = client.get(
                "/test-paid-resource", headers={"Payment-Proof": proof(self.trade_no)}
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["fulfillment_confirmed"])
            validation = json.loads(
                base64url_decode(response.headers["Payment-Validation"])
            )
            self.assertIs(validation["validated"], True)
            self.assertTrue(validation["trade_no"])
            self.assertTrue(validation["resource_id"])


if __name__ == "__main__":
    unittest.main()
