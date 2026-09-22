"""Public PHP-compatible payment callbacks; ledger and order commit atomically."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
import unicodedata
from decimal import Decimal, InvalidOperation
from urllib.parse import unquote_to_bytes

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse
from starlette.concurrency import run_in_threadpool

from .db import get_conn
from .points import _ensure_account, _lock_account

router = APIRouter(prefix="/api", tags=["payment"])
logger = logging.getLogger(__name__)
SUCCESS = "操作成功"
SIGN_FAILED = "签名验证失败!"
FIELDS = ("money", "title", "ordernum", "ex")
MAX_BODY = 16 * 1024
MAX_BIGINT = 2**63 - 1
MAX_USER_REF_LENGTH = 191  # Match user.username VARCHAR(191).
# Existing user_point_transaction.points is MySQL INT, not BIGINT.
MAX_POINTS = 2**31 - 1
NUMERIC_PREFIX = re.compile(
    r"^[\t\n\r\v\f ]*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)"
)


def verify_signature(token: str, payload: dict[str, str]) -> bool:
    """Hash original strings, including original GBK bytes via surrogateescape."""
    if not token or any(key not in payload for key in (*FIELDS, "sign")):
        return False
    raw = token + "".join(payload[key] for key in FIELDS)
    expected = hashlib.md5(raw.encode("utf-8", "surrogateescape")).hexdigest()
    return hmac.compare_digest(
        expected.encode("ascii"), payload["sign"].encode("utf-8", "surrogateescape")
    )


def php_intval(raw: str) -> int:
    """PHP decimal numeric prefix, truncation toward zero and signed 64-bit bounds."""
    match = NUMERIC_PREFIX.match(raw)
    if not match:
        return 0
    try:
        number = Decimal(match[1])
        return int(max(Decimal(-MAX_BIGINT - 1), min(Decimal(MAX_BIGINT), number)))
    except InvalidOperation:
        return 0


def convert_money(raw: str, unit: str, rate: int) -> tuple[Decimal, int]:
    amount = php_intval(raw)
    yuan = Decimal(amount) / (100 if unit == "fen" else 1)
    points = int(yuan * rate)
    if amount <= 0 or yuan > Decimal("9999999999.99") or not 0 < points <= MAX_POINTS:
        raise ValueError("invalid_amount")
    return yuan, points


def resolve_user_ref(conn, raw: str) -> int | None:
    """Resolve original ex bytes; ASCII digits are IDs and never usernames."""
    if not raw or len(raw) > MAX_USER_REF_LENGTH * 4:
        return None
    try:
        original = raw.encode("utf-8", "surrogateescape")
        try:
            decoded = original.decode("utf-8")
        except UnicodeDecodeError:
            decoded = original.decode("gbk")
    except UnicodeError:
        return None
    if not 0 < len(decoded) <= MAX_USER_REF_LENGTH or any(
        unicodedata.category(char) == "Cc" for char in decoded
    ):
        return None
    if re.fullmatch(r"[0-9]+", decoded):
        if len(decoded) > 19 or not 0 < int(decoded) <= MAX_BIGINT:
            return None
        sql, value = "SELECT id FROM user WHERE id = ?", int(decoded)
    else:
        sql, value = "SELECT id FROM user WHERE username = ?", decoded
    try:
        user = conn.execute(sql, (value,)).fetchone()
        return int(user["id"]) if user is not None else None
    except Exception:  # noqa: BLE001 - unresolved references follow unknown_user contract
        return None


def _safe_text(raw: str) -> str:
    return raw.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _log(payload: dict[str, str], status: str, **details) -> None:
    record = {
        "event": "payment_callback",
        "ordernum": _safe_text(payload.get("ordernum", ""))[:191],
        "money_raw": _safe_text(payload.get("money", ""))[:64],
        "status": status,
        **details,
    }
    level = (
        logging.INFO
        if status in {"credited", "duplicate", "probe"}
        else logging.WARNING
    )
    logger.log(level, json.dumps(record, ensure_ascii=True))


def _replay_pending_after_credit(user_id: int) -> None:
    """入账提交后再补扣；失败不得影响回调成功应答。"""
    from .pending_charges import replay_pending_charges

    replay_pending_charges(int(user_id))


def _valid_order_ref(payload: dict[str, str]) -> bool:
    ref = payload.get("ordernum", "")
    # Whitespace/control characters cannot safely identify a ledger reference.
    return (
        0 < len(ref) <= 191
        and ref == ref.strip()
        and all(ord(char) >= 32 and not 0xDC80 <= ord(char) <= 0xDCFF for char in ref)
    )


def _audit_ordernum(payload: dict[str, str]) -> str:
    """Stable key for verified-but-unusable order numbers (empty, too long, dirty)."""
    digest = hashlib.sha256(
        "\0".join(payload.get(key, "") for key in (*FIELDS, "sign")).encode(
            "utf-8", "surrogateescape"
        )
    ).hexdigest()
    return f"invalid:{digest[:40]}"


_PERSIST_RETRY_ATTEMPTS = 4
_RETRYABLE_LOCK_CODES = {1205, 1213}


def _is_retryable_persist_error(exc: BaseException) -> bool:
    """Deadlock / lock wait must replay the whole callback transaction."""
    args = getattr(exc, "args", ())
    code = args[0] if args else None
    if isinstance(code, int) and code in _RETRYABLE_LOCK_CODES:
        return True
    text = " ".join(str(part) for part in args).lower()
    return (
        "deadlock" in text
        or "lock wait timeout" in text
        or "database is locked" in text
    )


def _run_persist(fn, *args):
    """Replay a complete persist transaction after InnoDB rolls back a deadlock."""
    for attempt in range(_PERSIST_RETRY_ATTEMPTS):
        try:
            return fn(*args)
        except Exception as exc:
            if (
                not _is_retryable_persist_error(exc)
                or attempt + 1 >= _PERSIST_RETRY_ATTEMPTS
            ):
                raise
            logger.warning(
                "payment persist retry attempt=%s/%s error_type=%s",
                attempt + 1,
                _PERSIST_RETRY_ATTEMPTS,
                type(exc).__name__,
            )
            time.sleep(0.05 * (2**attempt))
    raise RuntimeError("payment persist retry exhausted")


def _persist_invalid_payload(payload: dict[str, str]) -> None:
    """Audit a verified callback that cannot be credited; never grant points."""
    ref = _audit_ordernum(payload)
    raw_payload = json.dumps(payload, ensure_ascii=True)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO payment_order (ordernum, money_raw, title, status, raw_payload) "
            "VALUES (?, ?, ?, 'invalid_payload', ?) "
            "ON CONFLICT(ordernum) DO UPDATE SET "
            "money_raw = excluded.money_raw, title = excluded.title, "
            "raw_payload = excluded.raw_payload, status = 'invalid_payload', "
            "updated_at = datetime('now')",
            (
                ref,
                _safe_text(payload.get("money", ""))[:64],
                _safe_text(payload.get("title", ""))[:191],
                raw_payload,
            ),
        )


def _persist(payload: dict[str, str], verified: bool) -> tuple[str, int | None]:
    """Order upsert obtains a write lock before any reads (also under InnoDB RR).

    Unauthenticated failures can create audit rows but cannot overwrite existing
    orders. A later authenticated callback can replace a sign_failed row.
    No foreign key to user: payment evidence must survive account deletion.
    Returns (status, credited_user_id) so post-credit replay does not open
    another payment-module connection.
    """
    ref = payload["ordernum"]
    raw_payload = json.dumps(payload, ensure_ascii=True)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO payment_order (ordernum, money_raw, title, status, raw_payload) "
            "VALUES (?, ?, ?, 'sign_failed', ?) "
            "ON CONFLICT(ordernum) DO UPDATE SET ordernum = payment_order.ordernum",
            (
                ref,
                _safe_text(payload.get("money", ""))[:64],
                _safe_text(payload.get("title", ""))[:191],
                raw_payload,
            ),
        )
        order = conn.execute(
            "SELECT * FROM payment_order WHERE ordernum = ?", (ref,)
        ).fetchone()
        if not verified:
            return "sign_failed", None
        if order["status"] in {"credited", "duplicate"}:
            conn.execute(
                "UPDATE payment_order SET status = 'duplicate', updated_at = datetime('now') "
                "WHERE id = ?",
                (order["id"],),
            )
            return "duplicate", None

        unit = os.getenv("MYFUND_PAY_MONEY_UNIT", "yuan")
        rate_raw = os.getenv("MYFUND_PAY_POINTS_PER_YUAN", "200")
        if unit not in {"yuan", "fen"} or not re.fullmatch(r"[0-9]{1,10}", rate_raw):
            raise ValueError("invalid payment conversion configuration")
        rate = int(rate_raw)
        if not 0 < rate <= MAX_POINTS:
            raise ValueError("invalid payment conversion configuration")

        yuan, points, user_id = None, None, None
        try:
            yuan, points = convert_money(payload["money"], unit, rate)
            status = "unknown_user"
        except ValueError:
            status = "invalid_amount"
        if status != "invalid_amount":
            user_id = resolve_user_ref(conn, payload["ex"])
            if user_id is not None:
                _ensure_account(conn, user_id)
                _lock_account(conn, user_id)
                existing = conn.execute(
                    "SELECT id FROM user_point_transaction "
                    "WHERE user_id = ? AND type = 'grant' AND ref_id = ?",
                    (user_id, ref),
                ).fetchone()
                status = "duplicate" if existing is not None else "credited"
                if existing is None:
                    # Plain INSERT: do not silently ignore overflow/FK errors.
                    conn.execute(
                        "INSERT INTO user_point_transaction "
                        "(user_id, delta, type, points, ref_id, note) "
                        "VALUES (?, ?, 'grant', ?, ?, '支付平台充值')",
                        (user_id, points, points, ref),
                    )
                    changed = conn.execute(
                        "UPDATE user_point_account SET balance = balance + ?, "
                        "total_granted = total_granted + ?, updated_at = datetime('now') "
                        "WHERE user_id = ? AND balance <= ? AND total_granted <= ?",
                        (
                            points,
                            points,
                            user_id,
                            MAX_BIGINT - points,
                            MAX_BIGINT - points,
                        ),
                    )
                    if changed.rowcount != 1:
                        raise OverflowError("point account capacity exceeded")
        conn.execute(
            "UPDATE payment_order SET user_id = ?, money_raw = ?, money_yuan = ?, "
            "title = ?, points = ?, status = ?, raw_payload = ?, "
            "updated_at = datetime('now') WHERE id = ?",
            (
                user_id,
                _safe_text(payload["money"])[:64],
                str(yuan) if yuan is not None else None,
                _safe_text(payload["title"])[:191],
                points,
                status,
                raw_payload,
                order["id"],
            ),
        )
        return status, user_id


async def _read_payload(request: Request) -> dict[str, str]:
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != (
        "application/x-www-form-urlencoded"
    ):
        raise ValueError("expected form body")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            raise ValueError("form body too large")

    async def receive():
        return {"type": "http.request", "body": bytes(body), "more_body": False}

    # Use the required framework form parser. Supplement it with lossless field
    # strings because Starlette unquote_plus replaces undecodable GBK bytes.
    form = await Request(request.scope, receive).form()
    payload = {}
    for part in bytes(body).split(b"&"):
        name, _, value = part.partition(b"=")
        key = unquote_to_bytes(name.replace(b"+", b" ")).decode("utf-8", "replace")
        if key not in (*FIELDS, "sign"):
            continue  # Do not persist arbitrary fields, especially a submitted token.
        if key in payload or key not in form:
            raise ValueError("ambiguous form field")
        payload[key] = unquote_to_bytes(value.replace(b"+", b" ")).decode(
            "utf-8", "surrogateescape"
        )
    return payload


@router.get("/pay/callback", response_class=PlainTextResponse)
def payment_probe():
    _log({}, "probe")
    return PlainTextResponse(os.getenv("MYFUND_PAY_GATEWAY_PROBE", "pay.1234500000.cn"))


@router.post("/pay/callback", response_class=PlainTextResponse)
async def payment_callback(request: Request):
    payload: dict[str, str] = {}
    status = "sign_failed"
    details = {}
    try:
        token = os.getenv("MYFUND_PAY_TOKEN", "")
        if not token:
            details["reason"] = "MYFUND_PAY_TOKEN missing or empty"
        try:
            payload = await _read_payload(request)
        except ValueError:
            details["payload_error"] = "malformed or oversized form"
            return PlainTextResponse(SIGN_FAILED)
        verified = verify_signature(token, payload)
        if not _valid_order_ref(payload):
            if not verified:
                status = "sign_failed"
                return PlainTextResponse(SIGN_FAILED)
            try:
                await run_in_threadpool(_run_persist, _persist_invalid_payload, payload)
            except Exception as exc:  # noqa: BLE001 - retry contract on audit failure
                details["error_type"] = type(exc).__name__
                details["persistence_failed"] = True
                status = "processing_error"
                return PlainTextResponse("处理失败，请重试", status_code=503)
            status = "invalid_payload"
            return PlainTextResponse("处理失败，请重试", status_code=503)
        try:
            persist_result = await run_in_threadpool(
                _run_persist, _persist, payload, verified
            )
            status, credited_user_id = persist_result
        except Exception as exc:  # noqa: BLE001 - preserve callback/retry contract on DB failure
            # Log the class only: driver errors can include SQL parameters.
            details["error_type"] = type(exc).__name__
            details["persistence_failed"] = True
            if not verified:
                return PlainTextResponse(SIGN_FAILED)
            status = "processing_error"
            return PlainTextResponse("处理失败，请重试", status_code=503)
        if status == "credited" and verified and credited_user_id is not None:
            try:
                await run_in_threadpool(
                    _replay_pending_after_credit, int(credited_user_id)
                )
            except Exception as exc:
                details["replay_error_type"] = type(exc).__name__
                logger.exception("pending charge replay after payment failed")
        return PlainTextResponse(SUCCESS if verified else SIGN_FAILED)
    finally:
        _log(payload, status, **details)
