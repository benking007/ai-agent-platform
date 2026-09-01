"""Shibor、LPR、国债收益率曲线回刷与每日增量入库。

数据源：Tushare ``shibor``、``shibor_lpr``、``yc_cb``。
存储：``rate_shibor``、``rate_lpr``、``rate_yc``，宽表设计；收益率曲线
按日期把各期限展开到一行，路由读取时再还原为 yc_cb 的长表记录。

用法：
    python3 crawl/crawl_rate.py --backfill 12  # 回刷最近 12 个月（1 年）
    python3 crawl/crawl_rate.py                # 最近完成日增量
    python3 crawl/crawl_rate.py --backfill 1y
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections import defaultdict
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

logger = logging.getLogger("crawl_rate")
BJ_TZ = timezone(timedelta(hours=8))

SHIBOR_TERMS = ("on", "1w", "2w", "1m", "3m", "6m", "9m", "1y")
YC_TERMS = ("m1", "m3", "m6", "y1", "y2", "y3", "y5", "y7", "y10", "y20", "y30")
YC_DEFAULT_TS_CODE = "1001.CB"
YC_DEFAULT_CURVE_TYPE = "0"
YC_TERM_VALUES = {
    "m1": 1 / 12,
    "m3": 0.25,
    "m6": 0.5,
    "y1": 1.0,
    "y2": 2.0,
    "y3": 3.0,
    "y5": 5.0,
    "y7": 7.0,
    "y10": 10.0,
    "y20": 20.0,
    "y30": 30.0,
}
SHIBOR_DB_COLUMNS = ("date", "rate_type", *SHIBOR_TERMS, "raw_json", "source", "collected_at")
LPR_DB_COLUMNS = ("date", "1y", "5y", "raw_json", "source", "collected_at")
YC_DB_COLUMNS = (
    "date", "ts_code", "curve_type", *YC_TERMS, "raw_json", "source", "collected_at"
)


def _sql_identifier(column: str) -> str:
    # core.db_connection 的 MySQL 适配器会把精确写法 `on` 当作 SQL 关键字
    # 解引号；混合大小写仍是同一 MySQL 标识符，但不会被该替换规则误伤。
    return "`On`" if column == "on" else f"`{column}`"


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _dash_date(value: Any) -> str | None:
    compact = _compact_date(value)
    if not compact:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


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


def _raw_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def _first(item: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = item.get(key)
        if value is not None and value != "":
            return value
    return None


def _term_column(value: Any) -> str | None:
    """把 yc_cb 的 0.08/0.25/0.5/1/2... 期限映射到宽表列。"""
    if value is None or value == "":
        return None
    text = str(value).strip().upper().replace(" ", "")
    aliases = {
        "M1": "m1", "1M": "m1", "0.08": "m1", "0.0833": "m1",
        "M3": "m3", "3M": "m3", "0.25": "m3",
        "M6": "m6", "6M": "m6", "0.5": "m6",
        "Y1": "y1", "1Y": "y1", "1.0": "y1",
        "Y2": "y2", "2Y": "y2", "2.0": "y2",
        "Y3": "y3", "3Y": "y3", "3.0": "y3",
        "Y5": "y5", "5Y": "y5", "5.0": "y5",
        "Y7": "y7", "7Y": "y7", "7.0": "y7",
        "Y10": "y10", "10Y": "y10", "10.0": "y10",
        "Y20": "y20", "20Y": "y20", "20.0": "y20",
        "Y30": "y30", "30Y": "y30", "30.0": "y30",
    }
    if text in aliases:
        return aliases[text]
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    nearest = min(
        ((0.0833, "m1"), (0.25, "m3"), (0.5, "m6"), (1.0, "y1"),
         (2.0, "y2"), (3.0, "y3"), (5.0, "y5"), (7.0, "y7"),
         (10.0, "y10"), (20.0, "y20"), (30.0, "y30")),
        key=lambda pair: abs(pair[0] - number),
    )
    return nearest[1] if abs(nearest[0] - number) < 0.06 else None


def _upsert_sql(table: str, columns: tuple[str, ...], conflict: str) -> str:
    column_sql = ", ".join(_sql_identifier(column) for column in columns)
    placeholders = ", ".join(["?"] * len(columns))
    updates = ", ".join(
        f"{_sql_identifier(column)} = excluded.{_sql_identifier(column)}"
        for column in columns if column not in conflict.split(",")
    )
    return (
        f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT ({', '.join(_sql_identifier(c.strip()) for c in conflict.split(','))}) "
        f"DO UPDATE SET {updates}"
    )


def _upsert_mysql_sql(table: str, columns: tuple[str, ...], conflict: str) -> str:
    column_sql = ", ".join(_sql_identifier(column) for column in columns)
    placeholders = ", ".join(["?"] * len(columns))
    key_columns = {column.strip() for column in conflict.split(",")}
    updates = ", ".join(
        f"{_sql_identifier(column)} = VALUES({_sql_identifier(column)})"
        for column in columns
        if column not in key_columns
    )
    return (
        f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {updates}"
    )


def _is_mysql_connection(connection: Any) -> bool:
    return type(connection).__name__ == "_MySQLConnectionWrapper"


def _map_shibor(item: dict[str, Any], collected_at: str) -> dict[str, Any] | None:
    compact = _compact_date(_first(item, "date", "trade_date"))
    if not compact:
        return None
    row: dict[str, Any] = {
        "date": f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}",
        "rate_type": str(item.get("rate_type") or "shibor"),
        "raw_json": _raw_json(item),
        "source": "tushare",
        "collected_at": collected_at,
    }
    for term in SHIBOR_TERMS:
        row[term] = _as_float(item.get(term))
    return row


def _map_lpr(item: dict[str, Any], collected_at: str) -> dict[str, Any] | None:
    compact = _compact_date(_first(item, "date", "trade_date"))
    if not compact:
        return None
    return {
        "date": f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}",
        "1y": _as_float(item.get("1y")),
        "5y": _as_float(item.get("5y")),
        "raw_json": _raw_json(item),
        "source": "tushare",
        "collected_at": collected_at,
    }


def _map_yc(items: list[dict[str, Any]], collected_at: str) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    raw_by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        if not isinstance(item, dict):
            continue
        compact = _compact_date(_first(item, "trade_date", "date"))
        if not compact:
            continue
        iso = f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
        row = grouped.setdefault(
            iso,
            {
                "date": iso,
                "ts_code": str(item.get("ts_code") or YC_DEFAULT_TS_CODE),
                "curve_type": str(item.get("curve_type") or YC_DEFAULT_CURVE_TYPE),
                **{term: None for term in YC_TERMS},
                "source": "tushare",
                "collected_at": collected_at,
            },
        )
        row["source"] = str(item.get("source") or row.get("source") or "tushare")
        # 某些代理已经返回宽字段；优先保留这些字段，再用 curve_term/yield 补齐。
        for term in YC_TERMS:
            if item.get(term) is not None:
                row[term] = _as_float(item.get(term))
        term = _term_column(item.get("curve_term"))
        if term:
            row[term] = _as_float(_first(item, "yield", "yield_val", "value"))
        raw_by_date[iso].append(item)
    for iso, row in grouped.items():
        row["raw_json"] = _raw_json(raw_by_date[iso])
    return list(grouped.values())


def persist_rate_items(
    rate_type: str, items: list[dict[str, Any]], *, conn: Any = None
) -> int:
    """将一个利率接口返回的原始记录宽表 upsert。"""
    if rate_type not in {"shibor", "lpr", "yc_cb"}:
        raise ValueError("rate_type must be shibor, lpr or yc_cb")
    collected_at = _now_text()
    if rate_type == "shibor":
        mapped = [mapped for item in items if isinstance(item, dict)
                  for mapped in [_map_shibor(item, collected_at)] if mapped is not None]
        table, columns, conflict = "rate_shibor", SHIBOR_DB_COLUMNS, "date,rate_type"
    elif rate_type == "lpr":
        mapped = [mapped for item in items if isinstance(item, dict)
                  for mapped in [_map_lpr(item, collected_at)] if mapped is not None]
        table, columns, conflict = "rate_lpr", LPR_DB_COLUMNS, "date"
    else:
        default_items = [
            item for item in items
            if isinstance(item, dict)
            and str(item.get("ts_code") or YC_DEFAULT_TS_CODE).strip().upper()
            == YC_DEFAULT_TS_CODE
            and str(item.get("curve_type") or YC_DEFAULT_CURVE_TYPE).strip()
            in {YC_DEFAULT_CURVE_TYPE, "0.0"}
        ]
        mapped = _map_yc(default_items, collected_at)
        table, columns, conflict = "rate_yc", YC_DB_COLUMNS, "date"
    if not mapped:
        return 0

    owned = conn is None
    connection = conn or get_connection()
    sql = _upsert_mysql_sql(table, columns, conflict) if _is_mysql_connection(connection) else _upsert_sql(table, columns, conflict)
    try:
        for row in mapped:
            connection.execute(sql, tuple(row.get(column) for column in columns))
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


def _date_conditions(
    date_value: str | None, start_date: str | None, end_date: str | None
) -> tuple[list[str], list[Any]]:
    conditions: list[str] = []
    params: list[Any] = []
    if date_value:
        conditions.append("date = ?")
        params.append(_iso_date(date_value))
    else:
        if start_date:
            conditions.append("date >= ?")
            params.append(_iso_date(start_date))
        if end_date:
            conditions.append("date <= ?")
            params.append(_iso_date(end_date))
    return conditions, params


def query_rate_local(
    rate_type: str,
    *,
    date: str | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    ts_code: str | None = None,
    curve_type: str | None = None,
    curve_term: float | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    if rate_type == "shibor":
        table, columns = "rate_shibor", SHIBOR_DB_COLUMNS
        conditions, params = _date_conditions(date, start_date, end_date)
        conditions.append("rate_type = ?")
        params.append("shibor")
    elif rate_type == "lpr":
        table, columns = "rate_lpr", LPR_DB_COLUMNS
        conditions, params = _date_conditions(date, start_date, end_date)
    elif rate_type == "yc_cb":
        table, columns = "rate_yc", YC_DB_COLUMNS
        conditions, params = _date_conditions(trade_date, start_date, end_date)
        conditions.append("ts_code = ?")
        params.append(ts_code or YC_DEFAULT_TS_CODE)
        conditions.append("curve_type = ?")
        params.append(str(curve_type or YC_DEFAULT_CURVE_TYPE))
    else:
        raise ValueError("rate_type must be shibor, lpr or yc_cb")
    column_sql = ", ".join(_sql_identifier(column) for column in columns)
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    sql = f"SELECT {column_sql} FROM {table}{where} ORDER BY date DESC LIMIT ?"
    connection = get_connection()
    try:
        db_rows = connection.execute(sql, (*params, max(1, int(limit)))).fetchall()
    finally:
        connection.close()

    if rate_type == "shibor":
        return [
            {"date": _compact_date(_row_value(row, "date")),
             **{term: _row_value(row, term) for term in SHIBOR_TERMS}}
            for row in db_rows
        ]
    if rate_type == "lpr":
        return [
            {"date": _compact_date(_row_value(row, "date")),
             "1y": _row_value(row, "1y"), "5y": _row_value(row, "5y")}
            for row in db_rows
        ]

    result: list[dict[str, Any]] = []
    for row in db_rows:
        compact = _compact_date(_row_value(row, "date"))
        for term in YC_TERMS:
            value = _row_value(row, term)
            if value is None:
                continue
            if curve_term is not None and _term_column(curve_term) != term:
                continue
            result.append(
                {
                    "ts_code": _row_value(row, "ts_code"),
                    "trade_date": compact,
                    "curve_type": _row_value(row, "curve_type"),
                    "curve_term": YC_TERM_VALUES[term],
                    "yield": value,
                }
            )
    return result[:max(1, int(limit))]


def _parse_months(value: str) -> int:
    text = str(value).strip().lower()
    if text.endswith("y"):
        return int(float(text[:-1]) * 12)
    if text.endswith("m"):
        return int(text[:-1])
    return int(text)


def _subtract_months(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 - months
    year, month_zero = divmod(month_index, 12)
    month = month_zero + 1
    import calendar

    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _latest_completed_date() -> str:
    from core.trade_date import last_completed_trade_date

    return _compact_date(last_completed_trade_date(cutoff="17:45")) or ""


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


def fetch_rate(api_name: str, *, start_date: str, end_date: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if api_name == "yc_cb":
        # Tushare yc_cb 无权限 → 改用 AkShare bond_china_yield（中债官网官方数据，
        # 每工作日 17:30 发布；期限 3月/6月/1年/3年/5年/7年/10年/30年）
        rows.extend(_fetch_yc_akshare(start_date, end_date))
        return rows
    for chunk_start, chunk_end in _date_chunks(start_date, end_date):
        rows.extend(df_to_records(tushare_call(api_name, start_date=chunk_start, end_date=chunk_end)))
    return rows


# akshare 列名 → YC_TERMS 宽表列（中债国债收益率曲线可用期限）
_AKSHARE_YIELD_TERMS: dict[str, str] = {
    "3月": "m3", "6月": "m6", "1年": "y1", "3年": "y3",
    "5年": "y5", "7年": "y7", "10年": "y10", "30年": "y30",
}


def _fetch_yc_akshare(start_date: str, end_date: str) -> list[dict[str, Any]]:
    """中债国债收益率曲线（AkShare bond_china_yield → yc_cb 宽字段行）。

    中债官网 historyQuery 对长区间（如 1 年）会失败，须按 _date_chunks 分块拉取。
    """
    try:
        import akshare as ak  # noqa: PLC0415 - 延迟导入，避免启动开销
    except Exception as exc:  # noqa: BLE001
        logger.warning("akshare 不可用，yc_cb 跳过: %s", exc)
        return []
    rows: list[dict[str, Any]] = []
    for chunk_start, chunk_end in _date_chunks(start_date, end_date):
        try:
            df = ak.bond_china_yield(
                start_date=chunk_start, end_date=chunk_end
            )
        except Exception as exc:  # noqa: BLE001 - 单源失败不拖垮其它利率
            logger.warning("bond_china_yield %s~%s 失败: %s", chunk_start, chunk_end, exc)
            continue
        for item in df_to_records(df):
            if str(item.get("曲线名称") or "").strip() != "中债国债收益率曲线":
                continue
            row: dict[str, Any] = {
                "date": _compact_date(_first(item, "日期", "date")),
                "ts_code": YC_DEFAULT_TS_CODE,
                "curve_type": YC_DEFAULT_CURVE_TYPE,
                "source": "akshare",
            }
            for src_col, term in _AKSHARE_YIELD_TERMS.items():
                row[term] = _as_float(item.get(src_col))
            if row.get("date"):
                rows.append(row)
    return rows


def run_rate(start_date: str, end_date: str) -> dict[str, Any]:
    shibor = fetch_rate("shibor", start_date=start_date, end_date=end_date)
    lpr = fetch_rate("shibor_lpr", start_date=start_date, end_date=end_date)
    try:
        yc = fetch_rate("yc_cb", start_date=start_date, end_date=end_date)
    except Exception as exc:  # noqa: BLE001 - 单接口无权限/失败不拖垮其它利率
        logger.warning("yc_cb 拉取失败（跳过，历史/当日走 Tushare 透传）: %s", exc)
        yc = []
    return {
        "shibor_written": persist_rate_items("shibor", shibor),
        "lpr_written": persist_rate_items("lpr", lpr),
        "yc_written": persist_rate_items("yc_cb", yc),
        "shibor_fetched": len(shibor),
        "lpr_fetched": len(lpr),
        "yc_fetched": len(yc),
        "start_date": start_date,
        "end_date": end_date,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shibor/LPR/国债收益率曲线入库")
    parser.add_argument(
        "--backfill", nargs="?", const=12, type=_parse_months, metavar="MONTHS",
        help="回刷最近 N 个月；不带值默认 12 个月（1 年），支持 1y",
    )
    parser.add_argument("--date", help="单个交易日 YYYYMMDD；默认最近完成交易日")
    args = parser.parse_args(argv)
    if args.backfill is not None and args.backfill <= 0:
        parser.error("--backfill 必须为正数月数")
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
        summary = run_rate(start_date, end_date)
    except Exception:
        logger.exception("利率采集失败 start=%s end=%s", start_date, end_date)
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
