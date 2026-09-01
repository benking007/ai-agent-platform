"""南向资金（港股通）历史回刷与每日增量入库。

数据源：Tushare ``ggt_daily`` 与 ``ggt_top10``。
存储：``flow_hsgt_flow``，其中 ``record_type`` 区分每日汇总和十大成交股。
所有写入使用日期/业务键 upsert，可重复执行。

用法：
    python3 crawl/crawl_hsgt.py --backfill 3   # 回刷最近 3 个月
    python3 crawl/crawl_hsgt.py                # 抓取最近完成交易日
    python3 crawl/crawl_hsgt.py --date 20260831
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 直跑脚本时 crawl/ 在 sys.path；作为包导入时使用 crawl._repo_root。
    import _repo_root
except ImportError:  # pragma: no cover - 仅包导入路径
    from crawl import _repo_root
del _repo_root

from core.db import get_connection
from routes.tushare.routes_util import call as tushare_call
from routes.tushare.routes_util import df_to_records

logger = logging.getLogger("crawl_hsgt")
BJ_TZ = timezone(timedelta(hours=8))

HSGT_DB_COLUMNS = (
    "market",
    "trade_date",
    "direction",
    "net_buy",
    "buy",
    "sell",
    "record_type",
    "type",
    "code",
    "name",
    "close",
    "close_pct",
    "amount",
    "net_amount",
    "buy_amount",
    "sell_amount",
    "volume",
    "net_volume",
    "buy_volume",
    "sell_volume",
    "market_type",
    "rank",
    "sh_amount",
    "sh_net_amount",
    "sh_buy",
    "sh_sell",
    "sz_amount",
    "sz_net_amount",
    "sz_buy",
    "sz_sell",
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
    if not compact:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _now_text() -> str:
    return datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _raw_json(item: Any) -> str:
    return json.dumps(item, ensure_ascii=False, default=str, separators=(",", ":"))


def _first(item: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = item.get(key)
        if value is not None and value != "":
            return value
    return None


def _map_daily(item: dict[str, Any], collected_at: str) -> dict[str, Any] | None:
    trade_date = _iso_date(_first(item, "trade_date", "date"))
    if not trade_date:
        return None
    buy_amount = _as_float(_first(item, "buy_amount", "buy_amt"))
    sell_amount = _as_float(_first(item, "sell_amount", "sell_amt"))
    net_amount = _as_float(_first(item, "net_amount", "net_amt", "net_buy"))
    buy_volume = _as_float(_first(item, "buy_volume", "buy_vol"))
    sell_volume = _as_float(_first(item, "sell_volume", "sell_vol"))
    net_volume = _as_float(_first(item, "net_volume", "net_vol"))
    total_amount = _as_float(_first(item, "total_amount", "amount"))
    total_volume = _as_float(_first(item, "total_volume", "volume"))
    if net_amount is None and buy_amount is not None and sell_amount is not None:
        net_amount = buy_amount - sell_amount
    if net_volume is None and buy_volume is not None and sell_volume is not None:
        net_volume = buy_volume - sell_volume
    if total_amount is None and buy_amount is not None and sell_amount is not None:
        total_amount = buy_amount + sell_amount
    if total_volume is None and buy_volume is not None and sell_volume is not None:
        total_volume = buy_volume + sell_volume
    return {
        "market": "HK",
        "trade_date": trade_date,
        "direction": "south",
        "net_buy": net_amount,
        "buy": buy_amount,
        "sell": sell_amount,
        "record_type": "daily",
        "type": "southbound",
        "code": "",
        "name": None,
        "close": None,
        "close_pct": None,
        "amount": total_amount,
        "net_amount": net_amount,
        "buy_amount": buy_amount,
        "sell_amount": sell_amount,
        "volume": total_volume,
        "net_volume": net_volume,
        "buy_volume": buy_volume,
        "sell_volume": sell_volume,
        "market_type": "",
        "rank": None,
        "sh_amount": None,
        "sh_net_amount": None,
        "sh_buy": None,
        "sh_sell": None,
        "sz_amount": None,
        "sz_net_amount": None,
        "sz_buy": None,
        "sz_sell": None,
        "raw_json": _raw_json(item),
        "source": "tushare",
        "collected_at": collected_at,
    }


def _map_top10(item: dict[str, Any], collected_at: str) -> dict[str, Any] | None:
    trade_date = _iso_date(_first(item, "trade_date", "date"))
    code = str(_first(item, "ts_code", "code") or "").strip()
    if not trade_date or not code:
        return None
    close_pct = _as_float(_first(item, "p_change", "pct_change", "close_pct"))
    market_type = str(item.get("market_type") or "").strip()
    market_buy = "sz_buy" if market_type == "4" else "sh_buy"
    market_sell = "sz_sell" if market_type == "4" else "sh_sell"
    buy_amount = _as_float(_first(item, "buy_amount", market_buy, "sh_buy", "sz_buy", "buy"))
    sell_amount = _as_float(_first(item, "sell_amount", market_sell, "sh_sell", "sz_sell", "sell"))
    net_amount = _as_float(_first(item, "net_amount", "net_amt", "net_buy"))
    amount = _as_float(item.get("amount"))
    if net_amount is None and buy_amount is not None and sell_amount is not None:
        net_amount = buy_amount - sell_amount
    if amount is None and buy_amount is not None and sell_amount is not None:
        amount = buy_amount + sell_amount
    return {
        "market": "HK",
        "trade_date": trade_date,
        "direction": "south",
        "net_buy": net_amount,
        "buy": buy_amount,
        "sell": sell_amount,
        "record_type": "top10",
        "type": "southbound",
        "code": code,
        "name": _first(item, "name", "stock_name"),
        "close": _as_float(item.get("close")),
        "close_pct": close_pct,
        "amount": amount,
        "net_amount": net_amount,
        "buy_amount": buy_amount,
        "sell_amount": sell_amount,
        "volume": _as_float(item.get("volume")),
        "net_volume": _as_float(item.get("net_volume")),
        "buy_volume": _as_float(item.get("buy_volume")),
        "sell_volume": _as_float(item.get("sell_volume")),
        "market_type": market_type,
        "rank": _as_int(item.get("rank")),
        "sh_amount": _as_float(item.get("sh_amount")),
        "sh_net_amount": _as_float(item.get("sh_net_amount")),
        "sh_buy": _as_float(item.get("sh_buy")),
        "sh_sell": _as_float(item.get("sh_sell")),
        "sz_amount": _as_float(item.get("sz_amount")),
        "sz_net_amount": _as_float(item.get("sz_net_amount")),
        "sz_buy": _as_float(item.get("sz_buy")),
        "sz_sell": _as_float(item.get("sz_sell")),
        "raw_json": _raw_json(item),
        "source": "tushare",
        "collected_at": collected_at,
    }


def _upsert_sql(*, for_mysql: bool = False) -> str:
    columns = ", ".join(f"`{column}`" for column in HSGT_DB_COLUMNS)
    placeholders = ", ".join(["?"] * len(HSGT_DB_COLUMNS))
    key_columns = {"trade_date", "record_type", "type", "code", "market_type"}
    if for_mysql:
        updates = ", ".join(
            f"`{column}` = VALUES(`{column}`)"
            for column in HSGT_DB_COLUMNS
            if column not in key_columns
        )
        return (
            f"INSERT INTO flow_hsgt_flow ({columns}) VALUES ({placeholders}) "
            f"ON DUPLICATE KEY UPDATE {updates}"
        )
    updates = ", ".join(
        f"`{column}` = excluded.`{column}`"
        for column in HSGT_DB_COLUMNS
        if column not in key_columns
    )
    return (
        f"INSERT INTO flow_hsgt_flow ({columns}) VALUES ({placeholders}) "
        "ON CONFLICT (`record_type`, `trade_date`, `type`, `code`, `market_type`) "
        f"DO UPDATE SET {updates}"
    )


def _is_mysql_connection(connection: Any) -> bool:
    return type(connection).__name__ == "_MySQLConnectionWrapper"


def persist_hsgt_items(
    record_type: str, items: list[dict[str, Any]], *, conn: Any = None
) -> int:
    """将一个 ggt 接口的原始记录 upsert 到 flow_hsgt_flow。"""
    if record_type not in {"daily", "top10"}:
        raise ValueError("record_type must be daily or top10")
    mapper = _map_daily if record_type == "daily" else _map_top10
    collected_at = _now_text()
    mapped = [mapped for item in items if isinstance(item, dict)
              for mapped in [mapper(item, collected_at)] if mapped is not None]
    if not mapped:
        return 0
    owned = conn is None
    connection = conn or get_connection()
    try:
        sql = _upsert_sql(for_mysql=_is_mysql_connection(connection))
        for row in mapped:
            connection.execute(sql, tuple(row.get(column) for column in HSGT_DB_COLUMNS))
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


def _daily_api_row(row: Any) -> dict[str, Any]:
    return {
        "trade_date": _compact_date(_row_value(row, "trade_date")),
        "buy_amount": _row_value(row, "buy_amount"),
        "buy_volume": _row_value(row, "buy_volume"),
        "sell_amount": _row_value(row, "sell_amount"),
        "sell_volume": _row_value(row, "sell_volume"),
        "net_amount": _row_value(row, "net_amount"),
        "net_volume": _row_value(row, "net_volume"),
        "total_amount": _row_value(row, "amount"),
        "total_volume": _row_value(row, "volume"),
    }


def _top10_api_row(row: Any) -> dict[str, Any]:
    return {
        "ts_code": _row_value(row, "code"),
        "trade_date": _compact_date(_row_value(row, "trade_date")),
        "name": _row_value(row, "name"),
        "close": _row_value(row, "close"),
        "p_change": _row_value(row, "close_pct"),
        "rank": _row_value(row, "rank"),
        "market_type": _row_value(row, "market_type"),
        "amount": _row_value(row, "amount"),
        "net_amount": _row_value(row, "net_amount"),
        "sh_amount": _row_value(row, "sh_amount"),
        "sh_net_amount": _row_value(row, "sh_net_amount"),
        "sh_buy": _row_value(row, "sh_buy"),
        "sh_sell": _row_value(row, "sh_sell"),
        "sz_amount": _row_value(row, "sz_amount"),
        "sz_net_amount": _row_value(row, "sz_net_amount"),
        "sz_buy": _row_value(row, "sz_buy"),
        "sz_sell": _row_value(row, "sz_sell"),
    }


def query_hsgt_local(
    record_type: str,
    *,
    ts_code: str | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    market_type: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """按路由过滤条件读取本地镜像；表未迁移/查询失败由调用方处理。"""
    if record_type not in {"daily", "top10"}:
        raise ValueError("record_type must be daily or top10")
    conditions = ["record_type = ?", "type = ?"]
    params: list[Any] = [record_type, "southbound"]
    if ts_code:
        conditions.append("code = ?")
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
    if market_type:
        conditions.append("market_type = ?")
        params.append(market_type)
    order = "trade_date DESC, rank ASC, amount DESC" if record_type == "top10" else "trade_date DESC"
    columns = ", ".join(f"`{column}`" for column in HSGT_DB_COLUMNS)
    sql = (
        f"SELECT {columns} FROM flow_hsgt_flow WHERE {' AND '.join(conditions)} "
        f"ORDER BY {order} LIMIT ?"
    )
    connection = get_connection()
    try:
        rows = connection.execute(sql, (*params, max(1, int(limit)))).fetchall()
        mapper = _daily_api_row if record_type == "daily" else _top10_api_row
        return [mapper(row) for row in rows]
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

    return _compact_date(last_completed_trade_date(cutoff="17:30")) or ""


def _date_chunks(start_date: str, end_date: str, *, days: int = 31):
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


def fetch_ggt(api_name: str, *, start_date: str, end_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if api_name == "ggt_daily":
        for chunk_start, chunk_end in _date_chunks(start_date, end_date):
            rows.extend(
                df_to_records(
                    tushare_call(api_name, start_date=chunk_start, end_date=chunk_end)
                )
            )
    else:
        # ggt_top10 只支持 trade_date 单日：按交易日逐日拉取
        from core.trade_date import _is_open_trade_date

        cur = date(int(start_date[:4]), int(start_date[4:6]), int(start_date[6:8]))
        end = date(int(end_date[:4]), int(end_date[4:6]), int(end_date[6:8]))
        while cur <= end:
            if _is_open_trade_date(cur):
                compact = cur.strftime("%Y%m%d")
                rows.extend(df_to_records(tushare_call(api_name, trade_date=compact)))
                time.sleep(0.25)
            cur += timedelta(days=1)
    return rows


def run_hsgt(start_date: str, end_date: str) -> dict[str, Any]:
    daily = fetch_ggt("ggt_daily", start_date=start_date, end_date=end_date)
    top10 = fetch_ggt("ggt_top10", start_date=start_date, end_date=end_date)
    return {
        "daily_written": persist_hsgt_items("daily", daily),
        "top10_written": persist_hsgt_items("top10", top10),
        "start_date": start_date,
        "end_date": end_date,
        "daily_fetched": len(daily),
        "top10_fetched": len(top10),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="南向资金 ggt_daily/ggt_top10 入库")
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
        if args.backfill is None:
            start_date = end_date
        else:
            start_date = _subtract_months(
                datetime.strptime(end_date, "%Y%m%d").replace(tzinfo=BJ_TZ).date(),
                args.backfill,
            ).strftime("%Y%m%d")
    if not start_date or not end_date:
        parser.error("日期格式必须是 YYYYMMDD 或 YYYY-MM-DD")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        summary = run_hsgt(start_date, end_date)
    except Exception:
        logger.exception("南向资金采集失败 start=%s end=%s", start_date, end_date)
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
