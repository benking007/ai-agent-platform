# -*- coding: utf-8 -*-
"""用户点数账户、充值与按 token 计费。"""

from __future__ import annotations

import math
import os
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any, Optional

from . import config
from .db import get_conn

DEFAULT_INPUT_PRICE = 1.0
DEFAULT_OUTPUT_PRICE = 2.0
DEFAULT_SIGNUP_BONUS = 10000


def _signup_bonus_points() -> int:
    raw = os.getenv(
        "MYFUND_SIGNUP_BONUS_POINTS",
        str(getattr(config, "MYFUND_SIGNUP_BONUS_POINTS", DEFAULT_SIGNUP_BONUS)),
    )
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_SIGNUP_BONUS


def _ensure_account(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO user_point_account "
        "(user_id, balance, total_granted, updated_at) "
        "VALUES (?, 0, 0, datetime('now'))",
        (int(user_id),),
    )


def _balance_from_conn(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute(
        "SELECT balance FROM user_point_account WHERE user_id = ?", (int(user_id),)
    ).fetchone()
    return int(row["balance"] or 0) if row is not None else 0


def get_balance(user_id: int) -> int:
    """读取账户余额；没有账户的老用户按 0 点处理。"""
    try:
        with get_conn() as conn:
            return _balance_from_conn(conn, user_id)
    except sqlite3.OperationalError:
        # 兼容尚未执行 init_db 的极老库；正式请求会由 lifespan 建表。
        return 0


def _model_prices(conn: sqlite3.Connection, model_key: str) -> tuple[float, float]:
    try:
        row = conn.execute(
            "SELECT price_per_1k_input, price_per_1k_output FROM model WHERE key = ?",
            (str(model_key or ""),),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is None:
        return DEFAULT_INPUT_PRICE, DEFAULT_OUTPUT_PRICE

    def safe_price(value: Any, fallback: float) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return fallback
        return number if math.isfinite(number) and number >= 0 else fallback

    return (
        safe_price(row["price_per_1k_input"], DEFAULT_INPUT_PRICE),
        safe_price(row["price_per_1k_output"], DEFAULT_OUTPUT_PRICE),
    )


def _token_count(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def normalize_usage(usage: Any) -> Optional[dict[str, int]]:
    """把 AgentHarness 的 usage 兼容转换成 input/output token 字段。"""
    if not isinstance(usage, dict):
        return None

    def first_number(*keys: str) -> Optional[int]:
        for key in keys:
            if key not in usage or isinstance(usage[key], bool):
                continue
            try:
                value = int(usage[key])
            except (TypeError, ValueError, OverflowError):
                continue
            if value >= 0:
                return value
        return None

    input_tokens = first_number(
        "input_tokens",
        "inputTokens",
        "tokensInput",
        "prompt_tokens",
        "promptTokens",
        "input",
    )
    output_tokens = first_number(
        "output_tokens",
        "outputTokens",
        "tokensOutput",
        "completion_tokens",
        "completionTokens",
        "output",
    )
    cached_input_tokens = first_number(
        "cached_input_tokens",
        "cachedInputTokens",
        "cached_tokens",
        "prompt_cache_hit_tokens",
    )
    details = usage.get("prompt_tokens_details")
    if cached_input_tokens is None and isinstance(details, dict):
        value = details.get("cached_tokens")
        if not isinstance(value, bool):
            try:
                parsed = int(value)
            except (TypeError, ValueError, OverflowError):
                parsed = -1
            if parsed >= 0:
                cached_input_tokens = parsed
    if input_tokens is None and output_tokens is None:
        return None
    return {
        "input_tokens": input_tokens if input_tokens is not None else 0,
        "output_tokens": output_tokens if output_tokens is not None else 0,
        "cached_input_tokens": (
            cached_input_tokens if cached_input_tokens is not None else 0
        ),
    }


def estimate_usage_tokens(
    usage: Any, prompt: str = "", answer: str = ""
) -> tuple[int, int]:
    """优先使用真实 token；缺失字段按字符数 / 4 估算。"""
    normalized = normalize_usage(usage) or {}
    estimated_input = max(1, len(str(prompt or "")) // 4)
    estimated_output = max(1, len(str(answer or "")) // 4)
    input_tokens = (
        normalized["input_tokens"] if "input_tokens" in normalized else estimated_input
    )
    output_tokens = (
        normalized["output_tokens"]
        if "output_tokens" in normalized
        else estimated_output
    )
    return max(0, int(input_tokens)), max(0, int(output_tokens))


def estimate_usage_tokens_with_cache(
    usage: Any, prompt: str = "", answer: str = ""
) -> tuple[int, int, int]:
    """Return real input/output totals plus the cached subset of real input."""
    input_tokens, output_tokens = estimate_usage_tokens(usage, prompt, answer)
    normalized = normalize_usage(usage) or {}
    cached = min(input_tokens, _token_count(normalized.get("cached_input_tokens")))
    return input_tokens, output_tokens, cached


def aggregate_usage_by_model(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    """Aggregate parent/child usage without applying the billing discount.

    Records may carry ``model`` next to a flat usage object, or expose the
    provider fields directly.  Keeping real and cached tokens separate lets the
    existing 50% discount be applied exactly once at charge time.
    """
    totals: dict[str, dict[str, int]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        raw_usage = record.get("usage")
        usage = normalize_usage(raw_usage if isinstance(raw_usage, dict) else record)
        if usage is None:
            continue
        model = str(record.get("model") or "configured-default").strip()
        model = model or "configured-default"
        item = totals.setdefault(
            model,
            {
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_input_tokens": 0,
                "calls": 0,
            },
        )
        item["input_tokens"] += _token_count(usage.get("input_tokens"))
        item["output_tokens"] += _token_count(usage.get("output_tokens"))
        item["cached_input_tokens"] += min(
            _token_count(usage.get("input_tokens")),
            _token_count(usage.get("cached_input_tokens")),
        )
        item["calls"] += max(1, _token_count(record.get("calls")))
    return totals


def _configured_cache_discount_percent() -> int:
    try:
        from .automation_config import get_automation_config

        return max(0, min(100, int(get_automation_config().cache_discount_percent)))
    except Exception:  # noqa: BLE001 - billing must retain a safe code default
        return 50


def billable_input_tokens(
    input_tokens: int,
    cached_input_tokens: int,
    cache_discount_percent: int,
) -> float:
    """Apply the cache discount without changing the reported real token totals."""
    total = _token_count(input_tokens)
    cached = min(total, _token_count(cached_input_tokens))
    discount = max(0, min(100, _token_count(cache_discount_percent)))
    return float(total - cached) + cached * discount / 100.0


def consume_points(
    user_id: int,
    model_key: str,
    input_tokens: int,
    output_tokens: int,
    ref_id: Optional[str],
    *,
    cached_input_tokens: int = 0,
    cache_discount_percent: int | None = None,
) -> int:
    """按模型价格扣点，余额不低于 0，并返回扣减后的余额。

    ref_id 必填：同一业务引用不会重复扣点。流水 INSERT 成功后才改余额。
    """
    user_id = int(user_id)
    input_tokens = _token_count(input_tokens)
    output_tokens = _token_count(output_tokens)
    cached_input_tokens = min(input_tokens, _token_count(cached_input_tokens))
    discount = (
        _configured_cache_discount_percent()
        if cache_discount_percent is None
        else max(0, min(100, _token_count(cache_discount_percent)))
    )
    ref = str(ref_id).strip() if ref_id is not None else ""
    if not ref:
        raise ValueError("consume_points 需要非空 ref_id")

    with get_conn() as conn:
        _ensure_account(conn, user_id)
        existing = conn.execute(
            "SELECT id FROM user_point_transaction "
            "WHERE user_id = ? AND type = 'consume' AND ref_id = ? LIMIT 1",
            (user_id, ref),
        ).fetchone()
        if existing is not None:
            return _balance_from_conn(conn, user_id)

        price_input, price_output = _model_prices(conn, model_key)
        charged_input = billable_input_tokens(
            input_tokens,
            cached_input_tokens,
            discount,
        )
        points = int(
            round(charged_input / 1000 * price_input)
            + round(output_tokens / 1000 * price_output)
        )
        available = max(0, _balance_from_conn(conn, user_id))
        deduct = min(max(0, points), available)
        cur = conn.execute(
            "INSERT OR IGNORE INTO user_point_transaction "
            "(user_id, delta, type, model_key, tokens_input, tokens_output, points, ref_id) "
            "VALUES (?, ?, 'consume', ?, ?, ?, ?, ?)",
            (
                user_id,
                -deduct,
                str(model_key or "") or None,
                input_tokens,
                output_tokens,
                deduct,
                ref,
            ),
        )
        if cur.rowcount == 0:
            return _balance_from_conn(conn, user_id)
        if deduct:
            conn.execute(
                "UPDATE user_point_account SET balance = CASE "
                "WHEN balance > ? THEN balance - ? ELSE 0 END, "
                "updated_at = datetime('now') WHERE user_id = ?",
                (deduct, deduct, user_id),
            )
        return _balance_from_conn(conn, user_id)


def _grant_signup_with_conn(conn: sqlite3.Connection, user_id: int) -> int:
    user_id = int(user_id)
    _ensure_account(conn, user_id)
    ref_id = f"signup:{user_id}"
    bonus = _signup_bonus_points()
    cur = conn.execute(
        "INSERT OR IGNORE INTO user_point_transaction "
        "(user_id, delta, type, points, ref_id, note) VALUES (?, ?, 'grant', ?, ?, ?)",
        (user_id, bonus, bonus, ref_id, "注册赠送"),
    )
    if cur.rowcount == 0:
        return _balance_from_conn(conn, user_id)
    conn.execute(
        "UPDATE user_point_account SET balance = balance + ?, total_granted = total_granted + ?, "
        "updated_at = datetime('now') WHERE user_id = ?",
        (bonus, bonus, user_id),
    )
    return _balance_from_conn(conn, user_id)


def grant_signup(user_id: int, conn: Optional[sqlite3.Connection] = None) -> int:
    """注册赠送点数；同一用户重复调用不会重复发放。"""
    if conn is not None:
        return _grant_signup_with_conn(conn, user_id)
    with get_conn() as own_conn:
        return _grant_signup_with_conn(own_conn, user_id)


def adjust_points(
    user_id: int,
    delta: int,
    note: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> int:
    """管理员调点，正数充值、负数扣减，返回新余额。"""
    user_id = int(user_id)
    delta = int(delta)

    def apply(owned: sqlite3.Connection) -> int:
        _ensure_account(owned, user_id)
        owned.execute(
            "UPDATE user_point_account SET balance = balance + ?, "
            "total_granted = total_granted + ?, updated_at = datetime('now') "
            "WHERE user_id = ?",
            (delta, max(0, delta), user_id),
        )
        owned.execute(
            "INSERT INTO user_point_transaction "
            "(user_id, delta, type, note) VALUES (?, ?, 'admin_adjust', ?)",
            (user_id, delta, (note or "").strip() or None),
        )
        return _balance_from_conn(owned, user_id)

    if conn is not None:
        return apply(conn)
    with get_conn() as own_conn:
        return apply(own_conn)


def get_point_summary(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    """在已有连接上读取管理员列表所需的余额摘要。"""
    row = conn.execute(
        "SELECT balance, total_granted FROM user_point_account WHERE user_id = ?",
        (int(user_id),),
    ).fetchone()
    return {
        "balance": int(row["balance"] or 0) if row is not None else 0,
        "total_granted": int(row["total_granted"] or 0) if row is not None else 0,
    }


def get_user_point_summary(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    """读取个人中心点数汇总，不把其他用户流水混入统计。"""
    account = get_point_summary(conn, user_id)
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN type = 'consume' THEN ABS(delta) ELSE 0 END), 0) "
        "AS total_consumed, "
        "COALESCE(SUM(CASE WHEN type IN ('grant', 'admin_adjust') AND delta > 0 "
        "THEN delta ELSE 0 END), 0) AS recharge_total "
        "FROM user_point_transaction WHERE user_id = ?",
        (int(user_id),),
    ).fetchone()
    return {
        **account,
        "total_consumed": int(row["total_consumed"] or 0) if row is not None else 0,
        "recharge_total": int(row["recharge_total"] or 0) if row is not None else 0,
    }
