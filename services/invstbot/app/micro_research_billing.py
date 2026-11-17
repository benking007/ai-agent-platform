"""Micro research uses the MyBot token price formula and an idempotent refund.

Usage is accumulated during generation, then settled once, so per-call rounding
does not change the conversation price. Settlement/refund and the account lock
share one transaction. There is no ExpertCall ledger or pending overdraft.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from .db import get_conn, transaction_scope
from .points import (
    _configured_cache_discount_percent, _ensure_account, _lock_account, _user_account_lock,
    consume_points, ensure_points_for_run,
)


def _ref(run_id: str) -> str:
    value = str(run_id)
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value):
        raise ValueError("Invalid micro research run")
    return f"micro-run:{value}"


def _tokens(usage: Mapping, *keys: str) -> int:
    for key in keys:
        if key in usage:
            value = usage[key]
            if isinstance(value, bool):
                return 0
            try:
                return max(0, int(value))
            except (ValueError, TypeError, OverflowError):
                return 0
    return 0


def gate_generation(user_id: int, model_key: str, run_id: str) -> None:
    ensure_points_for_run(user_id, "mybot_local", model_key,
                          reserve=False, ref_id=_ref(run_id))


def _snapshot(conn, user_id: int, ref: str) -> dict:
    charged = conn.execute(
        "SELECT COALESCE(SUM(points),0) AS amount FROM user_point_transaction "
        "WHERE user_id=? AND type='consume' AND ref_id=?", (user_id, ref),
    ).fetchone()
    refund = conn.execute(
        "SELECT delta FROM user_point_transaction WHERE user_id=? "
        "AND type='grant' AND ref_id=? LIMIT 1", (user_id, ref + ":refund"),
    ).fetchone()
    points = int(charged["amount"] or 0)
    refunded = int(refund["delta"] or 0) if refund is not None else 0
    return {"status": "refunded" if refund is not None else "charged",
            "points": points, "refunded_points": refunded,
            "net_points": points - refunded, "ref_id": ref}


def _refund_locked(conn, user_id: int, ref: str) -> dict:
    current = _snapshot(conn, user_id, ref)
    if current["status"] == "refunded":
        return current
    # Even a zero refund is a fence: a cancelled/stale worker may not charge or
    # publish later. Refunds don't increase total_granted (purchased/bonus funds).
    amount = current["points"]
    conn.execute(
        "INSERT INTO user_point_transaction "
        "(user_id,delta,type,points,ref_id,note) VALUES (?,?,'grant',?,?,?)",
        (user_id, amount, amount, ref + ":refund",
         f"微投研生成失败，已退还 {amount} 点" if amount else "微投研生成失败，未扣点"),
    )
    if amount:
        conn.execute(
            "UPDATE user_point_account SET balance=balance+?,updated_at=datetime('now') "
            "WHERE user_id=?", (amount, user_id),
        )
    return _snapshot(conn, user_id, ref)


def refund_generation(user_id: int, run_id: str) -> dict:
    ref = _ref(run_id)
    with _user_account_lock(user_id):
        with transaction_scope() as conn:
            _ensure_account(conn, user_id)
            _lock_account(conn, user_id)
            return _refund_locked(conn, user_id, ref)


def settle_generation(user_id: int, model_key: str, run_id: str,
                      usage: Mapping, *, success: bool,
                      cache_discount_percent: int | None = None) -> dict:
    """Record exact aggregated usage; failed generations end with net zero."""
    ref = _ref(run_id)
    inputs = _tokens(usage, "input_tokens", "prompt_tokens")
    outputs = _tokens(usage, "output_tokens", "completion_tokens")
    cached = min(inputs, _tokens(usage, "cached_input_tokens", "cached_tokens"))
    # Optional configuration fallback must happen before the ledger transaction;
    # a caught configuration-table error must not mark that transaction aborted.
    discount = (_configured_cache_discount_percent() if cache_discount_percent is None
                else cache_discount_percent)
    with _user_account_lock(user_id):
        with transaction_scope() as conn:
            _ensure_account(conn, user_id)
            _lock_account(conn, user_id)
            if _snapshot(conn, user_id, ref)["status"] == "refunded":
                if success:
                    raise RuntimeError("Generation was already cancelled/refunded")
                return _snapshot(conn, user_id, ref)
            if not success:
                # Failed runs are free. Usage stays in the private run record;
                # any already-settled debit (e.g. a crash before passing the
                # publish gate) is returned here, exactly once.
                return _refund_locked(conn, user_id, ref)
            if inputs or outputs:
                consume_points(user_id, model_key, inputs, outputs, ref,
                               cached_input_tokens=cached, cache_discount_percent=discount,
                               allow_overdraft=False,
                               note="微投研应用生成")
            return _snapshot(conn, user_id, ref)


def generation_billing(user_id: int, run_id: str) -> dict:
    with get_conn() as conn:
        return _snapshot(conn, user_id, _ref(run_id))
