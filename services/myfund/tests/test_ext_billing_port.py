# -*- coding: utf-8 -*-
"""清单第 9–12 条：计费端口、资源身份、渠道依赖、下一 skill 约束。不连支付宝。"""
from __future__ import annotations

import inspect
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_NAME"] = "myfund_test"
os.environ["MYFUND_DB_HOST"] = "127.0.0.1"
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_EXT_PAY_MODE", "direct")

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from myfund_legacy.ext_billing_port import (
    BillingRejected,
    Sale,
    derived_resource_id,
    fulfill_direct,
    fulfill_paid,
    require_derived_resource_id,
)
from app.ext_install import require_install
from myfund_legacy.ext_pay import MySQLOrderRepository
from myfund_legacy.ext_router import RESOURCE_ID, check_channel
from app.skillpay_registry import (
    ANALYSIS_AMOUNT_ENV,
    ANALYSIS_GOODS_NAME,
    ANALYSIS_RESOURCE_ID,
    DEPLOYED_EXT_PAY_MODE,
    SKILLPAY_SKILLS,
    BillingScheme,
    DbFailurePolicy,
    Delivery,
    NextSkillDeclaration,
    analysis_remote_url,
    skill_by_id,
    validate_next_paid_skill,
)


def _sale(question: str, symbol: str | None = "600519", subject: str = "user-a") -> Sale:
    from myfund_legacy.ext_billing_port import canonical_input_json

    return Sale(
        skill_id="myfund-stock-analysis",
        subject=subject,
        canonical_input=canonical_input_json({"question": question, "symbol": symbol}),
        amount="0.10",
        goods_name=ANALYSIS_GOODS_NAME,
    )


class _FakePay:
    def __init__(self):
        self.proofs = {}
        self.orders = []

    def deliver(self, proof, *, amount, resource_id, goods_name, create_resource):
        self.orders.append(resource_id)
        previous = self.proofs.get(proof)
        if previous is not None and previous["resource_id"] != resource_id:
            return JSONResponse({"code": "Payment-Needed"}, status_code=402)
        if previous is not None:
            return JSONResponse(
                {"resource_id": resource_id, "content": previous["content"]}
            )
        content = create_resource("ORD_fixed")
        self.proofs[proof] = {"resource_id": resource_id, "content": content}
        return JSONResponse(
            {
                "resource_id": resource_id,
                "content": content,
                "out_trade_no": "ORD_fixed",
            }
        )


class _RowResult:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _OrderConn:
    live = []

    def __init__(self, row):
        self.row = row
        self.active = False

    def __enter__(self):
        self.active = True
        _OrderConn.live.append(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.active = False
        _OrderConn.live.remove(self)
        return False

    def execute(self, sql, params=()):
        if sql.lstrip().upper().startswith("SELECT"):
            return _RowResult(self.row)
        if "SET trade_no = NULL" in sql:
            self.row["trade_no"] = None
            return _RowResult(None)
        if "SET trade_no = ?" in sql:
            self.row["trade_no"] = params[0]
            return _RowResult(None)
        if "PENDING_CONFIRM" in sql:
            self.row["order_status"] = "PAID"
            self.row["fulfill_status"] = "PENDING_CONFIRM"
            self.row["service_result"] = params[0]
            return _RowResult(None)
        raise AssertionError(sql)


def _pending_row():
    return {
        "out_trade_no": "ORD1",
        "amount": "0.10",
        "currency": "CNY",
        "resource_id": "/ext/test",
        "goods_name": "report",
        "pay_before": (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat(),
        "order_status": "PENDING_PAYMENT",
        "fulfill_status": "UNFULFILLED",
        "trade_no": None,
        "service_result": None,
    }


class BillingPortTests(unittest.TestCase):
    def test_direct_calls_factory_and_ignores_payment_proof(self):
        seen = []

        def factory(order_no):
            seen.append(order_no)
            return {"answer": "ok"}

        sale = _sale("分析茅台")
        self.assertEqual(fulfill_direct(sale, factory), {"answer": "ok"})
        self.assertEqual(seen, [None])
        self.assertIsNone(
            inspect.signature(fulfill_direct).parameters.get("payment_proof")
        )
        port = (ROOT / "myfund_legacy" / "ext_billing_port.py").read_text(encoding="utf-8")
        self.assertNotIn("MYFUND_EXT_PAY_", port)

    def test_ext_router_defaults_to_direct_before_paid_path(self):
        ext_router = (ROOT / "myfund_legacy" / "ext_router.py").read_text(encoding="utf-8")
        self.assertIn(
            'os.environ.get("MYFUND_EXT_PAY_MODE", "direct")',
            ext_router,
        )
        direct_at = ext_router.find('if _pay_mode() == "direct"')
        paid_at = ext_router.find("fulfill_paid,", direct_at)
        self.assertGreater(direct_at, 0)
        self.assertGreater(paid_at, direct_at)
        self.assertNotIn("pay.deliver", ext_router)
        self.assertNotIn('request.headers.get("Payment-Proof")', ext_router[:direct_at])

    def test_constant_resource_id_is_rejected(self):
        sale = _sale("分析茅台")
        derived = derived_resource_id(sale)
        self.assertNotEqual(derived, RESOURCE_ID)
        self.assertNotEqual(derived, ANALYSIS_RESOURCE_ID)
        with self.assertRaises(BillingRejected):
            require_derived_resource_id(sale, "/ext/v1/analyze")
        self.assertEqual(require_derived_resource_id(sale, derived), derived)

    def test_same_proof_cannot_replay_a_different_input(self):
        pay = _FakePay()
        calls = []

        def factory(order_no):
            calls.append(order_no)
            return {"answer": order_no}

        first = fulfill_paid(_sale("分析茅台"), factory, pay, "proof-1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(calls, ["ORD_fixed"])
        changed = fulfill_paid(_sale("分析平安银行", "000001"), factory, pay, "proof-1")
        changed_body = json.loads(changed.body)
        self.assertEqual(changed.status_code, 402)
        self.assertNotEqual(changed_body, json.loads(first.body))
        self.assertNotIn("content", changed_body)
        self.assertEqual(calls, ["ORD_fixed"])
        other = derived_resource_id(_sale("分析平安银行", "000001"))
        self.assertNotEqual(pay.proofs["proof-1"]["resource_id"], other)

    def test_direct_analyze_response_stays_the_route_constant(self):
        from myfund_legacy.ext_router import router

        app = FastAPI()
        app.include_router(router)
        with (
            patch.dict(
                os.environ,
                {"MYFUND_EXT_PAY_MODE": "direct", "MYFUND_EXT_CHANNEL_GUARD": "off"},
            ),
            patch(
                "myfund_legacy.ext_router.run_analysis",
                return_value={"answer": "直接"},
            ) as analysis,
            TestClient(app) as client,
        ):
            response = client.post(
                "/ext/v1/analyze",
                json={"question": "分析茅台", "symbol": "600519"},
                headers={"Payment-Proof": "ignore-me"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"resource_id": RESOURCE_ID, "content": {"answer": "直接"}},
        )
        analysis.assert_called_once_with("分析茅台", "600519")
        self.assertNotIn("Payment-Needed", response.headers)

    def test_generation_releases_the_order_lock_and_rolls_back_the_claim(self):
        row = _pending_row()

        def connect():
            return _OrderConn(row)

        repo = MySQLOrderRepository(connect)
        args = {
            "out_trade_no": "ORD1",
            "trade_no": "TRADE1",
            "expected_amount": "0.10",
            "expected_resource_id": "/ext/test",
        }

        def factory():
            self.assertFalse(_OrderConn.live)
            return {"report": "once"}

        first = repo.prepare_fulfillment(dict(args, create_resource=factory))
        second = repo.prepare_fulfillment(dict(args, create_resource=factory))
        self.assertEqual(first["service_result"], {"report": "once"})
        self.assertEqual(second, first)

        def fail():
            self.assertFalse(_OrderConn.live)
            raise RuntimeError("model failed")

        row2 = _pending_row()
        row2["out_trade_no"] = "ORD2"
        repo2 = MySQLOrderRepository(lambda: _OrderConn(row2))
        with self.assertRaises(RuntimeError):
            repo2.prepare_fulfillment(
                dict(args, out_trade_no="ORD2", create_resource=fail)
            )
        self.assertIsNone(row2["trade_no"])
        self.assertEqual(row2["fulfill_status"], "UNFULFILLED")

    def test_concurrent_prepare_runs_the_factory_once(self):
        row = _pending_row()
        repo = MySQLOrderRepository(lambda: _OrderConn(row))
        calls = []

        def factory():
            calls.append(1)
            return {"report": "shared"}

        args = {
            "out_trade_no": "ORD1",
            "trade_no": "TRADE1",
            "expected_amount": "0.10",
            "expected_resource_id": "/ext/test",
            "create_resource": factory,
        }
        results = []

        def run():
            results.append(repo.prepare_fulfillment(args))

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(calls, [1])


class AccessDependencyTests(unittest.TestCase):
    def test_database_failure_follows_the_declared_policy(self):
        class Request:
            headers = {"externalId": "/" + ("a" * 20)}

        with (
            patch.dict(os.environ, {"MYFUND_EXT_CHANNEL_GUARD": "on"}),
            patch("myfund_legacy.ext_router.get_conn", side_effect=RuntimeError("db down")),
        ):
            allowed, empty = check_channel(Request(), DbFailurePolicy.ALLOW)
            rejected, payload = check_channel(Request(), DbFailurePolicy.REJECT)
        self.assertEqual(allowed, 200)
        self.assertIsNone(empty)
        self.assertEqual(rejected, 503)
        self.assertEqual(payload["code"], "CHANNEL_UNAVAILABLE")
        analysis = skill_by_id("myfund-stock-analysis")
        watch = skill_by_id("myfund-watch")
        self.assertEqual(analysis.channel_db_failure, DbFailurePolicy.ALLOW)
        self.assertIsNone(watch.channel_db_failure)

    def test_routes_declare_dependencies_instead_of_copying_analyze(self):
        from myfund_legacy.ext_watch import dispatch

        watch = inspect.getsource(dispatch)
        self.assertIn("require_install", watch)
        self.assertNotIn("hmac", watch)
        self.assertNotIn("run_analysis", watch)
        self.assertNotIn("deliver", watch)
        analyze = inspect.getsource(
            __import__("myfund_legacy.ext_router", fromlist=["analyze"]).analyze
        )
        self.assertIn("check_channel", analyze)
        self.assertIn("channel_db_failure", analyze)
        self.assertNotIn("except Exception", analyze)
        self.assertEqual(require_install.__module__, "app.ext_install")


class NextPaidSkillTests(unittest.TestCase):
    def _ok(self, **overrides):
        payload = dict(
            skill_id="myfund-next",
            sku_id="S_NEXT_ONLY",
            delivery=Delivery.SUBSCRIPTION_CLOUD,
            billing=BillingScheme.PLATFORM_PRODUCT,
            resource_id="skill:myfund-next:input",
            amount_env="MYFUND_NEXT_PRICE",
            goods_name="下一技能",
            remote_url="https://example.invalid/next",
            wires_payment_callback=False,
            ext_pay_mode="direct",
        )
        payload.update(overrides)
        return NextSkillDeclaration(**payload)

    def test_constraints_reject_borrowed_analysis_billing(self):
        self.assertEqual(DEPLOYED_EXT_PAY_MODE, "direct")
        self.assertEqual(
            [row.skill_id for row in SKILLPAY_SKILLS],
            ["myfund-watch", "myfund-stock-analysis", "myfund-stock-pick"],
        )
        validate_next_paid_skill(self._ok())
        self.assertEqual(
            [row.skill_id for row in SKILLPAY_SKILLS],
            ["myfund-watch", "myfund-stock-analysis", "myfund-stock-pick"],
        )
        borrowed = {
            "sku_id": "S0806000207837813",
            "resource_id": ANALYSIS_RESOURCE_ID,
            "amount_env": ANALYSIS_AMOUNT_ENV,
            "goods_name": ANALYSIS_GOODS_NAME,
            "remote_url": analysis_remote_url(),
            "wires_payment_callback": True,
            "ext_pay_mode": "402",
            "billing": BillingScheme.PER_CALL_402_CLOSED,
        }
        for key, value in borrowed.items():
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    validate_next_paid_skill(self._ok(**{key: value}))
        payment = (ROOT.parent / "invstbot" / "app" / "payment.py").read_text(encoding="utf-8")
        self.assertNotIn("validate_next_paid_skill", payment)
        self.assertNotIn(
            "payment_callback(", inspect.getsource(validate_next_paid_skill)
        )


if __name__ == "__main__":
    unittest.main()
