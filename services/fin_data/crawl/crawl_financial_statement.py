"""Tushare 三大财务报表的本地回刷与每日增量采集。

表结构由 ``migrations/`` 管理，本脚本只调用 Tushare 并写入已存在的
``fundamental_financial_statement``，不会在运行时执行 DDL。

这条链路实际只拉 ``income`` / ``balancesheet`` / ``cashflow``。
``fina_indicator`` 不在本脚本里。

Tushare 现在强制这三类接口带 ``ts_code``，只按 ``ann_date`` 窗口拉全市场
会直接失败，本地公告日水位就停住。本脚本改为按股票循环：

1. 优先用 ``disclosure_date`` 找出窗口内实际披露的 ts_code；
2. 接口不可用时，改查本地公告/预告，再不行就按日调 ``forecast``；
3. 以上都拿不到候选时，退化为沪深京在市 equity 全量逐只，并按每分钟配额节流；
4. 单只失败会重试，仍失败则跳过。失败比例在阈值内才推进水位，并打明确告警。

用法（在 ``services/fin_data`` 下）：

    python3 crawl/crawl_financial_statement.py --since 20260902 --dry-run
    python3 crawl/crawl_financial_statement.py --since 20260902
    python3 crawl/crawl_financial_statement.py --ts-codes 600519.SH --since 20260902
    python3 crawl/crawl_financial_statement.py

``--backfill N`` 按公告日期回刷最近 N 年；不带 ``--backfill`` 且不带
``--since`` 时只补指定公告日（默认北京时间当天）。``--dry-run`` 只打印
窗口，不请求 Tushare、不写库、不推进水位。写入仍按
``instrument_id + report_type + end_date + statement_type`` upsert。
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 支持 ``python crawl/crawl_financial_statement.py`` 与包导入。
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from crawl import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from core.symbol_utils import SymbolError, a_share_listed_equity_sql, to_symbol
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records
from sync.watermark import advance_watermark, build_watermark_key, read_watermark

LOGGER = logging.getLogger("crawl_financial_statement")
BEIJING_TZ = timezone(timedelta(hours=8))
UPSERT_BATCH_SIZE = 500
DEFAULT_PAGE_SIZE = 2000
MAX_PAGES = 100
TUSHARE_MAX_OFFSET = 100_000
# 财务类接口常见积分档大约 80 次/分钟。取这个上限，避免补跑打满配额。
DEFAULT_RATE_PER_MIN = 80.0
# 单只 3 次仍失败就跳过。超过这个比例不推进水位。
STOCK_MAX_ATTEMPTS = 3
MAX_FAILURE_RATIO = 0.05
DISCLOSURE_LOOKBACK_DAYS = 400
DISCLOSURE_PAGE_SIZE = 3000
WATERMARK_TARGET = "fundamental_financial_statement"
WATERMARK_SOURCE = "tushare"
WATERMARK_KEY = build_watermark_key("financial_statement", "A", "ALL", "tushare")
FINANCIAL_ANN_KEYWORDS = (
    "年度报告",
    "半年度报告",
    "季度报告",
    "财务报告",
    "财务报表",
    "业绩快报",
    "业绩预告",
)
# 本地若已有预告表，用来补 disclosure_date 漏掉的代码。表不存在就跳过。
_LOCAL_FORECAST_TABLES = ("fina_forecast", "tushare_forecast")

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


class IntervalPacer:
    """按每分钟配额把相邻请求拉开。``sleep`` 可注入，测试不必真等待。"""

    def __init__(
        self,
        rate_per_min: float = DEFAULT_RATE_PER_MIN,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not math.isfinite(rate_per_min) or rate_per_min <= 0:
            raise ValueError("rate_per_min must be a finite positive number")
        self.rate_per_min = float(rate_per_min)
        self.interval_s = 60.0 / self.rate_per_min
        self._sleep = sleep
        self._clock = clock
        self._next = 0.0
        self.waits = 0

    def wait(self) -> float:
        now = self._clock()
        delay = self._next - now
        if delay > 0:
            self._sleep(delay)
        else:
            delay = 0.0
        after = self._clock()
        self._next = max(self._next, after) + self.interval_s
        self.waits += 1
        return max(0.0, delay)


def fetch_statement_page(
    api_name: str,
    *,
    ts_code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    ann_date: str | None = None,
    period: str | None = None,
    offset: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
    pacer: IntervalPacer | None = None,
) -> list[dict[str, Any]]:
    """拉取一页。三大表必须带 ts_code，日期窗口只作为该股票的公告日过滤。"""
    if api_name not in STATEMENT_APIS:
        raise ValueError(f"unsupported statement api: {api_name}")
    code = _normalize_ts_code(ts_code)
    if not code:
        raise ValueError(
            f"{api_name} 必须带 ts_code：Tushare 已不再接受只按 ann_date 拉全市场"
        )
    kwargs: dict[str, Any] = {"ts_code": code, "limit": page_size}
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
    if pacer is not None:
        pacer.wait()
    return _records(_tushare_call(api_name, **kwargs))


def fetch_statement_pages(
    api_name: str,
    *,
    ts_code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    ann_date: str | None = None,
    period: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    pacer: IntervalPacer | None = None,
) -> list[dict[str, Any]]:
    """按 Tushare limit/offset 分页。单只历史通常远小于一页，截断视为失败。"""
    page_size = max(1, min(int(page_size), 5000))
    rows: list[dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        if offset >= TUSHARE_MAX_OFFSET:
            raise RuntimeError(
                f"{api_name} {ts_code} offset {offset} exceeds Tushare limit "
                f"{TUSHARE_MAX_OFFSET}"
            )
        page = fetch_statement_page(
            api_name,
            ts_code=ts_code,
            start_date=start_date,
            end_date=end_date,
            ann_date=ann_date,
            period=period,
            offset=offset,
            page_size=page_size,
            pacer=pacer,
        )
        rows.extend(page)
        if len(page) < page_size:
            return rows
        offset += len(page)
    raise RuntimeError(f"{api_name} {ts_code} 分页达到 MAX_PAGES={MAX_PAGES}")


def _date_range(start_key: str, end_key: str):
    start = date(int(start_key[:4]), int(start_key[4:6]), int(start_key[6:8]))
    end = date(int(end_key[:4]), int(end_key[4:6]), int(end_key[6:8]))
    while start <= end:
        yield start.strftime("%Y%m%d")
        start += timedelta(days=1)


def _parse_key(key: str) -> date:
    return date(int(key[:4]), int(key[4:6]), int(key[6:8]))


def _next_date_key(key: str) -> str:
    return (_parse_key(key) + timedelta(days=1)).strftime("%Y%m%d")


def _normalize_ts_code(raw: Any) -> str | None:
    text = _text(raw)
    if not text:
        return None
    try:
        symbol = to_symbol(text)
    except SymbolError:
        return None
    market = symbol.rsplit(".", 1)[-1]
    if market not in {"SH", "SZ", "BJ"}:
        return None
    return symbol


def _mapping(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return {key: row[key] for key in row.keys()}
    return {}


def _safe_rollback(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:
        LOGGER.debug("rollback skipped", exc_info=True)


def _is_rate_limit_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("429", "频率", "限流", "rate limit", "too many", "每分钟")
    )


def _is_hard_rejection(exc: BaseException) -> bool:
    """参数或权限被拒，重试同一形状的请求没有意义。"""
    if _is_rate_limit_error(exc):
        return False
    text = str(exc)
    lowered = text.lower()
    markers = ("必填", "必传", "required", "权限不足", "没有接口", "permission")
    return any(marker in text or marker in lowered for marker in markers)


def _retry_delay(exc: BaseException, attempt: int) -> float:
    if _is_rate_limit_error(exc):
        return min(60.0, 15.0 * attempt)
    return min(8.0, 2.0 ** max(0, attempt - 1))


def _ann_in_window(row: dict[str, Any], start_key: str, end_key: str) -> bool:
    ann = _compact_date(_pick(row, "ann_date", "f_ann_date"))
    if ann is None:
        return True
    return start_key <= ann <= end_key


def _disclosure_periods(start_key: str, end_key: str) -> list[str]:
    """窗口内可能被实际披露的报告期。多查几个季度，再在本地按日期过滤。"""
    start = _parse_key(start_key) - timedelta(days=DISCLOSURE_LOOKBACK_DAYS)
    end = _parse_key(end_key) + timedelta(days=120)
    periods: list[str] = []
    year = start.year
    while year <= end.year:
        for month, day in ((3, 31), (6, 30), (9, 30), (12, 31)):
            period = date(year, month, day)
            if start <= period <= end:
                periods.append(period.strftime("%Y%m%d"))
        year += 1
    return periods


def _disclosure_row_in_window(row: dict[str, Any], start_key: str, end_key: str) -> bool:
    actual = _compact_date(row.get("actual_date"))
    if actual and start_key <= actual <= end_key:
        return True
    ann = _compact_date(row.get("ann_date"))
    return actual is None and bool(ann) and start_key <= ann <= end_key


def _call_records(
    api_name: str,
    *,
    pacer: IntervalPacer,
    sleep: Callable[[float], None],
    stats: dict[str, int] | None = None,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    last: BaseException | None = None
    for attempt in range(1, STOCK_MAX_ATTEMPTS + 1):
        pacer.wait()
        if stats is not None:
            stats["discovery_calls"] = stats.get("discovery_calls", 0) + 1
        try:
            return _records(_tushare_call(api_name, **kwargs))
        except Exception as exc:
            last = exc
            LOGGER.warning(
                "%s 第 %s/%s 次失败: %s", api_name, attempt, STOCK_MAX_ATTEMPTS, exc
            )
            if _is_hard_rejection(exc) or attempt >= STOCK_MAX_ATTEMPTS:
                break
            sleep(_retry_delay(exc, attempt))
    assert last is not None
    raise last


def _fetch_disclosure_period(
    period: str,
    *,
    pacer: IntervalPacer,
    sleep: Callable[[float], None],
    stats: dict[str, int],
) -> list[dict[str, Any]] | None:
    rows: list[dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        if offset >= TUSHARE_MAX_OFFSET:
            LOGGER.warning("disclosure_date %s offset 触顶，放弃这份候选", period)
            return None
        kwargs: dict[str, Any] = {"end_date": period, "limit": DISCLOSURE_PAGE_SIZE}
        if offset:
            kwargs["offset"] = offset
        try:
            page = _call_records(
                "disclosure_date", pacer=pacer, sleep=sleep, stats=stats, **kwargs
            )
        except Exception as exc:
            LOGGER.warning("disclosure_date end_date=%s 不可用: %s", period, exc)
            if _is_hard_rejection(exc):
                raise
            return None
        rows.extend(page)
        if len(page) < DISCLOSURE_PAGE_SIZE:
            return rows
        offset += len(page)
    LOGGER.warning("disclosure_date %s 分页达到上限，放弃这份候选", period)
    return None


def discover_disclosure_codes(
    start_key: str,
    end_key: str,
    *,
    pacer: IntervalPacer,
    sleep: Callable[[float], None],
    stats: dict[str, int],
) -> list[str] | None:
    """返回窗口内有实际披露的 ts_code。接口不可用时返回 None，而不是空列表。"""
    found: set[str] = set()
    periods = _disclosure_periods(start_key, end_key)
    failed_periods = 0
    for period in periods:
        try:
            rows = _fetch_disclosure_period(
                period, pacer=pacer, sleep=sleep, stats=stats
            )
        except Exception as exc:
            LOGGER.warning("disclosure_date 报告期扫描中止: %s", exc)
            failed_periods = len(periods)
            break
        if rows is None:
            failed_periods += 1
            continue
        matched = 0
        for row in rows:
            if not _disclosure_row_in_window(row, start_key, end_key):
                continue
            code = _normalize_ts_code(_pick(row, "ts_code", "code"))
            if code:
                found.add(code)
                matched += 1
        LOGGER.info(
            "disclosure_date end_date=%s rows=%s matched=%s",
            period,
            len(rows),
            matched,
        )
    # 残缺的报告期清单不能当成“窗口内没有新公告”，否则会把水位向前推过缺口。
    if periods and failed_periods == 0:
        return sorted(found)

    # end_date 整段失败时，再试按实际披露日逐日取。第一天就失败则放弃。
    for day in _date_range(start_key, end_key):
        try:
            rows = _call_records(
                "disclosure_date",
                pacer=pacer,
                sleep=sleep,
                stats=stats,
                actual_date=day,
                limit=DISCLOSURE_PAGE_SIZE,
            )
        except Exception as exc:
            LOGGER.warning("disclosure_date actual_date=%s 不可用: %s", day, exc)
            return None
        if len(rows) >= DISCLOSURE_PAGE_SIZE:
            LOGGER.warning("disclosure_date actual_date=%s 可能被截断", day)
            return None
        for row in rows:
            code = _normalize_ts_code(_pick(row, "ts_code", "code"))
            if code:
                found.add(code)
    return sorted(found)


def _title_like_sql(column: str = "a.title") -> str:
    return " OR ".join(
        f"{column} LIKE '%{keyword}%'" for keyword in FINANCIAL_ANN_KEYWORDS
    )


def _fetch_rows(conn: Any, sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    cursor = conn.execute(sql, tuple(params))
    return [_mapping(row) for row in cursor.fetchall()]


def discover_local_codes(conn: Any, start_key: str, end_key: str) -> list[str] | None:
    """本地公告和预告。一张表都没有时返回 None；查到了但没有命中则返回空列表。"""
    found: set[str] = set()
    available = False
    announcement_sql = (
        "SELECT i.symbol AS ts_code FROM text_announcement a "
        "JOIN core_instruments i ON i.id = a.instrument_id "
        "WHERE REPLACE(COALESCE(a.publish_date, ''), '-', '') >= %s "
        "AND REPLACE(COALESCE(a.publish_date, ''), '-', '') <= %s "
        f"AND ({_title_like_sql()})"
    )
    queries = [(announcement_sql, (start_key, end_key))]
    for table in _LOCAL_FORECAST_TABLES:
        queries.append(
            (
                f"SELECT ts_code FROM {table} "
                "WHERE REPLACE(COALESCE(ann_date, ''), '-', '') >= %s "
                "AND REPLACE(COALESCE(ann_date, ''), '-', '') <= %s",
                (start_key, end_key),
            )
        )
    for sql, params in queries:
        try:
            rows = _fetch_rows(conn, sql, params)
        except Exception as exc:
            LOGGER.info("本地候选查询跳过: %s", exc)
            _safe_rollback(conn)
            continue
        available = True
        for row in rows:
            code = _normalize_ts_code(_pick(row, "ts_code", "symbol", "code"))
            if code:
                found.add(code)
    if not available:
        return None
    return sorted(found)


def discover_forecast_codes(
    start_key: str,
    end_key: str,
    *,
    pacer: IntervalPacer,
    sleep: Callable[[float], None],
    stats: dict[str, int],
) -> list[str] | None:
    """业绩预告仍可按 ann_date 拉。空结果不是完整的财报清单，调用方不要据此收工。"""
    found: set[str] = set()
    for day in _date_range(start_key, end_key):
        try:
            rows = _call_records(
                "forecast",
                pacer=pacer,
                sleep=sleep,
                stats=stats,
                ann_date=day,
                limit=5000,
            )
        except Exception as exc:
            LOGGER.warning("forecast ann_date=%s 不可用: %s", day, exc)
            return None
        if len(rows) >= 5000:
            LOGGER.warning("forecast ann_date=%s 可能被截断", day)
            return None
        for row in rows:
            code = _normalize_ts_code(_pick(row, "ts_code", "code"))
            if code:
                found.add(code)
    return sorted(found)


def _codes_from_rows(rows: Sequence[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for row in rows:
        symbol = _text(row.get("symbol"))
        code = _normalize_ts_code(symbol) if symbol else None
        if code is None:
            raw_code = _text(row.get("code"))
            market = _text(row.get("market"))
            if raw_code and market:
                code = _normalize_ts_code(f"{raw_code}.{market}")
            else:
                code = _normalize_ts_code(row.get("ts_code"))
        if code and code not in seen:
            seen.add(code)
            found.append(code)
    return found


def load_listed_equity_codes(conn: Any) -> tuple[list[str], str]:
    """在市 A 股 equity。优先 core_instruments，空了再退到 a_stock_basic。"""
    listed = "UPPER(TRIM(COALESCE(list_status, ''))) IN ('', 'L')"
    strict_sql = (
        "SELECT symbol, code, market FROM core_instruments "
        f"WHERE {a_share_listed_equity_sql()} AND {listed} ORDER BY symbol"
    )
    legacy_sql = (
        "SELECT symbol, code, market FROM core_instruments "
        "WHERE market IN ('SH', 'SZ', 'BJ') "
        "AND COALESCE(is_index, 0) = 0 "
        "AND UPPER(TRIM(COALESCE(asset_type, 'EQUITY'))) "
        "IN ('EQUITY', 'STOCK', 'A_STOCK', 'ASHARE') "
        f"AND {listed} ORDER BY symbol"
    )
    basic_sql = (
        "SELECT ts_code, ts_code AS symbol FROM a_stock_basic "
        "WHERE UPPER(TRIM(COALESCE(list_status, ''))) = 'L' ORDER BY ts_code"
    )
    strict_rows: list[dict[str, Any]] | None = None
    try:
        strict_rows = _fetch_rows(conn, strict_sql, ())
    except Exception as exc:
        LOGGER.info("股票池 core_instruments 查询跳过: %s", exc)
        _safe_rollback(conn)
    if strict_rows is not None:
        codes = _codes_from_rows(strict_rows)
        if codes:
            return codes, "core_instruments"
    else:
        try:
            codes = _codes_from_rows(_fetch_rows(conn, legacy_sql, ()))
        except Exception as exc:
            LOGGER.info("股票池 core_instruments 旧列查询跳过: %s", exc)
            _safe_rollback(conn)
        else:
            if codes:
                return codes, "core_instruments"
    try:
        return _codes_from_rows(_fetch_rows(conn, basic_sql, ())), "a_stock_basic"
    except Exception as exc:
        LOGGER.info("股票池 a_stock_basic 查询跳过: %s", exc)
        _safe_rollback(conn)
        return [], "unavailable"


def _max_statement_ann_date(conn: Any) -> str | None:
    row = conn.execute(
        "SELECT MAX(ann_date) AS d FROM fundamental_financial_statement"
    ).fetchone()
    if not row:
        return None
    mapped = _mapping(row)
    raw = mapped.get("d") if mapped else row[0]
    return _compact_date(raw)


def _resolve_floor(conn: Any) -> tuple[str | None, str]:
    """已有水位。表里没有记录时，用当前最大 ann_date 钉住，避免部分写入把缺口跳过。"""
    try:
        stored = read_watermark(
            conn,
            target=WATERMARK_TARGET,
            source=WATERMARK_SOURCE,
            watermark_key=WATERMARK_KEY,
        )
    except Exception as exc:
        LOGGER.warning("读取水位失败: %s", exc)
        _safe_rollback(conn)
        return None, "watermark_unreadable"
    if stored:
        compact = _compact_date(stored)
        return compact, "watermark"
    try:
        floor = _max_statement_ann_date(conn)
    except Exception as exc:
        LOGGER.warning("读取最大 ann_date 失败: %s", exc)
        _safe_rollback(conn)
        return None, "none"
    if not floor:
        return None, "none"
    try:
        advance_watermark(
            conn,
            target=WATERMARK_TARGET,
            source=WATERMARK_SOURCE,
            watermark_key=WATERMARK_KEY,
            last_complete_date=floor,
        )
        conn.commit()
    except Exception as exc:
        LOGGER.error("无法钉住已有水位 %s: %s", floor, exc)
        _safe_rollback(conn)
        return floor, "pin_failed"
    LOGGER.info("水位表无记录，按最大 ann_date 钉住 %s", _iso_date(floor))
    return floor, "pinned_max_ann_date"


def _covers_forward(floor: str | None, start_key: str, end_key: str) -> bool:
    if floor is None:
        return True
    expected = _next_date_key(floor)
    return start_key <= expected <= end_key


def select_candidates(
    conn: Any,
    start_key: str,
    end_key: str,
    *,
    ts_codes: Sequence[str] | None,
    pacer: IntervalPacer,
    sleep: Callable[[float], None],
    stats: dict[str, int],
) -> tuple[list[str], str]:
    universe, universe_source = load_listed_equity_codes(conn)
    universe_set = set(universe) if universe else None
    if universe_source == "unavailable":
        universe_set = None
    if ts_codes is not None:
        codes = [_normalize_ts_code(code) for code in ts_codes]
        selected = [code for code in codes if code]
        LOGGER.info("定点补 %s 只，不推进全局水位", len(selected))
        return selected, "ts_codes"

    disclosed = discover_disclosure_codes(
        start_key, end_key, pacer=pacer, sleep=sleep, stats=stats
    )
    if disclosed is not None:
        local = discover_local_codes(conn, start_key, end_key) or []
        merged = sorted(set(disclosed).union(local))
        source = "disclosure_date" if not local else "disclosure_date+local"
        return _filter_universe(merged, universe_set, source), source

    LOGGER.warning("disclosure_date 拿不到候选，改查本地公告/预告")
    local = discover_local_codes(conn, start_key, end_key)
    if local:
        LOGGER.info("使用本地公告/预告 %s 只", len(local))
        return _filter_universe(local, universe_set, "local_announcement"), (
            "local_announcement"
        )

    LOGGER.warning("本地公告/预告没有可用候选，改按 ann_date 拉 forecast")
    forecast = discover_forecast_codes(
        start_key, end_key, pacer=pacer, sleep=sleep, stats=stats
    )
    if forecast:
        LOGGER.info("使用 forecast 候选 %s 只", len(forecast))
        return _filter_universe(forecast, universe_set, "forecast"), "forecast"

    if universe_source == "unavailable" or not universe:
        raise RuntimeError("在市 equity 股票池为空，拒绝空跑推进水位")
    LOGGER.warning(
        "披露和公告都不可用，退化为全量逐只。股票池=%s 数量=%s 节流=%s次/分钟",
        universe_source,
        len(universe),
        pacer.rate_per_min,
    )
    return universe, "full_universe"


def _filter_universe(
    codes: Sequence[str], universe: set[str] | None, source: str
) -> list[str]:
    if universe is None:
        LOGGER.warning("股票池不可用，%s 候选不做 equity 过滤", source)
        return sorted(set(codes))
    selected = sorted(code for code in set(codes) if code in universe)
    dropped = sorted(set(codes) - universe)
    if dropped:
        LOGGER.info(
            "%s 候选 %s 只，不在在市 equity 池中已跳过 %s 只",
            source,
            len(codes),
            len(dropped),
        )
    return selected


def _fetch_one_stock(
    ts_code: str,
    start_key: str,
    end_key: str,
    *,
    page_size: int,
    pacer: IntervalPacer,
    sleep: Callable[[float], None],
    db_path: str | None,
) -> tuple[dict[str, int], dict[str, int]] | None:
    """单只自己开关连接，避免全量补跑长时间占住连接池。"""
    last: BaseException | None = None
    for attempt in range(1, STOCK_MAX_ATTEMPTS + 1):
        conn = get_connection(db_path)
        try:
            bundles: dict[str, list[dict[str, Any]]] = {}
            for api_name in STATEMENT_APIS:
                rows = fetch_statement_pages(
                    api_name,
                    ts_code=ts_code,
                    start_date=start_key,
                    end_date=end_key,
                    page_size=page_size,
                    pacer=pacer,
                )
                bundles[api_name] = [
                    row for row in rows if _ann_in_window(row, start_key, end_key)
                ]
            fetched = {api: len(rows) for api, rows in bundles.items()}
            written = {
                api: persist_statement_items(api, rows, conn=conn, db_path=db_path)
                for api, rows in bundles.items()
            }
            return fetched, written
        except Exception as exc:
            last = exc
            _safe_rollback(conn)
            LOGGER.warning(
                "ts_code=%s 第 %s/%s 次失败: %s",
                ts_code,
                attempt,
                STOCK_MAX_ATTEMPTS,
                exc,
            )
        finally:
            conn.close()
        if attempt < STOCK_MAX_ATTEMPTS and last is not None:
            sleep(_retry_delay(last, attempt))
    LOGGER.error("ts_code=%s 重试后跳过: %s", ts_code, last)
    return None


def _empty_api_summary(days: int, *, dry_run: bool) -> dict[str, dict[str, int]]:
    summary: dict[str, dict[str, int]] = {}
    for api_name in STATEMENT_APIS:
        item = {"fetched": 0, "written": 0}
        if dry_run:
            item["planned_days"] = days
        summary[api_name] = item
    return summary


def _dry_run_summary(
    start_key: str,
    end_key: str,
    days: list[str],
    ts_codes: Sequence[str] | None,
) -> dict[str, Any]:
    selected = None
    if ts_codes is not None:
        selected = [code for code in (_normalize_ts_code(item) for item in ts_codes) if code]
    summary: dict[str, Any] = {
        "mode": "ann_date_window",
        "start_date": start_key,
        "end_date": end_key,
        "days": len(days),
        "dry_run": True,
        "candidate_source": "ts_codes" if selected is not None else "disclosure_date",
        "candidate_count": None if selected is None else len(selected),
        "estimated_statement_calls": (
            None if selected is None else len(selected) * len(STATEMENT_APIS)
        ),
        "statement_apis": list(STATEMENT_APIS),
        "watermark_advanced": False,
        "failure_ratio_ok": True,
        "note": (
            "不请求 Tushare、不写库、不推进水位。"
            "正式跑先用 disclosure_date 筛有实际披露的股票，"
            "拿不到再退回本地公告/预告和 forecast，最后才全量逐只。"
        ),
        "apis": _empty_api_summary(len(days), dry_run=True),
    }
    if selected is not None:
        summary["ts_codes"] = selected
    return summary


def _decide_watermark(
    *,
    floor: str | None,
    floor_basis: str,
    start_key: str,
    end_key: str,
    source: str,
    attempted: int,
    failed: int,
) -> tuple[bool, str | None, bool]:
    ratio = 0.0 if attempted <= 0 else failed / attempted
    ratio_ok = ratio <= MAX_FAILURE_RATIO
    if floor_basis in {"pin_failed", "watermark_unreadable"}:
        return False, "watermark_write_failed", ratio_ok
    if source == "ts_codes":
        return False, "ts_codes_point_repair", ratio_ok
    if not ratio_ok:
        return False, "failure_ratio_exceeded", False
    if floor is not None and end_key <= floor:
        return False, "already_current", True
    if not _covers_forward(floor, start_key, end_key):
        return False, "gap_before_window", True
    return True, None, True


def run_ann_date_window(
    start_date: date | datetime | str,
    end_date: date | datetime | str | None = None,
    *,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    dry_run: bool = False,
    pause_s: float | None = None,
    ts_codes: Sequence[str] | None = None,
    rate_per_min: float = DEFAULT_RATE_PER_MIN,
    pacer: IntervalPacer | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """按公告日窗口逐只补三大表。dry_run 只列出日期，不请求 Tushare、不写库。"""
    if sleep is None:
        sleep = time.sleep
    start_key = _date_key(start_date)
    end_key = _date_key(end_date or _today_key())
    if start_key > end_key:
        raise ValueError(f"start_date {start_key} 晚于 end_date {end_key}")
    days = list(_date_range(start_key, end_key))
    if dry_run:
        return _dry_run_summary(start_key, end_key, days, ts_codes)

    if pacer is None:
        interval = 60.0 / float(rate_per_min)
        if pause_s:
            interval = max(interval, float(pause_s))
        pacer = IntervalPacer(60.0 / interval, sleep=sleep)
    stats: dict[str, int] = {"discovery_calls": 0}
    conn = get_connection(db_path)
    try:
        floor, floor_basis = _resolve_floor(conn)
        codes, source = select_candidates(
            conn,
            start_key,
            end_key,
            ts_codes=ts_codes,
            pacer=pacer,
            sleep=sleep,
            stats=stats,
        )
        planned_calls = len(codes) * len(STATEMENT_APIS)
    finally:
        conn.close()
    LOGGER.info(
        "财务三大表窗口 %s..%s source=%s stocks=%s 预计报表请求=%s 发现请求=%s 节流=%s次/分钟",
        start_key,
        end_key,
        source,
        len(codes),
        planned_calls,
        stats["discovery_calls"],
        pacer.rate_per_min,
    )
    apis = _empty_api_summary(len(days), dry_run=False)
    failed_codes: list[str] = []
    for index, ts_code in enumerate(codes, start=1):
        result = _fetch_one_stock(
            ts_code,
            start_key,
            end_key,
            page_size=page_size,
            pacer=pacer,
            sleep=sleep,
            db_path=db_path,
        )
        if result is None:
            failed_codes.append(ts_code)
            status = "failed"
            fetched_n = 0
            written_n = 0
        else:
            fetched, written = result
            status = "ok"
            fetched_n = sum(fetched.values())
            written_n = sum(written.values())
            for api_name in STATEMENT_APIS:
                apis[api_name]["fetched"] += fetched.get(api_name, 0)
                apis[api_name]["written"] += written.get(api_name, 0)
        LOGGER.info(
            "财务三大表进度 %s/%s ts_code=%s status=%s fetched=%s written=%s failed=%s",
            index,
            len(codes),
            ts_code,
            status,
            fetched_n,
            written_n,
            len(failed_codes),
        )
    attempted = len(codes)
    failed = len(failed_codes)
    advance, hold_reason, ratio_ok = _decide_watermark(
        floor=floor,
        floor_basis=floor_basis,
        start_key=start_key,
        end_key=end_key,
        source=source,
        attempted=attempted,
        failed=failed,
    )
    ratio = 0.0 if attempted <= 0 else failed / attempted
    if not ratio_ok:
        LOGGER.error(
            "财务三大表失败比例 %.2f%% 超过阈值 %.2f%%（%s/%s），不推进水位。"
            "失败代码: %s",
            ratio * 100,
            MAX_FAILURE_RATIO * 100,
            failed,
            attempted,
            ",".join(failed_codes[:30]),
        )
    elif advance:
        conn = get_connection(db_path)
        try:
            advance_watermark(
                conn,
                target=WATERMARK_TARGET,
                source=WATERMARK_SOURCE,
                watermark_key=WATERMARK_KEY,
                last_complete_date=end_key,
            )
            conn.commit()
        finally:
            conn.close()
        if failed:
            LOGGER.warning(
                "财务三大表水位推进至 %s，但有 %s/%s 只失败"
                "（比例 %.2f%%，阈值 %.2f%%）。失败代码: %s",
                _iso_date(end_key),
                failed,
                attempted,
                ratio * 100,
                MAX_FAILURE_RATIO * 100,
                ",".join(failed_codes[:30]),
            )
        else:
            LOGGER.info("财务三大表水位推进至 %s", _iso_date(end_key))
    else:
        LOGGER.warning(
            "财务三大表本次不推进水位，原因=%s，当前水位=%s",
            hold_reason,
            _iso_date(floor) if floor else None,
        )
    return {
        "mode": "ann_date_window",
        "start_date": start_key,
        "end_date": end_key,
        "days": len(days),
        "dry_run": False,
        "candidate_source": source,
        "candidate_count": attempted,
        "universe_filter": floor_basis != "watermark_unreadable",
        "discovery_calls": stats["discovery_calls"],
        "estimated_statement_calls": planned_calls,
        "estimated_minutes": round(planned_calls / pacer.rate_per_min, 2),
        "rate_per_min": pacer.rate_per_min,
        "statement_apis": list(STATEMENT_APIS),
        "apis": apis,
        "stocks": {
            "attempted": attempted,
            "succeeded": attempted - failed,
            "failed": failed,
        },
        "failed_codes": failed_codes[:50],
        "failed_total": failed,
        "failure_ratio": ratio,
        "failure_ratio_threshold": MAX_FAILURE_RATIO,
        "failure_ratio_ok": ratio_ok,
        "watermark_before": _iso_date(floor) if floor else None,
        "watermark_basis": floor_basis,
        "watermark_advanced": advance,
        "watermark_value": _iso_date(end_key) if advance else (_iso_date(floor) if floor else None),
        "watermark_hold_reason": hold_reason,
    }


def run_backfill(
    years: int = 1,
    *,
    end_date: date | datetime | str | None = None,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    ts_codes: Sequence[str] | None = None,
    rate_per_min: float = DEFAULT_RATE_PER_MIN,
    pacer: IntervalPacer | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """回刷最近 N 年公告的三大表。按股票拉，不再按 ann_date 扫全市场。"""
    if years <= 0:
        raise ValueError("years must be positive")
    end_key = _date_key(end_date or _today_key())
    end_day = _parse_key(end_key)
    start_key = (end_day - timedelta(days=365 * years)).strftime("%Y%m%d")
    window = run_ann_date_window(
        start_key,
        end_key,
        db_path=db_path,
        page_size=page_size,
        dry_run=False,
        ts_codes=ts_codes,
        rate_per_min=rate_per_min,
        pacer=pacer,
        sleep=sleep,
    )
    window["mode"] = "backfill"
    window["years"] = years
    return window


def run_incremental(
    ann_date: date | datetime | str | None = None,
    *,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    ts_codes: Sequence[str] | None = None,
    rate_per_min: float = DEFAULT_RATE_PER_MIN,
    pacer: IntervalPacer | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """按公告日补当天三大表。重复运行靠 upsert，水位只在整段成功时前移。"""
    ann_key = _date_key(ann_date or _today_key())
    summary = run_ann_date_window(
        ann_key,
        ann_key,
        db_path=db_path,
        page_size=page_size,
        ts_codes=ts_codes,
        rate_per_min=rate_per_min,
        pacer=pacer,
        sleep=sleep,
    )
    summary["mode"] = "incremental"
    summary["ann_date"] = ann_key
    return summary


def _exit_ok(summary: dict[str, Any]) -> bool:
    if summary.get("dry_run"):
        return True
    if summary.get("watermark_hold_reason") == "watermark_write_failed":
        return False
    return bool(summary.get("failure_ratio_ok"))


def _parse_ts_codes_arg(raw: str | None, parser: argparse.ArgumentParser) -> list[str] | None:
    if raw is None:
        return None
    selected: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        code = _normalize_ts_code(part)
        if code and code not in seen:
            seen.add(code)
            selected.append(code)
    if not selected:
        parser.error("--ts-codes 没有有效的 A 股代码")
    return selected


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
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
        help="只打印将要补的公告日窗口，不请求 Tushare、不写库、不推进水位",
    )
    parser.add_argument(
        "--ts-codes",
        help="逗号分隔的 ts_code，只补这些股票，不推进全局水位",
    )
    parser.add_argument(
        "--rate-per-min",
        type=float,
        default=DEFAULT_RATE_PER_MIN,
        help=f"Tushare 调用节流，默认 {DEFAULT_RATE_PER_MIN:g} 次/分钟",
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
    if args.rate_per_min <= 0:
        parser.error("--rate-per-min 必须为正数")
    ts_codes = _parse_ts_codes_arg(args.ts_codes, parser)

    try:
        common = {
            "db_path": args.db_path,
            "page_size": args.page_size,
            "ts_codes": ts_codes,
            "rate_per_min": args.rate_per_min,
        }
        if args.dry_run and args.backfill is None and not args.since:
            target = _date_key(args.date or _today_key())
            summary = run_ann_date_window(
                target,
                target,
                dry_run=True,
                ts_codes=ts_codes,
                page_size=args.page_size,
            )
            summary["mode"] = "incremental"
            summary["ann_date"] = target
        elif args.since:
            summary = run_ann_date_window(
                args.since,
                args.until,
                dry_run=args.dry_run,
                **common,
            )
        elif args.backfill is not None and args.dry_run:
            end_key = _today_key()
            end_day = _parse_key(end_key)
            start_key = (end_day - timedelta(days=365 * args.backfill)).strftime(
                "%Y%m%d"
            )
            summary = run_ann_date_window(
                start_key,
                end_key,
                dry_run=True,
                ts_codes=ts_codes,
                page_size=args.page_size,
            )
            summary["mode"] = "backfill"
            summary["years"] = args.backfill
        elif args.backfill is not None:
            summary = run_backfill(args.backfill, **common)
        else:
            summary = run_incremental(args.date, **common)
    except Exception as exc:  # pragma: no cover - CLI 错误由日志/退出码覆盖
        LOGGER.exception("financial statement crawl failed")
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    exit_ok = _exit_ok(summary)
    print(json.dumps({"ok": exit_ok, **summary}, ensure_ascii=False, default=str))
    return 0 if exit_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
