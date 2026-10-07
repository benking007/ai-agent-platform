"""Tushare 三大财务报表的本地回刷与每日增量采集。

表结构由 ``migrations/`` 管理，本脚本只调用 Tushare 并写入已存在的
``fundamental_financial_statement``，不会在运行时执行 DDL。

用法（在 ``services/fin_data`` 下）：

    python3 crawl/crawl_financial_statement.py --backfill 1
    python3 crawl/crawl_financial_statement.py
    python3 crawl/crawl_financial_statement.py --date 20260901

``--backfill N`` 按公告日期回刷最近 N 年；不带 ``--backfill`` 时只补指定
公告日（默认北京时间当天）。缺口用 ``--since YYYYMMDD``，先 ``--dry-run``
（只打印日期窗口，不请求、不写库）。每次请求使用 ``limit/offset`` 分页，
写入按 ``instrument_id + report_type + end_date + statement_type`` upsert，
可安全重跑。
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 支持 ``python crawl/crawl_financial_statement.py`` 与包导入。
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from crawl import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records

LOGGER = logging.getLogger("crawl_financial_statement")
BEIJING_TZ = timezone(timedelta(hours=8))
UPSERT_BATCH_SIZE = 500
DEFAULT_PAGE_SIZE = 2000
MAX_PAGES = 100
TUSHARE_MAX_OFFSET = 100_000

STATEMENT_APIS = ("income", "balancesheet", "cashflow")
STATEMENT_TYPES = {
    "income": "income",
    "balancesheet": "bs",
    "cashflow": "cf",
}

STATEMENT_DB_COLUMNS = (
    "instrument_id",
    "report_type",
    "end_date",
    "ann_date",
    "statement_type",
    "comp_type",
    "basic_eps",
    "diluted_eps",
    "revenue",
    "total_revenue",
    "operate_profit",
    "n_income",
    "net_income",
    "net_income_attr",
    "total_assets",
    "total_liab",
    "total_hldr_eqy_exc_min_int",
    "n_cashflow_act",
    "n_cashflow_inv_act",
    "n_cash_flows_fnc_act",
    "items_json",
    "cached_at",
)


def _scalar(value: Any) -> Any:
    """把 pandas/numpy scalar 规整成可序列化、可写库的值。"""
    if value is None or type(value).__name__ in {"NAType", "NaTType"}:
        return None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            value = item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _text(value: Any) -> str | None:
    value = _scalar(value)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _pick(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = _scalar(row.get(name))
        if value is not None and value != "":
            return value
    return None


def _as_float(value: Any) -> float | None:
    value = _scalar(value)
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _compact_date(value: Any) -> str | None:
    value = _scalar(value)
    if value is None or value == "":
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y%m%d")
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    if len(digits) < 8:
        return None
    compact = digits[:8]
    try:
        date(
            int(compact[:4]),
            int(compact[4:6]),
            int(compact[6:8]),
        )
    except ValueError:
        return None
    return compact


def _iso_date(value: Any) -> str | None:
    compact = _compact_date(value)
    if compact is None:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _date_key(value: date | datetime | str | None) -> str:
    compact = _compact_date(value)
    if compact is None:
        raise ValueError(f"日期格式必须是 YYYYMMDD 或 YYYY-MM-DD: {value!r}")
    return compact


def _today_key() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y%m%d")


def _quarter_periods(start_key: str, end_key: str) -> list[str]:
    """返回 [start, end] 覆盖的季度末 period 列表（YYYYMMDD，0331/0630/0930/1231）。"""
    month_ends = (3, 6, 9, 12)
    start = date(int(start_key[:4]), int(start_key[4:6]), 1)
    end = date(int(end_key[:4]), int(end_key[4:6]), 28)
    periods: list[str] = []
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        if m in month_ends:
            day = 31 if m in (3, 12) else 30
            periods.append(f"{y}{m:02d}{day}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return periods


def _now_cached_at() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _instrument_id(ts_code: str) -> int | None:
    code = ts_code.split(".", 1)[0]
    return int(code) if code.isdigit() else None


def _records(items: Any) -> list[dict[str, Any]]:
    return [row for row in _df_to_records(items) if isinstance(row, dict)]


def _raw_json(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, default=str, separators=(",", ":"))


def _normalise_statement(
    api_name: str, row: dict[str, Any], cached_at: str
) -> dict[str, Any] | None:
    ts_code = _text(_pick(row, "ts_code", "code"))
    end_date = _iso_date(_pick(row, "end_date", "period"))
    instrument_id = _instrument_id(ts_code or "")
    if not ts_code or not end_date or instrument_id is None:
        return None

    ann_date = _iso_date(_pick(row, "ann_date", "f_ann_date"))
    report_type = _text(_pick(row, "report_type", "end_type")) or ""
    return {
        "instrument_id": instrument_id,
        "report_type": report_type,
        "end_date": end_date,
        "ann_date": ann_date,
        "statement_type": STATEMENT_TYPES[api_name],
        "comp_type": _text(row.get("comp_type")),
        "basic_eps": _as_float(row.get("basic_eps")),
        "diluted_eps": _as_float(row.get("diluted_eps")),
        "revenue": _as_float(_pick(row, "revenue", "total_revenue", "or_revenue")),
        "total_revenue": _as_float(
            _pick(row, "total_revenue", "revenue", "or_revenue")
        ),
        "operate_profit": _as_float(_pick(row, "operate_profit", "op_profit")),
        "n_income": _as_float(_pick(row, "n_income", "net_income", "n_income_attr_p")),
        "net_income": _as_float(
            _pick(row, "net_income", "n_income", "n_income_attr_p")
        ),
        "net_income_attr": _as_float(
            _pick(row, "net_income_attr_p", "n_income_attr_p", "n_income")
        ),
        "total_assets": _as_float(row.get("total_assets")),
        "total_liab": _as_float(row.get("total_liab")),
        "total_hldr_eqy_exc_min_int": _as_float(
            _pick(row, "total_hldr_eqy_exc_min_int", "total_hldr_eqy_inc_min_int")
        ),
        "n_cashflow_act": _as_float(row.get("n_cashflow_act")),
        "n_cashflow_inv_act": _as_float(row.get("n_cashflow_inv_act")),
        "n_cash_flows_fnc_act": _as_float(
            _pick(row, "n_cash_flows_fnc_act", "n_cashflow_fnc_act")
        ),
        "items_json": _raw_json(row),
        "cached_at": cached_at,
    }


def _upsert_sql() -> str:
    columns = ", ".join(STATEMENT_DB_COLUMNS)
    placeholders = ", ".join(["?"] * len(STATEMENT_DB_COLUMNS))
    key_columns = {"instrument_id", "report_type", "end_date", "statement_type"}
    updates = ", ".join(
        f"{column} = excluded.{column}"
        for column in STATEMENT_DB_COLUMNS
        if column not in key_columns
    )
    return (
        f"INSERT INTO fundamental_financial_statement ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT (instrument_id, report_type, end_date, statement_type) "
        f"DO UPDATE SET {updates}"
    )


def persist_statement_items(
    api_name: str,
    items: Any,
    *,
    conn: Any = None,
    db_path: str | None = None,
) -> int:
    """将一个报表接口的原始行幂等写入本地表，返回有效行数。"""
    if api_name not in STATEMENT_APIS:
        raise ValueError(f"unsupported statement api: {api_name}")
    cached_at = _now_cached_at()
    mapped = [
        mapped
        for item in _records(items)
        for mapped in [_normalise_statement(api_name, item, cached_at)]
        if mapped is not None
    ]
    if not mapped:
        return 0

    owned = conn is None
    connection = conn or get_connection(db_path)
    try:
        cursor = connection.cursor()
        sql = _upsert_sql()
        for start in range(0, len(mapped), UPSERT_BATCH_SIZE):
            chunk = mapped[start : start + UPSERT_BATCH_SIZE]
            cursor.executemany(
                sql,
                [
                    tuple(row[column] for column in STATEMENT_DB_COLUMNS)
                    for row in chunk
                ],
            )
        connection.commit()
        return len(mapped)
    except Exception:
        connection.rollback()
        raise
    finally:
        if owned:
            connection.close()


def fetch_statement_page(
    api_name: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    ann_date: str | None = None,
    period: str | None = None,
    offset: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """拉取一页；公告日增量使用 ann_date，回刷使用 start/end_date。"""
    if api_name not in STATEMENT_APIS:
        raise ValueError(f"unsupported statement api: {api_name}")
    kwargs: dict[str, Any] = {"limit": page_size}
    if offset:
        kwargs["offset"] = offset
    if ann_date:
        kwargs["ann_date"] = ann_date
    else:
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date
    if period:
        kwargs["period"] = period
    return _records(_tushare_call(api_name, **kwargs))


def fetch_statement_pages(
    api_name: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    ann_date: str | None = None,
    period: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """按 Tushare limit/offset 分页，避免财报季单次结果被截断。"""
    page_size = max(1, min(int(page_size), 5000))
    rows: list[dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        if offset >= TUSHARE_MAX_OFFSET:
            raise RuntimeError(
                f"{api_name} offset {offset} exceeds Tushare limit "
                f"{TUSHARE_MAX_OFFSET}; query a narrower ann_date window"
            )
        page = fetch_statement_page(
            api_name,
            start_date=start_date,
            end_date=end_date,
            ann_date=ann_date,
            period=period,
            offset=offset,
            page_size=page_size,
        )
        rows.extend(page)
        if len(page) < page_size:
            break
        offset += len(page)
    else:
        LOGGER.warning("%s 分页达到 MAX_PAGES=%s，停止继续拉取", api_name, MAX_PAGES)
    return rows


def _date_range(start_key: str, end_key: str):
    start = date(int(start_key[:4]), int(start_key[4:6]), int(start_key[6:8]))
    end = date(int(end_key[:4]), int(end_key[4:6]), int(end_key[6:8]))
    while start <= end:
        yield start.strftime("%Y%m%d")
        start += timedelta(days=1)


def run_ann_date_window(
    start_date: date | datetime | str,
    end_date: date | datetime | str | None = None,
    *,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    dry_run: bool = False,
    pause_s: float = 0.2,
) -> dict[str, Any]:
    """按公告日逐日补三大表。dry_run 只列出日期，不请求 Tushare、不写库。"""
    start_key = _date_key(start_date)
    end_key = _date_key(end_date or _today_key())
    if start_key > end_key:
        raise ValueError(f"start_date {start_key} 晚于 end_date {end_key}")
    days = list(_date_range(start_key, end_key))
    summary: dict[str, Any] = {
        "mode": "ann_date_window",
        "start_date": start_key,
        "end_date": end_key,
        "days": len(days),
        "dry_run": dry_run,
        "apis": {},
    }
    if dry_run:
        for api_name in STATEMENT_APIS:
            summary["apis"][api_name] = {
                "planned_days": len(days),
                "fetched": 0,
                "written": 0,
            }
        return summary
    for api_name in STATEMENT_APIS:
        fetched = 0
        written = 0
        for ann in days:
            rows = fetch_statement_pages(api_name, ann_date=ann, page_size=page_size)
            fetched += len(rows)
            written += persist_statement_items(api_name, rows, db_path=db_path)
            if pause_s:
                time.sleep(pause_s)
        summary["apis"][api_name] = {"fetched": fetched, "written": written}
    return summary


def run_backfill(
    years: int = 1,
    *,
    end_date: date | datetime | str | None = None,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """回刷最近 N 年公告的三大表。"""
    if years <= 0:
        raise ValueError("years must be positive")
    end_key = _date_key(end_date or _today_key())
    end_day = date(
        int(end_key[:4]),
        int(end_key[4:6]),
        int(end_key[6:8]),
    )
    start_key = (end_day - timedelta(days=365 * years)).strftime("%Y%m%d")
    summary: dict[str, Any] = {
        "mode": "backfill",
        "years": years,
        "start_date": start_key,
        "end_date": end_key,
        "apis": {},
    }
    # income/bs/cf 的 period 全市场需更高权限（当前 token 报 ts_code 必填）：
    # 按 ann_date 逐日拉全市场当天公告（财报季集中，非财报季空返回）
    window = run_ann_date_window(
        start_key,
        end_key,
        db_path=db_path,
        page_size=page_size,
        dry_run=False,
    )
    summary["apis"] = window["apis"]
    summary["days"] = window["days"]
    return summary


def run_incremental(
    ann_date: date | datetime | str | None = None,
    *,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """按公告日补当天三大表，财报季每天重复运行也安全。"""
    ann_key = _date_key(ann_date or _today_key())
    summary: dict[str, Any] = {"mode": "incremental", "ann_date": ann_key, "apis": {}}
    for api_name in STATEMENT_APIS:
        rows = fetch_statement_pages(api_name, ann_date=ann_key, page_size=page_size)
        summary["apis"][api_name] = {
            "fetched": len(rows),
            "written": persist_statement_items(api_name, rows, db_path=db_path),
        }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tushare 三大财务报表本地采集")
    parser.add_argument(
        "--backfill",
        nargs="?",
        const=1,
        type=int,
        metavar="YEARS",
        help="回刷最近 N 年公告；不带值默认 1 年",
    )
    parser.add_argument("--date", help="增量公告日 YYYYMMDD；默认北京时间当天")
    parser.add_argument(
        "--since",
        help="从该公告日（含）补到 --until 或今天，YYYYMMDD。先加 --dry-run",
    )
    parser.add_argument("--until", help="--since 的结束公告日，默认北京时间当天")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要补的公告日窗口，不请求 Tushare、不写库",
    )
    parser.add_argument("--db-path", default=None, help="可选 SQLite 路径（测试/本地）")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    args = parser.parse_args(argv)
    if args.backfill is not None and args.backfill <= 0:
        parser.error("--backfill 必须为正整数")
    if args.backfill is not None and (args.date or args.since):
        parser.error("--backfill 与 --date/--since 不能同时使用")
    if args.since and args.date:
        parser.error("--since 与 --date 不能同时使用")
    if args.until and not args.since:
        parser.error("--until 只能和 --since 一起使用")
    if args.page_size <= 0:
        parser.error("--page-size 必须为正整数")

    try:
        if args.dry_run and args.backfill is None and not args.since:
            target = _date_key(args.date or _today_key())
            summary = {
                "mode": "incremental",
                "dry_run": True,
                "ann_date": target,
                "apis": {
                    api: {"planned_days": 1, "fetched": 0, "written": 0}
                    for api in STATEMENT_APIS
                },
            }
        elif args.since:
            summary = run_ann_date_window(
                args.since,
                args.until,
                db_path=args.db_path,
                page_size=args.page_size,
                dry_run=args.dry_run,
            )
        elif args.backfill is not None and args.dry_run:
            end_key = _today_key()
            end_day = date(int(end_key[:4]), int(end_key[4:6]), int(end_key[6:8]))
            start_key = (end_day - timedelta(days=365 * args.backfill)).strftime("%Y%m%d")
            summary = run_ann_date_window(
                start_key,
                end_key,
                db_path=args.db_path,
                page_size=args.page_size,
                dry_run=True,
            )
            summary["mode"] = "backfill"
            summary["years"] = args.backfill
        else:
            summary = (
                run_backfill(
                    args.backfill, db_path=args.db_path, page_size=args.page_size
                )
                if args.backfill is not None
                else run_incremental(
                    args.date, db_path=args.db_path, page_size=args.page_size
                )
            )
    except Exception as exc:  # pragma: no cover - CLI 错误由日志/退出码覆盖
        LOGGER.exception("financial statement crawl failed")
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
