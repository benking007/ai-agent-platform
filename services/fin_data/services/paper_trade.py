#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
paper trade / paper portfolio 模拟交易服务。

基于本地 SQLite：
- market_calendar
- paper_strategy_runs
- paper_positions
- paper_trades
- paper_position_snapshots
- paper_position_signals
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, date, timedelta, timezone
from typing import Optional

from core.db import get_connection
from services.realtime_quotes import fetch_realtime_quotes

BEIJING_TZ = timezone(timedelta(hours=8))
STRATEGY_NAME = "low-position-pick"
STRATEGY_VERSION = "v3.2.1"
BENCHMARK_SYMBOL = "sh000300"


def _now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _today_str() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d")


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _workspace_root() -> str:
    env = os.environ.get("WORKSPACE_ROOT")
    if env:
        return os.path.abspath(env)
    openclaw_home = os.environ.get("OPENCLAW_HOME")
    if openclaw_home:
        return os.path.join(os.path.abspath(openclaw_home), "workspace")
    # 从 extensions/fin-data/ 推导: 上两级即 openclaw home
    return os.path.abspath(os.path.join(_project_root(), "..", "..", "workspace"))


def _low_position_script() -> str:
    return os.path.join(_workspace_root(), "skills", "low-position-pick", "low_position_pick.py")


def normalize_stock_code(code: str) -> str:
    if not code:
        return ""
    code = str(code).strip().upper()
    for prefix in ("SH", "SZ", "BJ"):
        if code.startswith(prefix):
            return code[2:]
    if code.endswith(".SH") or code.endswith(".SZ") or code.endswith(".BJ"):
        return code.split(".")[0]
    return code


def to_realtime_symbol(code: str) -> str:
    code = normalize_stock_code(code)
    if code.startswith(("60", "68")):
        return f"sh{code}"
    if code.startswith(("00", "30")):
        return f"sz{code}"
    if code.startswith(("43", "83", "92")):
        return f"bj{code}"
    return code.lower()


def is_trade_day(market: str, target_date: str) -> bool:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT is_trade_day FROM market_calendar WHERE market = ? AND trade_date = ?",
            (market, target_date),
        ).fetchone()
        if row is None:
            # 兜底：周一到周五为交易日
            d = datetime.strptime(target_date, "%Y-%m-%d").date()
            return d.weekday() < 5
        return bool(row["is_trade_day"])
    finally:
        conn.close()


def next_trade_day(market: str, target_date: str) -> str:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT trade_date FROM market_calendar WHERE market = ? AND trade_date > ? AND is_trade_day = 1 ORDER BY trade_date ASC LIMIT 1",
            (market, target_date),
        ).fetchone()
        if row:
            return row["trade_date"]
    finally:
        conn.close()

    d = datetime.strptime(target_date, "%Y-%m-%d").date()
    while True:
        d = d + timedelta(days=1)
        if d.weekday() < 5:
            return d.strftime("%Y-%m-%d")


def get_stock_price(symbol: str) -> dict:
    rt_symbol = to_realtime_symbol(symbol)
    data = fetch_realtime_quotes([rt_symbol])
    items = (data or {}).get("items", [])
    if not items:
        return {"ok": False, "symbol": symbol, "reason": "no quote", "source": "realtime"}
    item = items[0]
    price = item.get("last") or item.get("price")
    if price in (None, ""):
        return {"ok": False, "symbol": symbol, "reason": "empty price", "source": "realtime"}
    return {
        "ok": True,
        "symbol": normalize_stock_code(item.get("code") or symbol),
        "price": float(price),
        "trade_time": item.get("time") or _now_iso(),
        "source": "realtime",
    }


def get_stock_prices(symbols: list[str]) -> dict[str, dict]:
    normalized = []
    rt_to_normalized = {}
    for symbol in symbols:
        norm = normalize_stock_code(symbol)
        if not norm:
            continue
        rt_symbol = to_realtime_symbol(norm)
        rt_to_normalized[rt_symbol] = norm
        normalized.append(rt_symbol)
    if not normalized:
        return {}

    data = fetch_realtime_quotes(normalized)
    items = (data or {}).get("items", [])
    results: dict[str, dict] = {}
    for item in items:
        rt_symbol = (item.get("symbol") or "").strip()
        norm = normalize_stock_code(item.get("code") or rt_to_normalized.get(rt_symbol) or rt_symbol)
        price = item.get("last") or item.get("price")
        if price in (None, ""):
            results[norm] = {"ok": False, "symbol": norm, "reason": "empty price", "source": "realtime"}
            continue
        results[norm] = {
            "ok": True,
            "symbol": norm,
            "price": float(price),
            "trade_time": item.get("time") or _now_iso(),
            "source": "realtime",
        }
    for rt_symbol, norm in rt_to_normalized.items():
        results.setdefault(norm, {"ok": False, "symbol": norm, "reason": "no quote", "source": "realtime"})
    return results


def get_benchmark_price(symbol: str = BENCHMARK_SYMBOL) -> dict:
    data = fetch_realtime_quotes([symbol])
    items = (data or {}).get("items", [])
    if not items:
        return {"ok": False, "symbol": symbol, "reason": "no quote", "source": "realtime"}
    item = items[0]
    price = item.get("last") or item.get("price")
    if price in (None, ""):
        return {"ok": False, "symbol": symbol, "reason": "empty price", "source": "realtime"}
    return {"ok": True, "symbol": symbol, "price": float(price), "trade_time": _now_iso(), "source": "realtime"}


def run_low_position_pick(trade_date: str) -> dict:
    script = _low_position_script()
    script_dir = os.path.dirname(script)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import importlib.util

    spec = importlib.util.spec_from_file_location("low_position_pick", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    result = mod.run_screen(date=trade_date)
    report = mod.generate_report(result)
    os.makedirs(mod.OUTPUT_DIR, exist_ok=True)
    outfile = os.path.join(mod.OUTPUT_DIR, f"low_position_pick_boss_v3_2_1_paper_{datetime.now():%Y%m%d_%H%M}.md")
    with open(outfile, "w", encoding="utf-8") as f:
        f.write(report)
    result["report_path"] = outfile
    return result


def create_strategy_run(
    trade_date: str,
    result: dict,
    strategy_name: str = STRATEGY_NAME,
    strategy_version: str = STRATEGY_VERSION,
) -> int:
    """Insert a paper_strategy_runs row.

    The strategy_name / strategy_version default to the built-in
    `low-position-pick` to keep the original `execute_weekly_run_and_buy()`
    pipeline byte-identical. External strategies (red-k-pick, garp, …)
    pass their own identity in via the new keyword args.
    """
    conn = get_connection()
    try:
        now = _now_iso()
        cur = conn.execute(
            """
            INSERT INTO paper_strategy_runs (
                strategy_name, strategy_version, run_time, trade_date, is_trade_day, status,
                core_count, watch_count, skipped_count, report_path, raw_result_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                strategy_name,
                strategy_version,
                now,
                trade_date,
                1,
                "success",
                len(result.get("core", [])),
                len(result.get("watch", [])),
                0,
                result.get("report_path"),
                json.dumps(result, ensure_ascii=False),
                now,
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_open_position_by_symbol(
    symbol: str,
    strategy_name: Optional[str] = None,
) -> Optional[dict]:
    """查找某只票的在途持仓。strategy_name 不传则不限策略。

    NOTE: 不要用 ``status IN ('open','pending_sell')`` —— db.py 的 ``_adapt_sql``
    wrapper 会把 IN 内的字面量逗号误识别（与 pymysql 的 % 转义冲突），整条
    WHERE 静默不命中。展开成 ``(status = ? OR status = ?)`` 走标准占位符
    路径稳妥；本文件其余 5 处 IN 子句已统一替换。
    """
    conn = get_connection()
    try:
        sql = "SELECT * FROM paper_positions WHERE symbol = ? AND (status = ? OR status = ?)"
        params: list = [normalize_stock_code(symbol), "open", "pending_sell"]
        if strategy_name:
            sql += " AND strategy_name = ?"
            params.append(strategy_name)
        sql += " ORDER BY id DESC LIMIT 1"
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def count_open_positions(strategy_name: Optional[str] = None) -> int:
    """统计在途持仓数量。strategy_name 不传则返回全策略合计。

    NOTE: 必须用占位符传 'open' / 'pending_sell'，不能写字面量。
    db_connection.py 的 _adapt_sql 会把 'open' 这种 SQL 保留字加反引号，
    导致 ``WHERE status='open'`` 变 ``WHERE status='`open`'`` 而静默失配。
    """
    conn = get_connection()
    try:
        sql = "SELECT count(*) FROM paper_positions WHERE (status = ? OR status = ?)"
        params: list = ["open", "pending_sell"]
        if strategy_name:
            sql += " AND strategy_name = ?"
            params.append(strategy_name)
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def record_signal(run_id: int, signal: dict, action: str, position_id: int | None = None, remark: str | None = None) -> None:
    conn = get_connection()
    try:
        now = _now_iso()
        conn.execute(
            """
            INSERT INTO paper_position_signals (
                strategy_run_id, position_id, symbol, stock_name, pool_type, signal_time,
                action, signal_score, raw_signal_json, remark, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                position_id,
                normalize_stock_code(signal.get("code")),
                signal.get("name"),
                signal.get("pool_type"),
                now,
                action,
                signal.get("score"),
                json.dumps(signal, ensure_ascii=False),
                remark,
                now,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def create_position(
    run_id: int,
    signal: dict,
    price_result: dict,
    benchmark_result: dict | None = None,
    strategy_name: str = STRATEGY_NAME,
    strategy_version: str = STRATEGY_VERSION,
    quantity: int = 100,
    planned_hold_days: int = 30,
    buy_time: str | None = None,
) -> int:
    """Insert a paper_positions row + matching paper_trades + signals row.

    Defaults preserve the original `low-position-pick` behavior bit-for-bit:
    100-share lots, 30-day planned sell, strategy identity from module
    constants. External callers (red-k-pick / stock-tracker / garp) pass
    their own values in.

    `buy_time` lets the caller pin the buy at the actual decision moment
    (e.g. 14:50 of trade day) when it differs from `price_result.trade_time`.
    """
    conn = get_connection()
    try:
        now = buy_time or price_result.get("trade_time") or _now_iso()
        d = datetime.strptime(now[:10], "%Y-%m-%d").date()
        planned_sell_date = (d + timedelta(days=planned_hold_days)).strftime("%Y-%m-%d")
        cur = conn.execute(
            """
            INSERT INTO paper_positions (
                strategy_run_id, strategy_name, strategy_version, pool_type, symbol, stock_name,
                buy_signal_time, buy_time, buy_price, quantity, planned_sell_date,
                latest_price, latest_return_rate, max_return_rate, min_return_rate,
                signal_count, last_signal_time, benchmark_code, benchmark_buy_value,
                status, price_source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                strategy_name,
                strategy_version,
                signal.get("pool_type"),
                normalize_stock_code(signal.get("code")),
                signal.get("name"),
                now,
                now,
                price_result["price"],
                quantity,
                planned_sell_date,
                price_result["price"],
                0.0,
                0.0,
                0.0,
                1,
                now,
                (benchmark_result or {}).get("symbol", BENCHMARK_SYMBOL),
                (benchmark_result or {}).get("price"),
                "open",
                price_result.get("source"),
                now,
                now,
            ),
        )
        position_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO paper_trades (
                position_id, side, symbol, stock_name, trade_time, price, quantity, amount, price_source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                position_id,
                "buy",
                normalize_stock_code(signal.get("code")),
                signal.get("name"),
                now,
                price_result["price"],
                quantity,
                price_result["price"] * quantity,
                price_result.get("source"),
                now,
            ),
        )
        conn.execute(
            """
            INSERT INTO paper_position_signals (
                strategy_run_id, position_id, symbol, stock_name, pool_type, signal_time,
                action, signal_score, raw_signal_json, remark, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                position_id,
                normalize_stock_code(signal.get("code")),
                signal.get("name"),
                signal.get("pool_type"),
                now,
                "bought",
                signal.get("score"),
                json.dumps(signal, ensure_ascii=False),
                None,
                now,
            ),
        )
        conn.commit()
        return position_id
    finally:
        conn.close()


def import_external_position(
    *,
    strategy_name: str,
    strategy_version: str,
    trade_date: str,
    symbol: str,
    stock_name: str,
    buy_price: float,
    quantity: int,
    pool_type: str = "core",
    buy_time: str | None = None,
    benchmark_code: str = BENCHMARK_SYMBOL,
    planned_hold_days: int = 30,
    signal: dict | None = None,
    run_id: int | None = None,
) -> dict:
    """Bridge entry-point for external strategies (stock-tracker / red-k-pick / garp …).

    Resolves a strategy_run row (creates one if `run_id` is not supplied or
    no run yet exists for this strategy on this trade_date — last-write-wins
    semantics; callers usually pass `run_id` from a prior `import_strategy_run`
    call to group multiple positions under one run).

    Refuses to double-create a position that's already `open` for the same
    (strategy_name, symbol) — returns the existing row's id with `created=False`.

    Pricing: this entry-point does NOT call realtime quotes; the caller
    decides the buy_price (closing price, decision-moment price, etc.).
    The benchmark is also a code (e.g. sh000300) — the snapshot worker fills
    `benchmark_buy_value` later when it runs.
    """
    norm = normalize_stock_code(symbol)
    if not norm:
        raise ValueError("symbol cannot be empty")
    if buy_price is None or float(buy_price) <= 0:
        raise ValueError("buy_price must be > 0")
    if quantity is None or int(quantity) <= 0:
        raise ValueError("quantity must be > 0")

    # Dedup: same (strategy, symbol) already open → return existing.
    existing = get_open_position_by_symbol(norm, strategy_name=strategy_name)
    if existing:
        return {"created": False, "position_id": existing["id"], "reason": "already open"}

    # Resolve strategy_run: caller-supplied id wins; else look up today's run;
    # else create a thin placeholder run so paper_positions FK + reporting
    # groupings keep working.
    if run_id is None:
        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT id FROM paper_strategy_runs
                WHERE strategy_name = ? AND strategy_version = ? AND trade_date = ?
                ORDER BY id DESC LIMIT 1
                """,
                (strategy_name, strategy_version, trade_date),
            ).fetchone()
            run_id = row["id"] if row else None
        finally:
            conn.close()
        if run_id is None:
            run_id = create_strategy_run(
                trade_date,
                {"core": [], "watch": [], "report_path": None, "imported": True},
                strategy_name=strategy_name,
                strategy_version=strategy_version,
            )

    sig = dict(signal or {})
    sig.setdefault("code", norm)
    sig.setdefault("name", stock_name)
    sig.setdefault("pool_type", pool_type)

    price_result = {
        "ok": True,
        "price": float(buy_price),
        "trade_time": buy_time or _now_iso(),
        "source": "imported",
    }
    benchmark_result = {"symbol": benchmark_code, "price": None}

    pos_id = create_position(
        run_id=run_id,
        signal=sig,
        price_result=price_result,
        benchmark_result=benchmark_result,
        strategy_name=strategy_name,
        strategy_version=strategy_version,
        quantity=int(quantity),
        planned_hold_days=int(planned_hold_days),
        buy_time=buy_time,
    )
    return {"created": True, "position_id": pos_id, "run_id": run_id}


def close_external_position(
    position_id: int,
    *,
    sell_price: float,
    sell_time: str | None = None,
    close_reason: str = "external close",
    quantity: int | None = None,
) -> dict:
    """External-strategy counterpart to `close_due_positions` for a single row.

    No business-logic checks (T+1, planned_sell_date, etc.) — the caller
    has already decided to sell. Refuses to operate on rows that are not
    `open`.

    If `quantity` is provided and is smaller than the current holding quantity,
    record a sell trade for that size and keep the remaining position open.
    """
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT id, status, symbol, stock_name, quantity, buy_price, buy_time,
                   strategy_name, max_return_rate, min_return_rate, remark
            FROM paper_positions WHERE id = ?
            """,
            (position_id,),
        ).fetchone()
        if row is None:
            return {"closed": False, "reason": "not found"}
        if row["status"] != "open":
            return {"closed": False, "reason": f"status={row['status']}"}

        now = sell_time or _now_iso()
        bp = float(row["buy_price"])
        sp = float(sell_price)
        qty = int(row["quantity"])
        if qty <= 0:
            return {"closed": False, "reason": "quantity<=0"}
        sell_qty = qty if quantity is None else int(quantity)
        if sell_qty <= 0:
            return {"closed": False, "reason": "sell quantity<=0"}
        if sell_qty > qty:
            sell_qty = qty
        remaining_qty = qty - sell_qty
        return_rate_decimal = (sp - bp) / bp if bp > 0 else 0.0
        return_rate_pct = round(return_rate_decimal * 100, 4)
        sell_amount = round(sp * sell_qty, 4)
        # holding_days uses the buy_time stored on the row.
        try:
            d_buy = datetime.strptime((row["buy_time"] or now)[:10], "%Y-%m-%d").date()
            d_sell = datetime.strptime(now[:10], "%Y-%m-%d").date()
            holding_days = (d_sell - d_buy).days
        except Exception:
            holding_days = 0

        if remaining_qty > 0:
            max_return = max(float(row["max_return_rate"] or 0), return_rate_decimal)
            min_return = min(float(row["min_return_rate"] or 0), return_rate_decimal)
            old_remark = (row["remark"] or "").strip()
            new_remark = close_reason if not old_remark else f"{old_remark}; {close_reason}"
            conn.execute(
                """
                UPDATE paper_positions
                SET quantity = ?, latest_price = ?, latest_return_rate = ?,
                    max_return_rate = ?, min_return_rate = ?, holding_days = ?,
                    remark = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    remaining_qty,
                    sp,
                    return_rate_decimal,
                    max_return,
                    min_return,
                    holding_days,
                    new_remark[:500],
                    now,
                    position_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE paper_positions
                SET status = ?, sell_signal_time = ?, sell_time = ?, sell_price = ?,
                    sell_amount = ?, holding_days = ?, latest_price = ?,
                    latest_return_rate = ?, close_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    "closed",
                    now,
                    now,
                    sp,
                    sell_amount,
                    holding_days,
                    sp,
                    return_rate_decimal,
                    close_reason,
                    now,
                    position_id,
                ),
            )
        conn.execute(
            """
            INSERT INTO paper_trades (
                position_id, side, symbol, stock_name, trade_time, price, quantity, amount, price_source, remark, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                position_id,
                "sell",
                row["symbol"],
                row["stock_name"],
                now,
                sp,
                sell_qty,
                sell_amount,
                "imported",
                close_reason,
                now,
            ),
        )
        conn.commit()
        if remaining_qty > 0:
            return {
                "closed": False,
                "partial_closed": True,
                "position_id": position_id,
                "sell_price": sp,
                "sell_quantity": sell_qty,
                "remaining_quantity": remaining_qty,
                "return_rate": return_rate_pct,
                "return_rate_pct": return_rate_pct,
                "holding_days": holding_days,
            }
        return {
            "closed": True,
            "position_id": position_id,
            "sell_price": sp,
            "sell_quantity": sell_qty,
            "return_rate": return_rate_pct,
            "return_rate_pct": return_rate_pct,
            "holding_days": holding_days,
        }
    finally:
        conn.close()


def execute_weekly_run_and_buy(trade_date: str, dry_run: bool = False) -> dict:
    if not is_trade_day("ashare", trade_date):
        return {"ok": False, "message": f"{trade_date} is not trade day"}

    result = run_low_position_pick(trade_date)
    run_id = create_strategy_run(trade_date, result)

    bought_count = 0
    skipped_existing_count = 0
    skipped_no_price_count = 0
    failed_count = 0

    candidates = []
    for item in result.get("core", []):
        s = dict(item)
        s["pool_type"] = "core"
        candidates.append(s)
    for item in result.get("watch", []):
        s = dict(item)
        s["pool_type"] = "watch"
        candidates.append(s)

    benchmark = get_benchmark_price(BENCHMARK_SYMBOL)

    for signal in candidates:
        existing = get_open_position_by_symbol(signal.get("code"))
        if existing:
            record_signal(run_id, signal, "skipped_existing_position", position_id=existing["id"])
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE paper_positions SET signal_count = signal_count + 1, last_signal_time = ?, updated_at = ? WHERE id = ?",
                    (_now_iso(), _now_iso(), existing["id"]),
                )
                conn.commit()
            finally:
                conn.close()
            skipped_existing_count += 1
            continue

        price_result = get_stock_price(signal.get("code"))
        if not price_result.get("ok"):
            record_signal(run_id, signal, "ignored_no_price", remark=price_result.get("reason"))
            skipped_no_price_count += 1
            continue

        if dry_run:
            skipped_no_price_count += 1
            continue

        try:
            create_position(run_id, signal, price_result, benchmark if benchmark.get("ok") else None)
            bought_count += 1
        except Exception as e:
            record_signal(run_id, signal, "ignored_invalid", remark=str(e))
            failed_count += 1

    conn = get_connection()
    try:
        conn.execute(
            "UPDATE paper_strategy_runs SET skipped_count = ?, updated_at = ? WHERE id = ?",
            (skipped_existing_count + skipped_no_price_count, _now_iso(), run_id),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "run_id": run_id,
        "bought_count": bought_count,
        "skipped_existing_count": skipped_existing_count,
        "skipped_no_price_count": skipped_no_price_count,
        "failed_count": failed_count,
        "report_path": result.get("report_path"),
    }


def close_due_positions(
    trade_date: str,
    strategy_name: Optional[str] = None,
) -> dict:
    """到期平仓。strategy_name 不传则处理全部策略的到期持仓。"""
    if not is_trade_day("ashare", trade_date):
        return {"ok": True, "closed_count": 0, "pending_count": 0, "failed_count": 0}

    conn = get_connection()
    try:
        # NOTE: 状态必须用占位符传，详见 count_open_positions 注释。
        sql = "SELECT * FROM paper_positions WHERE (status = ? OR status = ?) AND planned_sell_date <= ?"
        params: list = ["open", "pending_sell", trade_date]
        if strategy_name:
            sql += " AND strategy_name = ?"
            params.append(strategy_name)
        sql += " ORDER BY id ASC"
        rows = conn.execute(sql, params).fetchall()
        due_positions = [dict(r) for r in rows]
    finally:
        conn.close()

    closed_count = 0
    pending_count = 0
    failed_count = 0

    for pos in due_positions:
        price_result = get_stock_price(pos["symbol"])
        if not price_result.get("ok"):
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE paper_positions SET status = 'pending_sell', remark = ?, updated_at = ? WHERE id = ?",
                    (price_result.get("reason"), _now_iso(), pos["id"]),
                )
                conn.commit()
            finally:
                conn.close()
            pending_count += 1
            continue

        try:
            benchmark = get_benchmark_price(pos.get("benchmark_code") or BENCHMARK_SYMBOL)
            buy_price = float(pos["buy_price"])
            sell_price = float(price_result["price"])
            return_rate = (sell_price - buy_price) / buy_price if buy_price else None
            buy_date = datetime.strptime(pos["buy_time"][:10], "%Y-%m-%d").date()
            sell_date = datetime.strptime(price_result["trade_time"][:10], "%Y-%m-%d").date()
            holding_days = (sell_date - buy_date).days

            benchmark_sell_value = benchmark.get("price") if benchmark.get("ok") else None
            benchmark_return_rate = None
            excess_return_rate = None
            if benchmark_sell_value is not None and pos.get("benchmark_buy_value"):
                benchmark_buy_value = float(pos["benchmark_buy_value"])
                benchmark_return_rate = (benchmark_sell_value - benchmark_buy_value) / benchmark_buy_value if benchmark_buy_value else None
                if benchmark_return_rate is not None and return_rate is not None:
                    excess_return_rate = return_rate - benchmark_return_rate

            conn = get_connection()
            try:
                now = _now_iso()
                conn.execute(
                    """
                    UPDATE paper_positions
                    SET sell_signal_time = ?, sell_time = ?, sell_price = ?, sell_amount = ?, holding_days = ?,
                        latest_price = ?, latest_return_rate = ?, benchmark_sell_value = ?, benchmark_return_rate = ?,
                        excess_return_rate = ?, status = 'closed', close_reason = 'time_exit', updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        price_result["trade_time"],
                        price_result["trade_time"],
                        sell_price,
                        sell_price * int(pos["quantity"]),
                        holding_days,
                        sell_price,
                        return_rate,
                        benchmark_sell_value,
                        benchmark_return_rate,
                        excess_return_rate,
                        now,
                        pos["id"],
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO paper_trades (
                        position_id, side, symbol, stock_name, trade_time, price, quantity, amount, price_source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pos["id"],
                        "sell",
                        pos["symbol"],
                        pos.get("stock_name"),
                        price_result["trade_time"],
                        sell_price,
                        int(pos["quantity"]),
                        sell_price * int(pos["quantity"]),
                        price_result.get("source"),
                        now,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            closed_count += 1
        except Exception as e:
            conn = get_connection()
            try:
                conn.execute(
                    "UPDATE paper_positions SET status = 'sell_failed', remark = ?, updated_at = ? WHERE id = ?",
                    (str(e), _now_iso(), pos["id"]),
                )
                conn.commit()
            finally:
                conn.close()
            failed_count += 1

    return {"ok": True, "closed_count": closed_count, "pending_count": pending_count, "failed_count": failed_count}


def refresh_open_positions(write_snapshot: bool = False) -> dict:
    conn = get_connection()
    try:
        # NOTE: 状态必须用占位符传，详见 count_open_positions 注释。
        rows = conn.execute(
            "SELECT * FROM paper_positions WHERE (status = ? OR status = ?) ORDER BY id ASC",
            ("open", "pending_sell"),
        ).fetchall()
        positions = [dict(r) for r in rows]
    finally:
        conn.close()

    refreshed_count = 0
    failed_count = 0
    now = _now_iso()
    today = datetime.strptime(now[:10], "%Y-%m-%d").date()
    quotes = get_stock_prices([pos["symbol"] for pos in positions])

    for pos in positions:
        price_result = quotes.get(normalize_stock_code(pos["symbol"]), {"ok": False, "reason": "no quote"})
        if not price_result.get("ok"):
            failed_count += 1
            continue

        buy_price = float(pos["buy_price"])
        quantity = int(pos.get("quantity") or 0)
        latest_price = float(price_result["price"])
        return_rate = (latest_price - buy_price) / buy_price if buy_price else None
        unrealized_pnl = (latest_price - buy_price) * quantity if quantity else 0.0
        market_value = latest_price * quantity if quantity else 0.0
        cost_amount = buy_price * quantity if quantity else 0.0
        buy_date = datetime.strptime(pos["buy_time"][:10], "%Y-%m-%d").date()
        holding_days = (today - buy_date).days
        max_return = max(float(pos.get("max_return_rate") or 0), float(return_rate or 0))
        min_return = min(float(pos.get("min_return_rate") or 0), float(return_rate or 0))

        conn = get_connection()
        try:
            conn.execute(
                """
                UPDATE paper_positions
                SET latest_price = ?, latest_return_rate = ?, max_return_rate = ?, min_return_rate = ?,
                    holding_days = ?, updated_at = ?
                WHERE id = ?
                """,
                (latest_price, return_rate, max_return, min_return, holding_days, now, pos["id"]),
            )
            if write_snapshot:
                conn.execute(
                    """
                    INSERT INTO paper_position_snapshots (
                        position_id, snapshot_time, price, return_rate, holding_days, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (pos["id"], now, latest_price, return_rate, holding_days, now),
                )
            conn.commit()
        finally:
            conn.close()
        refreshed_count += 1

    return {
        "ok": True,
        "refreshed_count": refreshed_count,
        "failed_count": failed_count,
        "price_time": now,
    }


def list_all_trades_for_ledger(strategy_name: Optional[str] = None) -> list[dict]:
    conn = get_connection()
    try:
        if strategy_name:
            rows = conn.execute(
                """
                SELECT t.id, t.side, t.amount, t.trade_time, t.symbol, t.quantity, t.price
                FROM paper_trades t
                JOIN paper_positions p ON p.id = t.position_id
                WHERE p.strategy_name = ?
                ORDER BY t.trade_time ASC, t.id ASC
                """,
                (strategy_name,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, side, amount, trade_time, symbol, quantity, price
                FROM paper_trades
                ORDER BY trade_time ASC, id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def calc_virtual_ledger(trades: list[dict]) -> dict:
    virtual_principal = 0.0
    virtual_balance = 0.0

    for trade in trades:
        side = str(trade.get("side") or "").strip().lower()
        amount = float(trade.get("amount") or 0.0)
        if amount < 0:
            amount = 0.0

        if side == "buy":
            if virtual_balance >= amount:
                virtual_balance -= amount
            else:
                gap = amount - virtual_balance
                virtual_principal += gap
                virtual_balance = 0.0
        elif side == "sell":
            virtual_balance += amount

    return {
        "virtual_principal": round(virtual_principal, 2),
        "virtual_balance": round(virtual_balance, 2),
    }


def get_open_positions_market_value(strategy_name: Optional[str] = None) -> float:
    conn = get_connection()
    try:
        params: list = ["open", "pending_sell"]
        where = "(status = ? OR status = ?)"
        if strategy_name:
            where += " AND strategy_name = ?"
            params.append(strategy_name)
        row = conn.execute(
            f"""
            SELECT COALESCE(SUM(COALESCE(latest_price, 0) * quantity), 0) AS market_value
            FROM paper_positions
            WHERE {where}
            """,
            params,
        ).fetchone()
        market_value = row["market_value"] if row and row["market_value"] is not None else 0.0
        return round(float(market_value), 2)
    finally:
        conn.close()


def build_fund_overview_metrics(strategy_name: Optional[str] = None) -> dict:
    trades = list_all_trades_for_ledger(strategy_name=strategy_name)
    ledger = calc_virtual_ledger(trades)
    market_value = get_open_positions_market_value(strategy_name=strategy_name)
    virtual_principal = float(ledger["virtual_principal"])
    virtual_balance = float(ledger["virtual_balance"])
    total_assets = round(virtual_balance + market_value, 2)
    total_profit = round(total_assets - virtual_principal, 2)
    total_profit_rate = round((total_profit / virtual_principal), 6) if virtual_principal > 0 else 0.0

    return {
        "virtual_principal": virtual_principal,
        "virtual_balance": virtual_balance,
        "market_value": market_value,
        "total_assets": total_assets,
        "total_profit": total_profit,
        "total_profit_rate": total_profit_rate,
    }


def get_overview_metrics(strategy_name: Optional[str] = None) -> dict:
    strategy = strategy_name or STRATEGY_NAME
    conn = get_connection()
    try:
        # NOTE: 状态用占位符传，详见 count_open_positions 注释（'open' 是 _adapt_sql 的保留字，会被反引号化）。
        pos_where = "strategy_name = ?"
        open_count = conn.execute(
            f"SELECT COUNT(1) AS c FROM paper_positions WHERE {pos_where} AND (status = ? OR status = ?)",
            (strategy, "open", "pending_sell"),
        ).fetchone()["c"]
        closed_count = conn.execute(
            f"SELECT COUNT(1) AS c FROM paper_positions WHERE {pos_where} AND status = ?",
            (strategy, "closed"),
        ).fetchone()["c"]
        wins = conn.execute(
            f"SELECT COUNT(1) AS c FROM paper_positions WHERE {pos_where} AND status = ? AND latest_return_rate > 0",
            (strategy, "closed"),
        ).fetchone()["c"]
        avg_ret_row = conn.execute(
            f"SELECT AVG(latest_return_rate) AS v FROM paper_positions WHERE {pos_where} AND status = ?",
            (strategy, "closed"),
        ).fetchone()
        latest_run_row = conn.execute(
            """
            SELECT run_time, strategy_version
            FROM paper_strategy_runs
            WHERE strategy_name = ?
            ORDER BY run_time DESC, id DESC
            LIMIT 1
            """,
            (strategy,),
        ).fetchone()
        total_win_rate = (wins / closed_count) if closed_count else 0.0
        overview = {
            "strategy_name": strategy,
            "strategy_version": latest_run_row["strategy_version"] if latest_run_row else (STRATEGY_VERSION if strategy == STRATEGY_NAME else None),
            "current_positions_count": open_count,
            "closed_positions_count": closed_count,
            "total_win_rate": total_win_rate,
            "avg_return_rate": avg_ret_row["v"] or 0.0,
            "latest_run_time": latest_run_row["run_time"] if latest_run_row else None,
        }
        overview.update(build_fund_overview_metrics(strategy_name=strategy))
        return overview
    finally:
        conn.close()
