"""A 股大宗交易历史回刷与每日增量入库。

数据源：Tushare ``block_trade``。
存储：``flow_block_trade``，业务键为 ``ts_code + trade_date + seq``。

用法：
    python3 crawl/crawl_block_trade.py --backfill 3
    python3 crawl/crawl_block_trade.py
    python3 crawl/crawl_block_trade.py --date 20260831
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:
    import _repo_root
except ImportError:  # pragma: no cover - 仅包导入路径
    from crawl import _repo_root
del _repo_root

from core.db import get_connection
from routes.tushare.routes_util import call as tushare_call
from routes.tushare.routes_util import df_to_records

logger = logging.getLogger("crawl_block_trade")
BJ_TZ = timezone(timedelta(hours=8))

BLOCK_DB_COLUMNS = (
    "instrument_id",
    "trade_date",
    "ts_code",
    "seq",
    "name",
    "price",
    "vol",
    "amount",
    "buy_rate",
    "sell_rate",
    "buyer",
    "seller",
    "pre_close",
    "pct_change",
    "premium",
    "raw_json",
    "source",
    "collected_at",
)


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _first(item: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = item.get(key)
        if value is not None and value != "":
            return value
    return None


def _compact_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y%m%d")
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    text = str(value).strip().replace("/", "-")
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10].replace("-", "")
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else None


def _iso_date(value: Any) -> str | None:
    compact = _compact_date(value)
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}" if compact else None


def _now_text() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _raw_json(item: Any) -> str:
    return json.dumps(item, ensure_ascii=False, default=str, separators=(",", ":"))


def _instrument_id(ts_code: str) -> int | None:
    code = ts_code.split(".", 1)[0]
    return int(code) if code.isdigit() else None


def _map_item(item: dict[str, Any], seq: int, collected_at: str) -> dict[str, Any] | None:
    ts_code = str(_first(item, "ts_code", "code") or "").strip()
    trade_date = _iso_date(_first(item, "trade_date", "date"))
    if not ts_code or not trade_date:
        return None
    return {
        "instrument_id": _instrument_id(ts_code),
        "trade_date": trade_date,
        "ts_code": ts_code,
        "seq": _as_int(item.get("seq")) if _as_int(item.get("seq")) is not None else seq,
        "name": _first(item, "name", "stock_name"),
        "price": _as_float(item.get("price")),
        "vol": _as_float(item.get("vol")),
        "amount": _as_float(item.get("amount")),
        "buy_rate": _as_float(item.get("buy_rate")),
        "sell_rate": _as_float(item.get("sell_rate")),
        "buyer": _first(item, "buyer", "buy_org"),
        "seller": _first(item, "seller", "sell_org"),
        "pre_close": _as_float(item.get("pre_close")),
        "pct_change": _as_float(_first(item, "pct_change", "p_change")),
        "premium": _as_float(item.get("premium")),
        "raw_json": _raw_json(item),
        "source": "tushare",
        "collected_at": collected_at,
    }


def _upsert_sql(*, for_mysql: bool = False) -> str:
    columns = ", ".join(f"`{column}`" for column in BLOCK_DB_COLUMNS)
    placeholders = ", ".join(["?"] * len(BLOCK_DB_COLUMNS))
    key_columns = {"trade_date", "ts_code", "seq"}
    if for_mysql:
        updates = ", ".join(
            f"`{column}` = VALUES(`{column}`)"
            for column in BLOCK_DB_COLUMNS
            if column not in key_columns
        )
        return (
            f"INSERT INTO flow_block_trade ({columns}) VALUES ({placeholders}) "
            f"ON DUPLICATE KEY UPDATE {updates}"
        )
    updates = ", ".join(
        f"`{column}` = excluded.`{column}`"
        for column in BLOCK_DB_COLUMNS
        if column not in key_columns
    )
    return (
        f"INSERT INTO flow_block_trade ({columns}) VALUES ({placeholders}) "
        "ON CONFLICT (`ts_code`, `trade_date`, `seq`) "
        f"DO UPDATE SET {updates}"
    )


def _is_mysql_connection(connection: Any) -> bool:
    return type(connection).__name__ == "_MySQLConnectionWrapper"


def persist_block_trade_items(
    items: list[dict[str, Any]], *, conn: Any = None
) -> int:
    """将 block_trade 原始记录 upsert 入库；缺少 seq 时按返回顺序稳定编号。"""
    collected_at = _now_text()
    next_seq: dict[tuple[str, str], int] = {}
    used_seq: dict[tuple[str, str], set[int]] = {}
    mapped: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        ts_code = str(_first(item, "ts_code", "code") or "").strip()
        trade_date = _iso_date(_first(item, "trade_date", "date"))
        key = (ts_code, trade_date or "")
        explicit_seq = _as_int(item.get("seq"))
        if explicit_seq is not None:
            seq = explicit_seq
        else:
            seq = next_seq.get(key, 0)
            while seq in used_seq.setdefault(key, set()):
                seq += 1
        used_seq.setdefault(key, set()).add(seq)
        next_seq[key] = max(next_seq.get(key, 0), seq + 1)
        row = _map_item(item, seq, collected_at)
        if row is not None:
            mapped.append(row)
    if not mapped:
        return 0
    owned = conn is None
    connection = conn or get_connection()
    try:
        sql = _upsert_sql(for_mysql=_is_mysql_connection(connection))
        for row in mapped:
            connection.execute(sql, tuple(row.get(column) for column in BLOCK_DB_COLUMNS))
        connection.commit()
        return len(mapped)
    except Exception:
        connection.rollback()
        raise
    finally:
        if owned:
            connection.close()


def _row_value(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        if key in row:
            return row[key]
        lowered = key.lower()
        return next((value for name, value in row.items() if str(name).lower() == lowered), None)
    return row[key]


def query_block_trade_local(
    *,
    ts_code: str | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    conditions: list[str] = []
    params: list[Any] = []
    if ts_code:
        conditions.append("ts_code = ?")
        params.append(ts_code)
    if trade_date:
        conditions.append("trade_date = ?")
        params.append(_iso_date(trade_date))
    else:
        if start_date:
            conditions.append("trade_date >= ?")
            params.append(_iso_date(start_date))
        if end_date:
            conditions.append("trade_date <= ?")
            params.append(_iso_date(end_date))
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    columns = ", ".join(f"`{column}`" for column in BLOCK_DB_COLUMNS)
    sql = (
        f"SELECT {columns} FROM flow_block_trade{where} "
        "ORDER BY trade_date DESC, amount DESC, seq ASC LIMIT ?"
    )
    connection = get_connection()
    try:
        rows = connection.execute(sql, (*params, max(1, int(limit)))).fetchall()
        return [
            {
                "ts_code": _row_value(row, "ts_code"),
                "trade_date": _compact_date(_row_value(row, "trade_date")),
                "price": _row_value(row, "price"),
                "vol": _row_value(row, "vol"),
                "amount": _row_value(row, "amount"),
                "buyer": _row_value(row, "buyer"),
                "seller": _row_value(row, "seller"),
            }
            for row in rows
        ]
    finally:
        connection.close()


def _subtract_months(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 - months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    import calendar

    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _latest_completed_date() -> str:
    from core.trade_date import last_completed_trade_date

    return _compact_date(last_completed_trade_date(cutoff="17:40")) or ""


def _date_chunks(start_date: str, end_date: str, *, days: int = 7):
    start_text = _compact_date(start_date)
    end_text = _compact_date(end_date)
    if not start_text or not end_text:
        raise ValueError("date must be YYYYMMDD or YYYY-MM-DD")
    start = date.fromisoformat(f"{start_text[:4]}-{start_text[4:6]}-{start_text[6:8]}")
    end = date.fromisoformat(f"{end_text[:4]}-{end_text[4:6]}-{end_text[6:8]}")
    if start > end:
        raise ValueError("start_date must not be after end_date")
    while start <= end:
        chunk_end = min(start + timedelta(days=days - 1), end)
        yield start.strftime("%Y%m%d"), chunk_end.strftime("%Y%m%d")
        start = chunk_end + timedelta(days=1)


def fetch_block_trade(*, start_date: str, end_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in _date_chunks(start_date, end_date):
        rows.extend(
            df_to_records(
                tushare_call("block_trade", start_date=chunk_start, end_date=chunk_end)
            )
        )
    return rows


def run_block_trade(start_date: str, end_date: str) -> dict[str, Any]:
    items = fetch_block_trade(start_date=start_date, end_date=end_date)
    return {
        "written": persist_block_trade_items(items),
        "fetched": len(items),
        "start_date": start_date,
        "end_date": end_date,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A 股 block_trade 入库")
    parser.add_argument(
        "--backfill", nargs="?", const=3, type=int, metavar="MONTHS",
        help="回刷最近 N 个月；不带值默认 3 个月",
    )
    parser.add_argument("--date", help="单个交易日 YYYYMMDD；默认最近完成交易日")
    args = parser.parse_args(argv)
    if args.backfill is not None and args.backfill <= 0:
        parser.error("--backfill 必须为正整数")
    if args.backfill is not None and args.date:
        parser.error("--backfill 与 --date 不能同时使用")

    if args.date:
        start_date = end_date = _compact_date(args.date)
    else:
        end_date = _latest_completed_date()
        start_date = (
            end_date
            if args.backfill is None
            else _subtract_months(
                datetime.strptime(end_date, "%Y%m%d").replace(tzinfo=BJ_TZ).date(),
                args.backfill,
            ).strftime("%Y%m%d")
        )
    if not start_date or not end_date:
        parser.error("日期格式必须是 YYYYMMDD 或 YYYY-MM-DD")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        summary = run_block_trade(start_date, end_date)
    except Exception:
        logger.exception("大宗交易采集失败 start=%s end=%s", start_date, end_date)
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
