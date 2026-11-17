"""Opt-in Alipay HTTP 402 payment layer; importing it performs no I/O.

Configuration (all names prefixed MYFUND_EXT_PAY_): APP_ID, PRIVATE_KEY,
ALIPAY_PUBLIC_KEY, SELLER_ID, SERVICE_ID, GATEWAY, SELLER_NAME (default myfund).
Keys accept PEM or bare base64 DER, including PKCS#1 sandbox private keys.
Only SANDBOX_FILE enables reading sandbox JSON; env values override the file.
Without that variable the gateway defaults to production and SERVICE_ID is
required. Sandbox and production service/gateway combinations cannot be mixed.

Apply migrations/20260923_ext_pay_order.sql before wiring any external routes.
Use Depends(get_ext_pay) in a synchronous FastAPI route and return
pay.deliver(request.headers.get('Payment-Proof'), amount='0.01',
            resource_id=canonical_resource_id, goods_name='报告',
            create_resource=lambda order_no: generate_report(idempotency_key=order_no)).
For async routes use await run_in_threadpool(pay.deliver, ...). SDK and DB are
synchronous. The caller must derive resource_id from ALL billable inputs and
any principal scope; a proof is a bearer credential for that exact resource.

Resource factories must return JSON-serializable values. The order row lock
covers the trade claim and the result write; the factory runs after that
claim commits, so a model call does not hold the lock. Committed results are
replayed. Factories with external side effects must also use out_trade_no as
an idempotency key: a process crash or transaction rollback cannot undo an
external side effect. No distributed exactly-once guarantee is possible for
an arbitrary callback.
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from alipay.aop.api.AlipayClientConfig import AlipayClientConfig
from alipay.aop.api.DefaultAlipayClient import DefaultAlipayClient
from alipay.aop.api.domain.AlipayAipayAgentFulfillmentConfirmModel import (
    AlipayAipayAgentFulfillmentConfirmModel,
)
from alipay.aop.api.domain.AlipayAipayAgentPaymentVerifyModel import (
    AlipayAipayAgentPaymentVerifyModel,
)
from alipay.aop.api.request.AlipayAipayAgentFulfillmentConfirmRequest import (
    AlipayAipayAgentFulfillmentConfirmRequest,
)
from alipay.aop.api.request.AlipayAipayAgentPaymentVerifyRequest import (
    AlipayAipayAgentPaymentVerifyRequest,
)
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pkcs1_15
from fastapi.responses import JSONResponse

PRODUCTION_GATEWAY = "https://openapi.alipay.com/gateway.do"
SANDBOX_GATEWAY = "https://openapi-sandbox.dl.alipaydev.com/gateway.do"
SANDBOX_SERVICE_ID = "api_mock_service_id"
SIGN_FIELDS = (
    "amount",
    "currency",
    "goods_name",
    "out_trade_no",
    "pay_before",
    "resource_id",
    "seller_id",
    "service_id",
)


class PaymentConfigError(RuntimeError):
    """Configuration is absent or invalid; messages never contain key material."""


class PaymentRejected(ValueError):
    """Invalid proof, mismatched order or disallowed state."""


def _rsa_key(value: str):
    text = value.strip().replace("\\n", "\n")
    return RSA.import_key(
        text
        if text.startswith("-----BEGIN ")
        else base64.b64decode(text, validate=True)
    )


@dataclass(frozen=True)
class PaymentConfig:
    app_id: str
    private_key: str = field(repr=False)
    alipay_public_key: str = field(repr=False)
    seller_id: str
    service_id: str
    gateway: str = PRODUCTION_GATEWAY
    seller_name: str = "myfund"

    def __post_init__(self):
        if not all(
            isinstance(v, str) and v.strip()
            for v in (
                self.app_id,
                self.private_key,
                self.alipay_public_key,
                self.seller_id,
                self.service_id,
                self.seller_name,
            )
        ):
            raise PaymentConfigError("Incomplete payment configuration")
        if not re.fullmatch(r"2088\d{12}", self.seller_id):
            raise PaymentConfigError("Invalid payment seller ID")
        if self.gateway not in (PRODUCTION_GATEWAY, SANDBOX_GATEWAY):
            raise PaymentConfigError("Unsupported payment gateway")
        if (self.gateway == SANDBOX_GATEWAY) != (self.service_id == SANDBOX_SERVICE_ID):
            raise PaymentConfigError("Payment gateway/service environment mismatch")
        try:
            private = _rsa_key(self.private_key)
            public = _rsa_key(self.alipay_public_key)
            if not private.has_private() or public.has_private():
                raise ValueError
            if min(private.size_in_bits(), public.size_in_bits()) < 2048:
                raise ValueError
        except (ValueError, TypeError, IndexError):
            raise PaymentConfigError("Invalid payment RSA keys") from None

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> PaymentConfig:
        env = os.environ if environ is None else environ
        prefix = "MYFUND_EXT_PAY_"
        values = {}
        sandbox_file = env.get(prefix + "SANDBOX_FILE")
        if sandbox_file:
            try:
                data = json.loads(Path(sandbox_file).read_text(encoding="utf-8"))
                app = data["appIds"][0]
                values = {
                    "app_id": app["appId"],
                    "private_key": app["appPrivatePkcsKey"],
                    "alipay_public_key": app["alipayPublicKey"],
                    "seller_id": data["sandboxAccounts"]["partner"]["userId"],
                    "service_id": SANDBOX_SERVICE_ID,
                    "gateway": SANDBOX_GATEWAY,
                }
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                raise PaymentConfigError(
                    "Cannot load sandbox payment configuration"
                ) from None
        for name in cls.__dataclass_fields__:
            key = prefix + name.upper()
            if key in env:
                values[name] = env[key]
        try:
            return cls(**values)
        except TypeError:
            raise PaymentConfigError("Incomplete payment configuration") from None


def base64url_encode(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def base64url_decode(data: str) -> str:
    if not isinstance(data, str) or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", data):
        raise ValueError("Invalid base64url")
    raw = data.rstrip("=")
    if "=" in data and len(data) % 4:
        raise ValueError("Invalid base64url padding")
    return base64.b64decode(
        raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True
    ).decode("utf-8")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def normalize_amount(value: Any) -> str:
    text = str(value)
    if not re.fullmatch(r"\d{1,16}(?:\.\d{1,2})?", text) or Decimal(text) <= 0:
        raise ValueError("Invalid payment amount")
    return format(Decimal(text), ".2f")


def _identifier(value: Any) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is not None
    )


def _future(value: str) -> bool:
    try:
        deadline = datetime.fromisoformat(value)
        return deadline.tzinfo is not None and deadline > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def _usable(order: Mapping[str, Any]) -> bool:
    state = (order["order_status"], order["fulfill_status"])
    return order["currency"] == "CNY" and (
        (state == ("PENDING_PAYMENT", "UNFULFILLED") and _future(order["pay_before"]))
        or state in (("PAID", "PENDING_CONFIRM"), ("PAID", "FULFILLED"))
    )


@dataclass(frozen=True)
class PaymentProof:
    trade_no: str
    payment_proof: str = field(repr=False)
    client_session: str | None = field(default=None, repr=False)


def parse_payment_proof(encoded: str) -> PaymentProof:
    try:
        if not isinstance(encoded, str) or len(encoded) > 16384:
            raise ValueError
        data = json.loads(base64url_decode(encoded))
        protocol = data["protocol"]
        method = data.get("method", {})
        proof, trade = protocol["payment_proof"], protocol["trade_no"]
        session = method.get("client_session")
        if not isinstance(proof, str) or not proof.strip() or not _identifier(trade):
            raise ValueError
        if session is not None and (
            not isinstance(session, str) or not session.strip()
        ):
            raise ValueError
        return PaymentProof(trade, proof, session)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise PaymentRejected("INVALID_PROOF") from None


def _get_conn():
    # Lazy import: existing /api imports need no payment config or database access.
    from app.db import get_conn, is_mysql

    if not is_mysql():
        raise RuntimeError("External payment orders require MySQL")
    return get_conn()


# One in-process generator per order. Followers wait without holding the row lock.
_generation_guard = threading.Lock()
_generation_gates: dict[str, threading.Event] = {}


class MySQLOrderRepository:
    """Transactions use the same connection pool as app.db, with no implicit DDL."""

    def __init__(self, connection_factory: Callable = _get_conn):
        self.connection_factory = connection_factory

    def create_pending(self, order: Mapping[str, Any]) -> None:
        with self.connection_factory() as conn:
            conn.execute(
                "INSERT INTO ext_pay_order "
                "(out_trade_no, amount, currency, resource_id, goods_name, pay_before, "
                "order_status, fulfill_status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    order["out_trade_no"],
                    normalize_amount(order["amount"]),
                    "CNY",
                    order["resource_id"],
                    order["goods_name"],
                    order["pay_before"],
                    "PENDING_PAYMENT",
                    "UNFULFILLED",
                ),
            )

    def find_by_out_trade_no(self, out_trade_no: str) -> dict | None:
        with self.connection_factory() as conn:
            row = conn.execute(
                "SELECT * FROM ext_pay_order WHERE out_trade_no = ?", (out_trade_no,)
            ).fetchone()
        return dict(row) if row else None

    def find_by_trade_no(self, trade_no: str) -> dict | None:
        with self.connection_factory() as conn:
            row = conn.execute(
                "SELECT * FROM ext_pay_order WHERE trade_no = ?", (trade_no,)
            ).fetchone()
        return dict(row) if row else None

    def prepare_fulfillment(self, args: Mapping[str, Any]) -> dict:
        """Claim the trade, run the factory outside the row lock, then persist.

        No automatic transaction retries: callers may retry a request; a failed
        generation clears its claim. Callback side effects need their own
        idempotency (see module docstring). Same-process callers share one
        factory run and do not hold the order lock while it executes.
        """
        trade_no = args["trade_no"]
        if not _identifier(trade_no):
            raise PaymentRejected("INVALID_TRADE")
        order_no = args["out_trade_no"]
        with _generation_guard:
            leader_event = _generation_gates.get(order_no)
            if leader_event is None:
                leader_event = threading.Event()
                _generation_gates[order_no] = leader_event
                leader = True
            else:
                leader = False
        if not leader:
            leader_event.wait()
            return self._load_replay(args)
        try:
            decision = self._lock_and_claim(args)
            if "replay" in decision:
                return decision["replay"]
            try:
                result_json = _json(args["create_resource"]())
            except Exception:
                self._abort_claim(order_no, trade_no)
                raise
            return self._save_result(order_no, trade_no, result_json)
        finally:
            leader_event.set()
            with _generation_guard:
                if _generation_gates.get(order_no) is leader_event:
                    _generation_gates.pop(order_no, None)

    def _lock_and_claim(self, args: Mapping[str, Any]) -> dict:
        from app.db_engine import IntegrityError

        trade_no = args["trade_no"]
        with self.connection_factory() as conn:
            row = conn.execute(
                "SELECT * FROM ext_pay_order WHERE out_trade_no = ? FOR UPDATE",
                (args["out_trade_no"],),
            ).fetchone()
            if not row or not _usable(row):
                raise PaymentRejected("ORDER_UNAVAILABLE")
            if (
                normalize_amount(row["amount"])
                != normalize_amount(args["expected_amount"])
                or row["resource_id"] != args["expected_resource_id"]
            ):
                raise PaymentRejected("ORDER_MISMATCH")
            if row["trade_no"] is not None and row["trade_no"] != trade_no:
                raise PaymentRejected("TRADE_REUSED")
            if row["fulfill_status"] in ("PENDING_CONFIRM", "FULFILLED"):
                if row["trade_no"] != trade_no or row["service_result"] is None:
                    raise PaymentRejected("INVALID_ORDER_STATE")
                return {
                    "replay": {
                        "state": row["fulfill_status"],
                        "service_result": json.loads(row["service_result"]),
                    }
                }
            if row["trade_no"] == trade_no and row["service_result"] is None:
                return {"busy": True}
            # Claim BEFORE invoking the callback: the unique index also serializes
            # attempts to spend one trade on different orders, across processes.
            try:
                conn.execute(
                    "UPDATE ext_pay_order SET trade_no = ? WHERE out_trade_no = ?",
                    (trade_no, args["out_trade_no"]),
                )
            except IntegrityError:
                raise PaymentRejected("TRADE_REUSED") from None
        return {"generate": True}

    def _abort_claim(self, out_trade_no: str, trade_no: str) -> None:
        with self.connection_factory() as conn:
            conn.execute(
                "UPDATE ext_pay_order SET trade_no = NULL "
                "WHERE out_trade_no = ? AND trade_no = ? "
                "AND service_result IS NULL AND fulfill_status = 'UNFULFILLED'",
                (out_trade_no, trade_no),
            )

    def _save_result(self, out_trade_no: str, trade_no: str, result_json: str) -> dict:
        with self.connection_factory() as conn:
            row = conn.execute(
                "SELECT * FROM ext_pay_order WHERE out_trade_no = ? FOR UPDATE",
                (out_trade_no,),
            ).fetchone()
            if not row or row["trade_no"] != trade_no:
                raise PaymentRejected("INVALID_ORDER_STATE")
            if row["service_result"] is not None:
                return {
                    "state": row["fulfill_status"],
                    "service_result": json.loads(row["service_result"]),
                }
            conn.execute(
                "UPDATE ext_pay_order SET order_status = 'PAID', "
                "fulfill_status = 'PENDING_CONFIRM', service_result = ? "
                "WHERE out_trade_no = ?",
                (result_json, out_trade_no),
            )
        return {
            "state": "PENDING_CONFIRM",
            "service_result": json.loads(result_json),
        }

    def _load_replay(self, args: Mapping[str, Any]) -> dict:
        with self.connection_factory() as conn:
            row = conn.execute(
                "SELECT * FROM ext_pay_order WHERE out_trade_no = ?",
                (args["out_trade_no"],),
            ).fetchone()
        if (
            not row
            or row["trade_no"] != args["trade_no"]
            or row["service_result"] is None
            or row["fulfill_status"] not in ("PENDING_CONFIRM", "FULFILLED")
        ):
            raise PaymentRejected("INVALID_ORDER_STATE")
        return {
            "state": row["fulfill_status"],
            "service_result": json.loads(row["service_result"]),
        }

    def mark_fulfilled(self, out_trade_no: str, trade_no: str) -> None:
        with self.connection_factory() as conn:
            row = conn.execute(
                "SELECT * FROM ext_pay_order WHERE out_trade_no = ? FOR UPDATE",
                (out_trade_no,),
            ).fetchone()
            if (
                not row
                or row["trade_no"] != trade_no
                or row["order_status"] != "PAID"
                or row["fulfill_status"] not in ("PENDING_CONFIRM", "FULFILLED")
                or row["service_result"] is None
            ):
                raise PaymentRejected("INVALID_ORDER_STATE")
            conn.execute(
                "UPDATE ext_pay_order SET fulfill_status = 'FULFILLED' WHERE out_trade_no = ?",
                (out_trade_no,),
            )


@dataclass(frozen=True)
class VerificationResult:
    valid: bool
    reason: str = ""
    out_trade_no: str | None = None
    trade_no: str | None = None
    amount: str | None = None
    resource_id: str | None = None


def _response(content: str, name: str) -> dict:
    value = json.loads(content)
    if not isinstance(value, dict):
        raise TypeError("Invalid gateway response")
    value = value.get(name, value)
    if not isinstance(value, dict):
        raise TypeError("Invalid gateway response")
    return value


class ExtPay:
    def __init__(self, config: PaymentConfig, repository=None, client=None):
        self.config = config
        self.repository = (
            repository if repository is not None else MySQLOrderRepository()
        )
        if client is None:
            sdk_config = AlipayClientConfig()
            sdk_config.app_id = config.app_id
            # Normalize PKCS#8/PEM too: the SDK requires a PKCS#1 private key.
            sdk_config.app_private_key = (
                _rsa_key(config.private_key)
                .export_key(format="PEM", pkcs=1)
                .decode("ascii")
            )
            sdk_config.alipay_public_key = (
                _rsa_key(config.alipay_public_key)
                .export_key(format="PEM")
                .decode("ascii")
            )
            sdk_config.server_url = config.gateway
            sdk_config.sign_type = "RSA2"
            sdk_config.charset = "utf-8"
            sdk_config.timeout = 15
            # SDK request/response logs contain credentials. Keep logging disabled.
            client = DefaultAlipayClient(alipay_client_config=sdk_config, logger=None)
        self.client = client

    def build_payment_needed(
        self, out_trade_no: str, amount: Any, resource_id: str, goods_name: str
    ) -> dict:
        if not _identifier(out_trade_no):
            raise ValueError("Invalid order ID")
        for value, limit in ((resource_id, 512), (goods_name, 256)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError("Invalid resource description")
        amount = normalize_amount(amount)
        pay_before = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        fields = {
            "amount": amount,
            "currency": "CNY",
            "goods_name": goods_name,
            "out_trade_no": out_trade_no,
            "pay_before": pay_before,
            "resource_id": resource_id,
            "seller_id": self.config.seller_id,
            "service_id": self.config.service_id,
        }
        signing_text = "&".join(f"{key}={fields[key]}" for key in sorted(SIGN_FIELDS))
        signature = pkcs1_15.new(_rsa_key(self.config.private_key)).sign(
            SHA256.new(signing_text.encode("utf-8"))
        )
        bill = {
            "protocol": {
                "out_trade_no": out_trade_no,
                "amount": amount,
                "currency": "CNY",
                "resource_id": resource_id,
                "pay_before": pay_before,
                "seller_signature": base64.b64encode(signature).decode("ascii"),
                "seller_sign_type": "RSA2",
                "seller_unique_id": self.config.seller_id,
            },
            "method": {
                "seller_name": self.config.seller_name,
                "seller_id": self.config.seller_id,
                "seller_app_id": self.config.app_id,
                "goods_name": goods_name,
                "seller_unique_id_key": "seller_id",
                "service_id": self.config.service_id,
            },
        }
        # Never advertise a bill before persistence succeeds; duplicate IDs fail.
        self.repository.create_pending(fields)
        return bill

    def verify_payment(
        self, payment_proof_b64: str, expected_out_trade_no: str | None = None
    ) -> VerificationResult:
        try:
            proof = parse_payment_proof(payment_proof_b64)
        except PaymentRejected:
            return VerificationResult(False, "INVALID_PROOF")
        model = AlipayAipayAgentPaymentVerifyModel()
        model.payment_proof = proof.payment_proof
        model.trade_no = proof.trade_no
        if proof.client_session is not None:
            model.client_session = proof.client_session
        request = AlipayAipayAgentPaymentVerifyRequest()
        request.biz_model = model
        try:
            data = _response(
                self.client.execute(request),
                "alipay_aipay_agent_payment_verify_response",
            )
        except Exception:  # noqa: BLE001 - sanitize third-party SDK exceptions
            # Do not log SDK exceptions: they may contain signed requests/proofs.
            return VerificationResult(False, "VERIFY_UNAVAILABLE")
        if data.get("code") != "10000" or data.get("active") is not True:
            return VerificationResult(False, "INACTIVE_PAYMENT")
        order_no = data.get("out_trade_no")
        if (
            not _identifier(order_no)
            or data.get("trade_no") != proof.trade_no
            or (expected_out_trade_no is not None and order_no != expected_out_trade_no)
        ):
            return VerificationResult(False, "ORDER_MISMATCH")
        order = self.repository.find_by_out_trade_no(order_no)
        if not order or not _usable(order):
            return VerificationResult(False, "ORDER_UNAVAILABLE")
        try:
            amount_matches = normalize_amount(data.get("amount")) == normalize_amount(
                order["amount"]
            )
        except ValueError:
            amount_matches = False
        if not amount_matches or data.get("resource_id") != order["resource_id"]:
            return VerificationResult(False, "ORDER_MISMATCH")
        if data.get("currency", "CNY") != order["currency"]:
            return VerificationResult(False, "ORDER_MISMATCH")
        claimed = self.repository.find_by_trade_no(proof.trade_no)
        if (claimed and claimed["out_trade_no"] != order_no) or order[
            "trade_no"
        ] not in (None, proof.trade_no):
            return VerificationResult(False, "TRADE_REUSED")
        if order["fulfill_status"] != "UNFULFILLED" and (
            order["trade_no"] != proof.trade_no or order["service_result"] is None
        ):
            return VerificationResult(False, "INVALID_ORDER_STATE")
        return VerificationResult(
            True,
            out_trade_no=order_no,
            trade_no=proof.trade_no,
            amount=normalize_amount(order["amount"]),
            resource_id=order["resource_id"],
        )

    def confirm_fulfillment(self, trade_no: str) -> bool:
        if not _identifier(trade_no):
            return False
        model = AlipayAipayAgentFulfillmentConfirmModel()
        model.trade_no = trade_no
        request = AlipayAipayAgentFulfillmentConfirmRequest()
        request.biz_model = model
        try:
            data = _response(
                self.client.execute(request),
                "alipay_aipay_agent_fulfillment_confirm_response",
            )
            return data.get("code") == "10000"
        except Exception:  # noqa: BLE001 - confirmation is retryable; never expose SDK details
            return False

    def payment_required(
        self, amount: Any, resource_id: str, goods_name: str
    ) -> JSONResponse:
        bill = self.build_payment_needed(
            "EXT_" + uuid.uuid4().hex, amount, resource_id, goods_name
        )
        return JSONResponse(
            {
                "code": "Payment-Needed",
                "out_trade_no": bill["protocol"]["out_trade_no"],
            },
            status_code=402,
            headers={
                "Payment-Needed": base64url_encode(_json(bill)),
                "Cache-Control": "no-store",
            },
        )

    def deliver(
        self,
        payment_proof_b64: str | None,
        *,
        amount: Any,
        resource_id: str,
        goods_name: str,
        create_resource: Callable[[str], Any],
        expected_out_trade_no: str | None = None,
    ) -> JSONResponse:
        """Reusable sync route helper. Invalid payment never invokes the factory.

        Price is captured at billing time; retries honor the persisted amount.
        Only confirmed results are returned, and no proof enters response/logs.
        The factory receives the verified out_trade_no for upstream idempotency.
        """
        try:
            if not payment_proof_b64:
                return self.payment_required(amount, resource_id, goods_name)
            verified = self.verify_payment(payment_proof_b64, expected_out_trade_no)
            if not verified.valid or verified.resource_id != resource_id:
                return self.payment_required(amount, resource_id, goods_name)
            try:
                fulfillment = self.repository.prepare_fulfillment(
                    {
                        "out_trade_no": verified.out_trade_no,
                        "trade_no": verified.trade_no,
                        "expected_amount": verified.amount,
                        "expected_resource_id": resource_id,
                        "create_resource": lambda: create_resource(
                            verified.out_trade_no
                        ),
                    }
                )
            except PaymentRejected:
                return self.payment_required(amount, resource_id, goods_name)
            already_fulfilled = fulfillment["state"] == "FULFILLED"
            if not already_fulfilled:
                if not self.confirm_fulfillment(verified.trade_no):
                    return JSONResponse(
                        {
                            "code": "FULFILLMENT_CONFIRM_FAILED",
                            "message": "请稍后使用同一 Payment-Proof 重试",
                        },
                        status_code=502,
                        headers={"Cache-Control": "no-store", "Retry-After": "5"},
                    )
                self.repository.mark_fulfilled(verified.out_trade_no, verified.trade_no)
            return JSONResponse(
                {
                    "resource_id": resource_id,
                    "content": fulfillment["service_result"],
                    "trade_no": verified.trade_no,
                    "out_trade_no": verified.out_trade_no,
                    "already_fulfilled": already_fulfilled,
                    "fulfillment_confirmed": True,
                },
                headers={
                    "Cache-Control": "no-store",
                    "Payment-Validation": base64url_encode(
                        _json(
                            {
                                "validated": True,
                                "resource_id": resource_id,
                                "trade_no": verified.trade_no,
                                "out_trade_no": verified.out_trade_no,
                                "fulfillment_confirmed": True,
                            }
                        )
                    ),
                },
            )
        except Exception:  # noqa: BLE001 - HTTP boundary also sanitizes caller callbacks
            # Includes DB/generator failures. Keep implementation details and any
            # exception-supplied secrets out of HTTP responses and logs.
            return JSONResponse(
                {"code": "PAYMENT_SERVICE_UNAVAILABLE"},
                status_code=503,
                headers={"Cache-Control": "no-store", "Retry-After": "5"},
            )


def get_ext_pay() -> ExtPay:
    """FastAPI Depends factory; no startup configuration changes are required."""
    return ExtPay(PaymentConfig.from_env())


def build_payment_needed(out_trade_no, amount, resource_id, goods_name) -> dict:
    return get_ext_pay().build_payment_needed(
        out_trade_no, amount, resource_id, goods_name
    )


def verify_payment(payment_proof_b64, expected_out_trade_no=None) -> VerificationResult:
    return get_ext_pay().verify_payment(payment_proof_b64, expected_out_trade_no)


def confirm_fulfillment(trade_no) -> bool:
    return get_ext_pay().confirm_fulfillment(trade_no)
