"""港股 ETF 日线：整批 hk_daily(trade_date=) 不含的代码，按 ts_code 补进同一条写入路径。

Tushare ``hk_daily`` 文档把 ``trade_date`` 写成「某一日所有股票」，单次最多 5000 行。
2026-10-01 港交所名单里交易所买卖产品约 452 只。生产主表有这些 ETF，日线表没有它们。
日更不进 20:20 的 versioned sync，也不占 ``sync_definition`` 锁。它是
cron_store 任务 ``hk_etf_daily``，``20 21 * * 0-4``（0=周一）。非港股交易日
按交易日历跳过。当天还没有 bar 的上市 ETF 按 ``ts_code`` 拉，写入
``mirror_hk_daily``，再走 ``hk_daily`` canonical sink 进 ``market_daily_kline``。
不改 ``core_instruments.instrument_type``，ETF 仍是 ``etf``。最近一根已入库
bar 的 ``vol`` 有值且 ``<=0`` 时跳过。预算 1500 秒，停在 cron_store 1800 秒
超时之前；超预算记下仍缺数量后退出。

``jobs.rate_limit`` 里 ``hk_daily`` 的 3600 秒间隔是按日一次全市场留下的旧闸门，
这条逐只路径不用它。官方 ``hk_daily`` 文档没有每分钟配额。2026-09-02 的 10 次
短突发大约到 220 次/分钟，那不是全量上限。全量基准是 20 次/分钟（间隔 3 秒），
与上市股票逐只补抓相同，并且仍走主机上的全局 Tushare 限流器（默认 100 次/分钟）。
调用量估算取更慢的那个。没有一次调用能返回全部港股 ETF 收盘行情：
``hk_daily(trade_date=)`` 文档是当日股票，``fund_daily`` / ``rt_etf_k`` 是沪深
ETF，``rt_hk_k`` 是盘中实时快照，不能写进这条收盘日线。

Tushare 对这批 ETF 实测整段为空。空响应再走备用源：东财不复权（有成交额，
港元）为主，失败再走腾讯不复权 ``day``（成交额 NULL）。``vol<=0`` 不写。
写入同一张 ``mirror_hk_daily`` / ``market_daily_kline``，``source`` 标明
来源，``instrument_type`` 仍是 ``etf``。不进红 K，也不进上市股票完整性。
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from core.symbol_utils import SymbolError, parse_symbol

log = logging.getLogger("fin-data.sync.hk_etf_daily")

HK_DAILY_ROW_LIMIT = 5_000
# 全量基准上限，与 jobs.hk_daily_gap_fill 的默认间隔相同。0.3 秒只在短突发里测过。
DEFAULT_CALLS_PER_MIN = 20.0
DEFAULT_SLEEP_S = 60.0 / DEFAULT_CALLS_PER_MIN
MIN_SLEEP_S = 0.3
# jobs.tushare_global_limiter 的主机配额。3 秒间隔下它比 20 次/分钟更松。
DEFAULT_CLIENT_RATE_PER_MIN = 100.0
# cron_store.run_task_impl 的子进程超时是 1800 秒。1500 留出写库和退出。
# 452 只 × 3 秒 = 1356 秒，落在这个预算里。环境变量只能再缩短。
CRON_BUDGET_CEILING_S = 1500.0
CRON_EXPR = "20 21 * * 0-4"

FetchCall = Callable[..., Any]
WriteRows = Callable[[list[dict[str, Any]]], Any]
Sleeper = Callable[[float], None]
ConnectionFactory = Callable[[], Any]


def clamp_sleep(sleep_s: float) -> float:
    if sleep_s < MIN_SLEEP_S:
        return MIN_SLEEP_S
    return sleep_s


def _compact(value: Any) -> str:
    text = str(value or "").strip().replace("-", "")
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) < 8:
        raise ValueError(f"invalid date: {value!r}")
    return digits[:8]


def _iso(value: Any) -> str:
    compact = _compact(value)
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _parse_date(value: Any) -> date:
    return datetime.strptime(_compact(value), "%Y%m%d").date()


def hk_symbol(raw: Any) -> str | None:
    text = "" if raw is None else str(raw).strip()
    if not text:
        return None
    try:
        parsed = parse_symbol(text, "HK")
    except SymbolError:
        return None
    if parsed["market"] != "HK":
        return None
    return str(parsed["symbol"])


def symbols_in_rows(rows: Sequence[Mapping[str, Any]]) -> set[str]:
    found: set[str] = set()
    for row in rows:
        symbol = hk_symbol(row.get("ts_code") or row.get("symbol") or row.get("code"))
        if symbol:
            found.add(symbol)
    return found


def missing_etf_symbols(
    batch_rows: Sequence[Mapping[str, Any]],
    etf_symbols: Sequence[Any],
) -> list[str]:
    """整批结果里没有的 ETF。已经出现的不再逐只打。"""
    present = symbols_in_rows(batch_rows)
    missing: list[str] = []
    seen: set[str] = set()
    for raw in etf_symbols:
        symbol = hk_symbol(raw)
        if symbol is None or symbol in present or symbol in seen:
            continue
        seen.add(symbol)
        missing.append(symbol)
    return missing


def estimate_hk_etf_daily_calls(
    etf_count: int,
    start: str,
    end: str,
    *,
    sleep_s: float = DEFAULT_SLEEP_S,
    row_limit: int = HK_DAILY_ROW_LIMIT,
    client_rate_per_min: float = DEFAULT_CLIENT_RATE_PER_MIN,
) -> dict[str, Any]:
    """按 ts_code 拉区间的调用量。

    一只代码一天最多一行。日历跨度不超过 ``row_limit`` 天时，一次
    ``hk_daily(ts_code, start_date, end_date)`` 不会顶到 5000 行上限。
    整批 ``trade_date`` 一天一次，但不含这些 ETF，不能拿来当调用量。
    """
    if etf_count < 0:
        raise ValueError("etf_count must be >= 0")
    start_day = _parse_date(start)
    end_day = _parse_date(end)
    if end_day < start_day:
        raise ValueError("end before start")
    if row_limit <= 0:
        raise ValueError("row_limit must be positive")
    calendar_days = (end_day - start_day).days + 1
    calls_per_code = max(1, (calendar_days + row_limit - 1) // row_limit)
    api_calls = int(etf_count) * calls_per_code
    paced = clamp_sleep(sleep_s)
    pacing_s = api_calls * paced
    bucket_s = (
        api_calls / client_rate_per_min * 60.0 if client_rate_per_min > 0 else pacing_s
    )
    return {
        "etf_count": int(etf_count),
        "start": _iso(start_day),
        "end": _iso(end_day),
        "calendar_days": calendar_days,
        "row_limit": row_limit,
        "calls_per_code": calls_per_code,
        "api_calls": api_calls,
        "sleep_s": paced,
        "pacing_s": round(pacing_s, 1),
        "client_rate_per_min": client_rate_per_min,
        "client_bucket_s": round(bucket_s, 1),
        "elapsed_s": round(max(pacing_s, bucket_s), 1),
        "batch_trade_date_calls": calendar_days,
        "calls_per_min": round(60.0 / paced, 2) if paced else None,
        "note": (
            "整批 hk_daily(trade_date=) 按文档是当日股票，生产上这批 ETF 没有日线行，"
            "所以不把按日 1 次算进 ETF 调用量。逐只按区间拉。"
            "默认间隔 3 秒（20 次/分钟），与上市股票逐只补抓相同；"
            "官方 hk_daily 没有每分钟配额，10 次短突发约 220 次/分钟不作全量默认。"
            "主机全局限流器默认 100 次/分钟仍适用。3600 秒旧闸门不用于这条路径。"
            "fund_daily、rt_etf_k 是沪深 ETF，rt_hk_k 是盘中快照，都不能代替这次收盘补拉。"
            "Tushare 整段为空时改走东财不复权（成交额为港元），东财失败再走腾讯 day"
            "（成交额 NULL）。成交量≤0 的占位不写，也不覆盖已有行。"
        ),
        "fallback_policy": _fallback_policy(),
    }


def iter_calendar_windows(start: str, end: str, *, span_days: int = HK_DAILY_ROW_LIMIT):
    """把闭区间切成不超过 ``span_days`` 个日历日的窗口。"""
    if span_days <= 0:
        raise ValueError("span_days must be positive")
    cursor = _parse_date(start)
    last = _parse_date(end)
    while cursor <= last:
        window_end = min(last, cursor + timedelta(days=span_days - 1))
        yield cursor.strftime("%Y%m%d"), window_end.strftime("%Y%m%d")
        cursor = window_end + timedelta(days=1)


def _field(row: Any, key: str, index: int = 0) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except Exception:
        return row[index]


def load_listed_hk_etf_symbols(conn: Any) -> list[str]:
    """主表里上市的港股 ETF。不把 equity 算进来，也不改类型。"""
    cur = conn.cursor()
    cur.execute(
        "SELECT `symbol` FROM `core_instruments` "
        "WHERE UPPER(TRIM(COALESCE(`market`,'')))='HK' "
        "AND LOWER(TRIM(COALESCE(`instrument_type`,'')))='etf' "
        "AND LOWER(TRIM(COALESCE(`governance_flag`,'active')))<>'quarantine' "
        "AND COALESCE(`is_index`,0)=0 "
        "AND (`list_status` IS NULL OR UPPER(TRIM(`list_status`))='L') "
        "ORDER BY `symbol`"
    )
    symbols: list[str] = []
    seen: set[str] = set()
    for row in cur.fetchall():
        symbol = hk_symbol(_field(row, "symbol"))
        if symbol and symbol not in seen:
            seen.add(symbol)
            symbols.append(symbol)
    return symbols


def canonical_symbols_on_date(
    conn: Any,
    trade_date: str,
    symbols: Sequence[str],
) -> set[str]:
    """当天 ``market_daily_kline`` 里已经有 bar 的代码。"""
    if not symbols:
        return set()
    iso_day = _iso(trade_date)
    compact_day = _compact(trade_date)
    found: set[str] = set()
    cur = conn.cursor()
    chunk = 400
    for offset in range(0, len(symbols), chunk):
        part = list(symbols[offset : offset + chunk])
        placeholders = ",".join(["%s"] * len(part))
        cur.execute(
            "SELECT i.`symbol` AS symbol FROM `market_daily_kline` t "
            "JOIN `core_instruments` i ON i.`id`=t.`instrument_id` "
            f"WHERE t.`trade_date` IN (%s,%s) AND i.`symbol` IN ({placeholders})",
            [compact_day, iso_day, *part],
        )
        for row in cur.fetchall():
            symbol = hk_symbol(_field(row, "symbol"))
            if symbol:
                found.add(symbol)
    return found


def _records(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return [dict(row) for row in payload]
    from routes.tushare.routes_util import df_to_records

    return [dict(row) for row in df_to_records(payload)]


def _project_hk_daily(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    from data_mirror._schema import HK_DAILY_COLS

    projected: list[dict[str, Any]] = []
    for row in rows:
        symbol = hk_symbol(row.get("ts_code") or row.get("symbol"))
        if symbol is None:
            continue
        item = {column: row.get(column) for column in HK_DAILY_COLS}
        item["ts_code"] = symbol
        if item.get("trade_date") is not None:
            item["trade_date"] = _compact(item["trade_date"])
        projected.append(item)
    return projected


def _in_window(trade_date: Any, start: str, end: str) -> bool:
    try:
        compact = _compact(trade_date)
    except ValueError:
        return False
    return _compact(start) <= compact <= _compact(end)


def _default_fetch(api_name: str, **kwargs: Any) -> Any:
    from clients.tushare_client_pool import call as tushare_call

    return tushare_call(api_name, ttl=0, **kwargs)


def _default_limiter_wait() -> float:
    from jobs.tushare_global_limiter import (
        DEFAULT_GLOBAL_RATE_PER_MIN,
        shared_tushare_limiter,
    )

    return float(shared_tushare_limiter(DEFAULT_GLOBAL_RATE_PER_MIN).wait())


def _fallback_policy() -> dict[str, Any]:
    from clients.hk_daily_fallback import fallback_policy

    return fallback_policy()


def _select_fallback(fetch_call: FetchCall | None, override: FetchCall | None) -> FetchCall | None:
    from clients.hk_daily_fallback import select_fallback

    return select_fallback(injected=fetch_call is not None, override=override)


def _default_write(rows: list[dict[str, Any]]) -> int:
    from data_mirror._cache import _upsert_mirror_result
    from data_mirror._schema import TABLE_COLS
    from sync.hk_daily_fallback_store import write_hk_daily_if_absent

    tushare_rows = [
        row for row in rows if (row.get("source") or "tushare") == "tushare"
    ]
    fallback_rows = [
        row for row in rows if (row.get("source") or "tushare") != "tushare"
    ]
    written = 0
    if tushare_rows:
        table, cols = TABLE_COLS["hk_daily"]
        written += _written_count(
            _upsert_mirror_result(table, list(cols), tushare_rows),
            len(tushare_rows),
        )
    if fallback_rows:
        result = write_hk_daily_if_absent(fallback_rows)
        written += int(result.get("mirror_written") or 0)
    return written


def _fill_from_fallback(
    symbol: str,
    start: str,
    end: str,
    rows: list[dict[str, Any]],
    fallback: FetchCall | None,
    report: dict[str, Any],
) -> list[dict[str, Any]]:
    """Tushare 这一窗为空时才问备用源。有行就原样返回。"""

    if rows:
        return rows
    report["tushare_empty"] += 1
    if fallback is None:
        report["empty_codes"] += 1
        return []
    fetched = fallback(symbol, start, end)
    if not getattr(fetched, "ok", False):
        report["failed"] += 1
        report["fallback_errors"] += 1
        log.warning(
            "hk etf fallback %s %s-%s failed: %s",
            symbol,
            start,
            end,
            getattr(fetched, "error", None),
        )
        return []
    kept = [row for row in (getattr(fetched, "rows", None) or []) if _positive_vol(row.get("vol"))]
    if not kept:
        report["empty_codes"] += 1
        report["no_trade"] += 1
        return []
    report["fallback_rows"] += len(kept)
    source = str(getattr(fetched, "source", None) or "unknown")
    sources = report.setdefault("fallback_sources", {})
    sources[source] = int(sources.get(source) or 0) + 1
    return list(kept)


def _written_count(result: Any, fallback: int) -> int:
    if result is None:
        return fallback
    if isinstance(result, int):
        return result
    for name in ("mirror_written", "written"):
        value = getattr(result, name, None)
        if value is not None:
            return int(value)
    if isinstance(result, Mapping) and result.get("mirror_written") is not None:
        return int(result["mirror_written"])
    return fallback


def fetch_hk_daily_window(
    ts_code: str,
    start: str,
    end: str,
    *,
    fetch_call: FetchCall,
    row_limit: int = HK_DAILY_ROW_LIMIT,
    sleep_s: float = 0.0,
    sleeper: Sleeper | None = None,
    limiter_wait: Callable[[], Any] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """拉一只 ETF 的区间。顶到行数上限就对半拆，不把截断页写进去。

    返回 ``(rows, api_calls)``。截断后的拆分调用算进 ``api_calls``。
    """
    symbol = hk_symbol(ts_code)
    if symbol is None:
        raise ValueError(f"not an HK code: {ts_code!r}")
    start_compact = _compact(start)
    end_compact = _compact(end)
    if end_compact < start_compact:
        raise ValueError("end before start")
    calls = 0

    def _pull(window_start: str, window_end: str) -> list[dict[str, Any]]:
        nonlocal calls
        if calls and sleeper is not None and sleep_s > 0:
            sleeper(sleep_s)
        if limiter_wait is not None:
            limiter_wait()
        calls += 1
        if window_start == window_end:
            payload = fetch_call(
                "hk_daily", ts_code=symbol, trade_date=window_start
            )
        else:
            payload = fetch_call(
                "hk_daily",
                ts_code=symbol,
                start_date=window_start,
                end_date=window_end,
            )
        rows = [
            row
            for row in _project_hk_daily(_records(payload))
            if _in_window(row.get("trade_date"), window_start, window_end)
        ]
        span = (_parse_date(window_end) - _parse_date(window_start)).days
        if len(rows) >= row_limit and span > 0:
            midpoint = _parse_date(window_start) + timedelta(days=span // 2)
            left_end = midpoint.strftime("%Y%m%d")
            right_start = (midpoint + timedelta(days=1)).strftime("%Y%m%d")
            return _pull(window_start, left_end) + _pull(right_start, window_end)
        return rows

    return _pull(start_compact, end_compact), calls


class _BudgetExceeded(Exception):
    """本轮时间预算用完。不是上游失败。"""


def resolve_cron_budget(requested: float | None) -> float:
    """日更预算。缺省 1500 秒；传入或环境变量大于上限时压回 1500。"""
    if requested is None:
        raw = os.environ.get("FIN_DATA_HK_ETF_DAILY_BUDGET_SECONDS")
        if raw is None or str(raw).strip() == "":
            requested = CRON_BUDGET_CEILING_S
        else:
            try:
                requested = float(raw)
            except ValueError:
                requested = CRON_BUDGET_CEILING_S
    return min(CRON_BUDGET_CEILING_S, max(0.0, float(requested)))


def _non_positive_vol(value: Any) -> bool:
    """有成交量且不大于 0。NULL / 空串不是停牌证据，仍可打。"""
    if value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    try:
        return float(value) <= 0
    except (TypeError, ValueError):
        return False


def _positive_vol(value: Any) -> bool:
    if value is None or (isinstance(value, str) and not value.strip()):
        return False
    try:
        return float(value) > 0
    except (TypeError, ValueError):
        return False


def latest_mirror_vols(conn: Any, symbols: Sequence[str]) -> dict[str, Any] | None:
    """每只代码最近一根 ``mirror_hk_daily`` 的成交量。表不可读时返回 None。"""
    if not symbols:
        return {}
    cur = conn.cursor()
    try:
        cur.execute("SELECT 1 FROM `mirror_hk_daily` LIMIT 0")
    except Exception:  # noqa: BLE001 - 没有 mirror 就不按成交量过滤
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None
    found: dict[str, Any] = {}
    chunk = 400
    for offset in range(0, len(symbols), chunk):
        part = list(symbols[offset : offset + chunk])
        placeholders = ",".join(["%s"] * len(part))
        try:
            cur.execute(
                "SELECT m.`ts_code` AS ts_code, MAX(m.`vol`) AS last_vol "
                "FROM `mirror_hk_daily` m INNER JOIN ("
                "SELECT `ts_code`, MAX(REPLACE(COALESCE(`trade_date`,''), '-', '')) AS trade_date "
                "FROM `mirror_hk_daily` "
                f"WHERE `ts_code` IN ({placeholders}) "
                "GROUP BY `ts_code`"
                ") latest ON latest.`ts_code`=m.`ts_code` "
                "AND REPLACE(COALESCE(m.`trade_date`,''), '-', '')=latest.trade_date "
                "GROUP BY m.`ts_code`",
                part,
            )
            rows = cur.fetchall()
        except Exception:  # noqa: BLE001
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            return None
        for row in rows:
            symbol = hk_symbol(_field(row, "ts_code"))
            if symbol:
                found[symbol] = _field(row, "last_vol", 1)
    return found


def split_inactive_etfs(
    symbols: Sequence[str],
    vols: Mapping[str, Any] | None,
) -> tuple[list[str], list[str]]:
    """最近一根 vol<=0 的代码放进跳过名单。正成交量排在没有成交量记录的前面。"""
    if vols is None:
        return list(symbols), []
    active: list[str] = []
    unknown: list[str] = []
    inactive: list[str] = []
    for symbol in symbols:
        if symbol not in vols:
            unknown.append(symbol)
            continue
        vol = vols[symbol]
        if _non_positive_vol(vol):
            inactive.append(symbol)
        elif _positive_vol(vol):
            active.append(symbol)
        else:
            unknown.append(symbol)
    return active + unknown, inactive


def _finish_etf_report(
    report: dict[str, Any],
    *,
    planned: list[str],
    stopped: str,
    recovered: int,
) -> dict[str, Any]:
    report["stopped_reason"] = stopped
    report["not_attempted"] = max(0, len(planned) - int(report["attempted"]))
    report["still_missing"] = max(0, len(planned) - recovered)
    if stopped == "budget":
        report["status"] = "budget"
    elif report["failed"]:
        report["status"] = "partial"
    elif report["status"] != "skipped":
        report["status"] = "ok"
    return report


def supplement_hk_daily_etfs(
    trade_date: str,
    *,
    connection_factory: ConnectionFactory,
    fetch_call: FetchCall | None = None,
    fallback_fetch: FetchCall | None = None,
    write_rows: WriteRows | None = None,
    sleep_s: float = DEFAULT_SLEEP_S,
    sleeper: Sleeper = time.sleep,
    limiter_wait: Callable[[], Any] | None = None,
    clock: Callable[[], float] | None = None,
    budget_seconds: float | None = None,
    batch_rows: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """补当天还没有 canonical bar 的港股 ETF。

    不走 versioned sync。超预算停止并记下仍缺数量。最近一根 vol<=0 的代码跳过。
    """
    fetch = fetch_call or _default_fetch
    fallback = _select_fallback(fetch_call, fallback_fetch)
    write = write_rows or _default_write
    wait_global = limiter_wait or _default_limiter_wait
    clock = clock or time.monotonic
    paced = clamp_sleep(sleep_s)
    budget = resolve_cron_budget(budget_seconds)
    iso_day = _iso(trade_date)
    compact_day = _compact(trade_date)
    started = clock()
    report: dict[str, Any] = {
        "status": "ok",
        "trade_date": iso_day,
        "etf_universe": 0,
        "already_present": 0,
        "batch_covered": 0,
        "skipped_inactive": 0,
        "attempted": 0,
        "api_calls": 0,
        "fetched_rows": 0,
        "empty_codes": 0,
        "tushare_empty": 0,
        "no_trade": 0,
        "fallback_rows": 0,
        "fallback_errors": 0,
        "fallback_sources": {},
        "fallback_policy": _fallback_policy(),
        "failed": 0,
        "written": 0,
        "deleted": 0,
        "not_attempted": 0,
        "still_missing": 0,
        "stopped_reason": None,
        "budget_seconds": budget,
        "instrument_type": "etf",
        "interval_seconds": paced,
        "calls_per_min": round(60.0 / paced, 2) if paced else None,
        "lock": None,
    }
    conn = connection_factory()
    try:
        universe = load_listed_hk_etf_symbols(conn)
        present = canonical_symbols_on_date(conn, compact_day, universe)
        absent = [symbol for symbol in universe if symbol not in present]
        vols = latest_mirror_vols(conn, absent)
    finally:
        conn.close()
    report["etf_universe"] = len(universe)
    report["already_present"] = len(present)
    if batch_rows is not None:
        in_batch = symbols_in_rows(batch_rows)
        report["batch_covered"] = len(set(universe) & in_batch)
    planned, inactive = split_inactive_etfs(absent, vols)
    report["skipped_inactive"] = len(inactive)
    if not universe:
        report["status"] = "skipped"
        return _finish_etf_report(report, planned=[], stopped="skipped", recovered=0)
    if not planned:
        return _finish_etf_report(report, planned=[], stopped="complete", recovered=0)

    def guarded_wait() -> Any:
        if clock() - started >= budget:
            raise _BudgetExceeded()
        waited = wait_global()
        if clock() - started >= budget:
            raise _BudgetExceeded()
        return waited

    pending: list[dict[str, Any]] = []
    recovered = 0
    stopped = "complete"
    for symbol in planned:
        elapsed = clock() - started
        if report["attempted"] and elapsed + paced > budget:
            stopped = "budget"
            break
        if elapsed >= budget:
            stopped = "budget"
            break
        if report["attempted"]:
            sleeper(paced)
        try:
            rows, calls = fetch_hk_daily_window(
                symbol,
                compact_day,
                compact_day,
                fetch_call=fetch,
                sleep_s=paced,
                sleeper=sleeper,
                limiter_wait=guarded_wait,
            )
            report["attempted"] += 1
            report["api_calls"] += calls
        except _BudgetExceeded:
            stopped = "budget"
            break
        except Exception as exc:  # noqa: BLE001 - 一只失败不影响其余 ETF
            report["attempted"] += 1
            report["failed"] += 1
            log.warning("hk etf daily %s %s failed: %s", symbol, iso_day, exc)
            continue
        rows = _fill_from_fallback(symbol, compact_day, compact_day, rows, fallback, report)
        if not rows:
            continue
        recovered += 1
        report["fetched_rows"] += len(rows)
        pending.extend(rows)
    if pending:
        report["written"] = _written_count(write(pending), len(pending))
    return _finish_etf_report(
        report, planned=planned, stopped=stopped, recovered=recovered
    )


def run_scheduled_hk_etf_daily(
    *,
    today: date,
    explicit: str | None = None,
    connection_factory: ConnectionFactory,
    **kwargs: Any,
) -> dict[str, Any]:
    """cron_store 入口。非港股交易日不调上游。不申请 sync_definition 锁。"""
    from crawl.crawl_hk_kline_stats import resolve_hk_stats_date

    conn = connection_factory()
    try:
        decision = resolve_hk_stats_date(conn, explicit=explicit, today=today)
    finally:
        conn.close()
    if decision.action != "write" or not decision.trade_key:
        return {
            "status": "skipped",
            "stopped_reason": decision.reason,
            "trade_date": None,
            "calendar": decision.calendar,
            "api_calls": 0,
            "attempted": 0,
            "written": 0,
            "deleted": 0,
            "still_missing": 0,
            "not_attempted": 0,
            "instrument_type": "etf",
            "lock": None,
            "budget_seconds": resolve_cron_budget(kwargs.get("budget_seconds")),
        }
    report = supplement_hk_daily_etfs(
        decision.trade_key,
        connection_factory=connection_factory,
        **kwargs,
    )
    report["calendar"] = decision.calendar
    report["lock"] = None
    return report


def backfill_hk_etf_daily(
    symbols: Sequence[str],
    start: str,
    end: str,
    *,
    dry_run: bool,
    fetch_call: FetchCall | None = None,
    fallback_fetch: FetchCall | None = None,
    write_rows: WriteRows | None = None,
    sleep_s: float = DEFAULT_SLEEP_S,
    sleeper: Sleeper = time.sleep,
    limiter_wait: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """按日期区间逐只回补。``dry_run`` 只估算调用量，不打上游、不写库。"""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in symbols:
        symbol = hk_symbol(raw)
        if symbol and symbol not in seen:
            seen.add(symbol)
            normalized.append(symbol)
    estimate = estimate_hk_etf_daily_calls(
        len(normalized), start, end, sleep_s=sleep_s
    )
    report = {
        **estimate,
        "dry_run": dry_run,
        "fetched_rows": 0,
        "written": 0,
        "empty_codes": 0,
        "tushare_empty": 0,
        "no_trade": 0,
        "fallback_rows": 0,
        "fallback_errors": 0,
        "fallback_sources": {},
        "failed": 0,
        "deleted": 0,
        "instrument_type": "etf",
    }
    if dry_run:
        report["status"] = "dry_run"
        return report
    fetch = fetch_call or _default_fetch
    fallback = _select_fallback(fetch_call, fallback_fetch)
    write = write_rows or _default_write
    wait_global = limiter_wait or _default_limiter_wait
    paced = clamp_sleep(sleep_s)
    calls = 0
    for index, symbol in enumerate(normalized):
        if index:
            sleeper(paced)
        try:
            rows, used = fetch_hk_daily_window(
                symbol,
                start,
                end,
                fetch_call=fetch,
                sleep_s=paced,
                sleeper=sleeper,
                limiter_wait=wait_global,
            )
            calls += used
        except Exception as exc:  # noqa: BLE001
            report["failed"] += 1
            log.warning("hk etf backfill %s failed: %s", symbol, exc)
            continue
        rows = _fill_from_fallback(symbol, start, end, rows, fallback, report)
        if not rows:
            continue
        report["fetched_rows"] += len(rows)
        report["written"] += _written_count(write(rows), len(rows))
    report["api_calls"] = calls
    report["status"] = "partial" if report["failed"] else "ok"
    return report
