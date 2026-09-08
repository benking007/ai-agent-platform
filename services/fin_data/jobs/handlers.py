#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置任务执行体：daily_kline 回填 / 增量（批量 + 限频 + 进度 + 断点）。"""

from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from clients.tushare_client_pool import TushareSkillUnavailable
from clients.tushare_client_pool import call as tushare_call
from core.db_connection import get_connection
from core.symbol_utils import SymbolError, parse_ts_code
from jobs.bounded_call import call_with_timeout as _bounded_call_with_timeout
from core.job_errors import (
    JobRateLimitError,
    PermanentJobError,
    RetryableJobError,
    is_retryable_job_error,
)
from jobs.job_manager import JobContext
from jobs.rate_limit import (
    is_permanent,
    is_rate_limit,
    min_interval,
    pace,
    rate_limit_summary,
    record_global_rate_limit,
)
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync import adj_factor_backfill, daily_kline_backfill
from sync import tushare_financial_backfill as financial_backfill
from sync.us_daily import sync_us_daily

A_MARKETS = ("SH", "SZ", "BJ")
CN_CAL_MARKET = "SH"


def df_to_records(df: Any) -> list[dict]:
    if df is None:
        return []
    if isinstance(df, list):
        rows = df
    elif hasattr(df, "to_dict"):
        rows = df.to_dict(orient="records")
    else:
        rows = list(df)
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, float) and math.isnan(v):
                r[k] = None
    return rows


def _to_ymd(raw: Any) -> str:
    if raw is None:
        raise ValueError("日期为空")
    if isinstance(raw, datetime):
        return raw.strftime("%Y-%m-%d")
    if isinstance(raw, date):
        return raw.isoformat()
    s = str(raw).strip().replace("-", "")
    if len(s) != 8 or not s.isdigit():
        raise ValueError(f"无法解析日期: {raw!r}")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}"


def _to_yyyymmdd(raw: Any) -> str:
    return _to_ymd(raw).replace("-", "")


def _f(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(x) or math.isinf(x):
        return None
    return x


def _records_issue(
    recs: list[dict],
    start: str,
    end: str,
    label: str,
    *,
    exact_date: str | None = None,
) -> str | None:
    """校验响应非空且覆盖请求窗口，拒绝越界/陈旧数据。"""
    if not recs:
        return f"{label} empty"
    dates: list[str] = []
    for rec in recs:
        if not isinstance(rec, dict):
            return f"{label} invalid record: {rec!r}"
        try:
            dates.append(_to_ymd(rec.get("trade_date")))
        except (TypeError, ValueError) as ex:
            return f"{label} invalid trade_date: {ex}"
    min_date, max_date = min(dates), max(dates)
    if min_date < start or max_date > end:
        return f"{label} out of window: {min_date}~{max_date}, expected {start}~{end}"
    if max_date < end:
        return f"{label} stale: latest={max_date}, expected>={end}"
    if exact_date is not None and any(d != exact_date for d in dates):
        return f"{label} mixed dates: expected={exact_date}, got={min_date}~{max_date}"
    return None


def _latest_record_date(recs: list[dict]) -> str:
    return max(_to_ymd(rec.get("trade_date")) for rec in recs)


def parse_ts_codes(params: dict[str, Any]) -> list[str]:
    """params.ts_code / ts_codes / symbols / symbol → 归一 symbol 列表。"""
    raw: Any = (
        params.get("ts_codes")
        or params.get("symbols")
        or params.get("ts_code")
        or params.get("symbol")
    )
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace(";", ",").split(",")]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw]
    else:
        parts = [str(raw).strip()]
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if not p:
            continue
        try:
            sym = parse_ts_code(p)["symbol"]
        except SymbolError:
            continue
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out


def parse_markets(params: dict[str, Any]) -> list[str]:
    """返回桶：A / HK / US。默认 A（全市场增量）；有港美标的则自动带上。"""
    raw = params.get("markets") or params.get("market") or params.get("scope_markets")
    if raw is None or raw == "":
        codes = parse_ts_codes(params)
        if not codes:
            return ["A"]
        buckets: list[str] = []
        for c in codes:
            b = market_bucket(c)
            if b and b not in buckets:
                buckets.append(b)
        return buckets or ["A"]
    if isinstance(raw, str):
        parts = [p.strip().upper() for p in raw.replace(";", ",").split(",")]
    elif isinstance(raw, (list, tuple)):
        parts = [str(p).strip().upper() for p in raw]
    else:
        parts = [str(raw).strip().upper()]
    mapping = {
        "A": "A", "CN": "A", "ASHARE": "A", "ASHARES": "A",
        "SH": "A", "SZ": "A", "BJ": "A",
        "HK": "HK", "US": "US",
    }
    out: list[str] = []
    for p in parts:
        if not p:
            continue
        b = mapping.get(p)
        if b and b not in out:
            out.append(b)
    return out or ["A"]


def market_bucket(symbol: str) -> str:
    m = parse_ts_code(symbol)["market"]
    if m in A_MARKETS:
        return "A"
    if m == "HK":
        return "HK"
    return "US"


def tushare_code(symbol: str) -> str:
    """Tushare 接口码：美股去 .US，其余用归一 symbol。"""
    parsed = parse_ts_code(symbol)
    if parsed["market"] == "US":
        return parsed["code"]
    return parsed["symbol"]


def _list_trade_dates(start: str, end: str, market: str = CN_CAL_MARKET) -> list[str]:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date FROM `core_trade_calendar` "
            "WHERE market = %s AND is_trade_day = 1 "
            "AND trade_date BETWEEN %s AND %s ORDER BY trade_date ASC",
            (market, start, end),
        )
        rows = cur.fetchall()
        if rows:
            return [_to_ymd(r["trade_date"]) for r in rows]
        cur.execute(
            "SELECT cal_date FROM tushare_trade_cal "
            "WHERE is_open = 1 AND cal_date BETWEEN %s AND %s "
            "ORDER BY cal_date ASC",
            (start, end),
        )
        seen: set[str] = set()
        out: list[str] = []
        for r in cur.fetchall():
            d = _to_ymd(r["cal_date"])
            if d not in seen:
                seen.add(d)
                out.append(d)
        return out
    finally:
        conn.close()


def _latest_trade_day(market: str = CN_CAL_MARKET, asof: Optional[str] = None) -> Optional[str]:
    asof = asof or date.today().isoformat()
    dates = _list_trade_dates((date.today() - timedelta(days=21)).isoformat(), asof, market=market)
    return dates[-1] if dates else None


def _next_trade_day(after: str, market: str = CN_CAL_MARKET, until: Optional[str] = None) -> Optional[str]:
    until = until or date.today().isoformat()
    start = (datetime.strptime(after, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    dates = _list_trade_dates(start, until, market=market)
    return dates[0] if dates else None


def _max_kline_trade_date(markets: Optional[list[str]] = None) -> Optional[str]:
    conn = get_connection()
    try:
        cur = conn.cursor()
        if markets:
            inst_markets: list[str] = []
            for b in markets:
                if b == "A":
                    inst_markets.extend(A_MARKETS)
                else:
                    inst_markets.append(b)
            ph = ",".join(["%s"] * len(inst_markets))
            cur.execute(
                "SELECT MAX(k.trade_date) AS mx FROM `market_daily_kline` k "
                "JOIN `core_instruments` i ON i.id = k.instrument_id "
                f"WHERE i.market IN ({ph})",
                inst_markets,
            )
        else:
            cur.execute("SELECT MAX(trade_date) AS mx FROM `market_daily_kline`")
        row = cur.fetchone()
        if not row or row.get("mx") is None:
            return None
        return _to_ymd(row["mx"])
    finally:
        conn.close()


def incremental_window(params: dict[str, Any], cursor: Any) -> tuple[str, str]:
    """增量区间：params 优先，否则 max(trade_date)+1 .. 最近交易日。"""
    if params.get("start_date") and params.get("end_date"):
        start, end = _to_ymd(params["start_date"]), _to_ymd(params["end_date"])
        if start > end:
            raise ValueError("start_date 必须 <= end_date")
        return start, end

    latest = _latest_trade_day()
    if not latest:
        raise ValueError("找不到最近交易日")

    if params.get("start_date"):
        start = _to_ymd(params["start_date"])
        end = _to_ymd(params["end_date"]) if params.get("end_date") else latest
        if start > end:
            raise ValueError("start_date 必须 <= end_date")
        return start, end

    lookback = params.get("lookback_days") or params.get("days")
    if lookback:
        n = max(1, min(int(lookback), 15))
        dates = _list_trade_dates(
            (date.today() - timedelta(days=max(14, n * 3))).isoformat(),
            latest,
        )
        if not dates:
            raise ValueError("找不到最近交易日")
        return dates[-n], dates[-1]

    last_done = None
    if isinstance(cursor, dict):
        last_done = cursor.get("last_trade_date")
    max_td = last_done or _max_kline_trade_date(parse_markets(params))
    if max_td:
        nxt = _next_trade_day(max_td, until=latest)
        if nxt is None:
            return latest, latest
        return nxt, latest
    dates = _list_trade_dates((date.today() - timedelta(days=14)).isoformat(), latest)
    if not dates:
        raise ValueError("找不到最近交易日")
    return dates[-1], dates[-1]


def _lookup_instrument_id(ts_code: str) -> Optional[int]:
    try:
        parsed = parse_ts_code(ts_code)
    except SymbolError:
        return None
    symbol = parsed["symbol"]
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM `core_instruments` WHERE symbol = %s LIMIT 1",
            (symbol,),
        )
        row = cur.fetchone()
        return int(row["id"]) if row else None
    finally:
        conn.close()


def _load_instrument_cache(markets: Optional[list[str]] = None) -> dict[str, int]:
    conn = get_connection()
    try:
        cur = conn.cursor()
        if markets:
            ph = ",".join(["%s"] * len(markets))
            cur.execute(
                f"SELECT id, symbol FROM `core_instruments` WHERE market IN ({ph})",
                markets,
            )
        else:
            cur.execute("SELECT id, symbol FROM `core_instruments`")
        return {r["symbol"]: int(r["id"]) for r in cur.fetchall()}
    finally:
        conn.close()


def _executemany(sql: str, rows: list[tuple]) -> int:
    if not rows:
        return 0
    written = 0
    conn = get_connection()
    try:
        cur = conn.cursor()
        chunk = 500
        for i in range(0, len(rows), chunk):
            cur.executemany(sql, rows[i:i + chunk])
            conn.commit()
            written += len(rows[i:i + chunk])
        return written
    finally:
        conn.close()


def _upsert_market_daily(rows: list[tuple]) -> int:
    """幂等写入 market.daily_kline。UNIQUE(instrument_id, trade_date)。"""
    sql = (
        "INSERT INTO `market_daily_kline` "
        "(`instrument_id`,`trade_date`,`open`,`high`,`low`,`close`,"
        "`pre_close`,`change`,`pct_chg`,`vol`,`amount`,`vwap`,`cached_at`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE "
        "`open`=VALUES(`open`), `high`=VALUES(`high`), `low`=VALUES(`low`), "
        "`close`=VALUES(`close`), `pre_close`=VALUES(`pre_close`), "
        "`change`=VALUES(`change`), `pct_chg`=VALUES(`pct_chg`), "
        "`vol`=VALUES(`vol`), `amount`=VALUES(`amount`), "
        "`vwap`=VALUES(`vwap`), `cached_at`=VALUES(`cached_at`)"
    )
    return _executemany(sql, rows)


def _upsert_daily_basic(rows: list[tuple]) -> int:
    sql = (
        "INSERT INTO `market_daily_basic` "
        "(`instrument_id`,`trade_date`,`pe`,`pe_ttm`,`pb`,`ps`,`dv_ratio`,"
        "`total_mv`,`circ_mv`,`turnover_rate`,`volume_ratio`) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE "
        "`pe`=VALUES(`pe`), `pe_ttm`=VALUES(`pe_ttm`), `pb`=VALUES(`pb`), "
        "`ps`=VALUES(`ps`), `dv_ratio`=VALUES(`dv_ratio`), "
        "`total_mv`=VALUES(`total_mv`), `circ_mv`=VALUES(`circ_mv`), "
        "`turnover_rate`=VALUES(`turnover_rate`), `volume_ratio`=VALUES(`volume_ratio`)"
    )
    return _executemany(sql, rows)


def _upsert_adj_factor(rows: list[tuple]) -> int:
    sql = (
        "INSERT INTO `market_adj_factor` "
        "(`instrument_id`,`trade_date`,`adj_factor`) VALUES (%s,%s,%s) "
        "ON DUPLICATE KEY UPDATE `adj_factor`=VALUES(`adj_factor`)"
    )
    return _executemany(sql, rows)


def _row_from_tushare(rec: dict, instrument_id: int) -> tuple:
    trade_date = _to_ymd(rec.get("trade_date"))
    return (
        instrument_id,
        trade_date,
        _f(rec.get("open")),
        _f(rec.get("high")),
        _f(rec.get("low")),
        _f(rec.get("close")),
        _f(rec.get("pre_close")),
        _f(rec.get("change")),
        _f(rec.get("pct_chg")),
        _f(rec.get("vol")),
        _f(rec.get("amount")),
        _f(rec.get("vwap")),
        datetime.now(),
    )


def _basic_row(rec: dict, instrument_id: int) -> tuple:
    return (
        instrument_id,
        _to_ymd(rec.get("trade_date")),
        _f(rec.get("pe")),
        _f(rec.get("pe_ttm")),
        _f(rec.get("pb")),
        _f(rec.get("ps")),
        _f(rec.get("dv_ratio")),
        _f(rec.get("total_mv")),
        _f(rec.get("circ_mv")),
        _f(rec.get("turnover_rate")),
        _f(rec.get("volume_ratio")),
    )


def _adj_row(rec: dict, instrument_id: int) -> tuple:
    return (instrument_id, _to_ymd(rec.get("trade_date")), _f(rec.get("adj_factor")))


def _map_recs(
    recs: list[dict],
    cache: dict[str, int],
    builder,
    failed: list[str],
) -> list[tuple]:
    payload = []
    for r in recs:
        raw_code = r.get("ts_code") or ""
        try:
            sym = parse_ts_code(str(raw_code))["symbol"]
        except SymbolError:
            failed.append(str(raw_code))
            continue
        iid = cache.get(sym)
        if iid is None:
            failed.append(sym)
            continue
        try:
            payload.append(builder(r, iid))
        except Exception:
            failed.append(sym)
    return payload


def _tushare_with_retry(ctx: JobContext, api_name: str, **kwargs: Any) -> Any:
    max_retry = max(0, ctx.max_retry)
    # 港股等超低频接口：限频后不再短退避空转，交给调用方 fallback。
    hard_limit = min_interval(api_name) >= 60
    attempt = 0
    while True:
        waited = pace(api_name)
        if waited > 0:
            if waited > 30:
                ctx.log(f"跳过 {api_name} 长等待 {waited:.0f}s，改走兜底", "WARN")
                raise JobRateLimitError(
                    f"{api_name} paced {waited:.0f}s; use fallback"
                )
            ctx.log(f"限频等待 {api_name} sleep={waited:.1f}s", "WARN")
            ctx.heartbeat()
        try:
            return tushare_call(api_name, ttl=0, **kwargs)
        except Exception as ex:  # noqa: BLE001
            if is_permanent(ex):
                raise PermanentJobError(str(ex)) from ex
            cause = ex.__cause__ or ex.__context__
            transient_cause = (
                cause is not None and is_retryable_job_error(cause)
            )
            if is_rate_limit(ex) or transient_cause:
                if hard_limit or attempt >= max_retry:
                    raise JobRateLimitError(str(ex)) from ex
                event = record_global_rate_limit(api_name, attempt, ex)
                sleep_s = float(event["backoff_s"])
                ctx.log(
                    f"限频/瞬时错误 {api_name} retry={attempt + 1}/{max_retry} "
                    f"rate={event['old_rate_per_min']:.0f}→"
                    f"{event['new_rate_per_min']:.0f}/min sleep={sleep_s:.1f}s err={ex}",
                    "WARN",
                )
                time.sleep(sleep_s)
                attempt += 1
                ctx.heartbeat()
                if ctx.should_yield():
                    raise JobRateLimitError(str(ex)) from ex
                continue
            if isinstance(ex, TushareSkillUnavailable):
                raise PermanentJobError(str(ex)) from ex
            raise


def _recs_from_ohlc(symbol: str, rows: list[dict]) -> list[dict]:
    parsed = parse_ts_code(symbol)
    recs: list[dict] = []
    for row in rows:
        close = _f(row.get("close") or row.get("Close"))
        prev = recs[-1]["close"] if recs else _f(row.get("pre_close"))
        chg = (close - prev) if close is not None and prev is not None else None
        pct = (chg / prev * 100.0) if chg is not None and prev else None
        recs.append({
            "ts_code": parsed["symbol"],
            "trade_date": row["trade_date"],
            "open": _f(row.get("open") or row.get("Open")),
            "high": _f(row.get("high") or row.get("High")),
            "low": _f(row.get("low") or row.get("Low")),
            "close": close,
            "pre_close": prev,
            "change": chg,
            "pct_chg": pct,
            "vol": _f(row.get("vol") or row.get("volume") or row.get("Volume")),
            "amount": _f(row.get("amount")),
            "vwap": None,
        })
    return recs


def _call_with_timeout(fn: Callable[..., Any], timeout_s: float, *args: Any) -> Any:
    """等待阻塞兜底调用；超时线程总量由共享 capacity gate 严格限制。"""

    return _bounded_call_with_timeout(fn, timeout_s, *args)


def _raise_retryable_report_failures(report: dict[str, Any], label: str) -> None:
    retryable_count = sum(
        1
        for failure in report.get("failures") or []
        if failure.get("retryable")
    )
    if retryable_count:
        raise RetryableJobError(
            f"{label} has {retryable_count} retryable failure(s)"
        )


def _yf_history(symbol: str, start: str, end: str) -> list[dict]:
    """yfinance 日线兜底（港美）。end 按闭区间，内部 +1 天。"""
    import yfinance as yf  # type: ignore

    from clients.web_quote_yf import normalize_symbol as yf_norm

    parsed = parse_ts_code(symbol)
    yf_sym = yf_norm(parsed["symbol"], parsed["market"])
    end_excl = (datetime.strptime(end, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    t = yf.Ticker(yf_sym)
    df = t.history(start=start, end=end_excl, auto_adjust=False, actions=False)
    if df is None or getattr(df, "empty", True):
        return []
    raw: list[dict] = []
    for idx, row in df.iterrows():
        try:
            td = idx.date().isoformat() if hasattr(idx, "date") else _to_ymd(idx)
        except Exception:
            continue
        raw.append({
            "trade_date": td,
            "open": row.get("Open"),
            "high": row.get("High"),
            "low": row.get("Low"),
            "close": row.get("Close"),
            "vol": row.get("Volume"),
        })
    return _recs_from_ohlc(symbol, raw)


def _mirror_history(symbol: str, start: str, end: str) -> list[dict]:
    """本地读源兜底：shadow 默认回 mirror，canonical 模式直读主表。"""
    from data_mirror import read_local_rows

    parsed = parse_ts_code(symbol)
    if parsed["market"] == "HK":
        source, code = "hk_daily", parsed["symbol"]
    elif parsed["market"] == "US":
        source, code = "us_daily", parsed["code"]
    else:
        return []
    local_rows = read_local_rows(
        source,
        path="jobs.handlers.kline_fallback",
        ts_code=code,
        start_date=start,
        end_date=end,
        descending=False,
    )
    rows = []
    for row in local_rows:
        try:
            td = _to_ymd(row["trade_date"])
        except Exception:
            continue
        rec = dict(row)
        rec["trade_date"] = td
        rec["ts_code"] = parsed["symbol"]
        rows.append(rec)
    if not rows:
        raise RuntimeError(f"{source} empty {code} {start}~{end}")
    return rows


def _yahoo_v8_history(symbol: str, start: str, end: str) -> list[dict]:
    """Yahoo v8 chart 兜底（绕开 yfinance 429）。"""
    import asyncio

    from clients.web_quote_yf import normalize_symbol as yf_norm
    from clients.yahoo_finance_client import fetch_quote

    parsed = parse_ts_code(symbol)
    yf_sym = yf_norm(parsed["symbol"], parsed["market"])
    try:
        data = asyncio.run(fetch_quote(yf_sym, range="1mo", interval="1d", market=parsed["market"]))
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            data = loop.run_until_complete(
                fetch_quote(yf_sym, range="1mo", interval="1d", market=parsed["market"])
            )
        finally:
            loop.close()
    if not data or not data.get("success"):
        raise RuntimeError((data or {}).get("error") or "yahoo_v8 empty")
    raw: list[dict] = []
    for h in data.get("history") or []:
        d = str(h.get("date") or "")[:10]
        if not d or d < start or d > end:
            continue
        raw.append({
            "trade_date": d,
            "open": h.get("open"),
            "high": h.get("high"),
            "low": h.get("low"),
            "close": h.get("close"),
            "vol": h.get("volume"),
        })
    if not raw:
        raise RuntimeError("yahoo_v8 no bars in window")
    return _recs_from_ohlc(symbol, raw)


def _fetch_symbol_kline(
    ctx: JobContext,
    symbol: str,
    start: str,
    end: str,
    failed: list[str],
) -> list[dict]:
    bucket = market_bucket(symbol)
    api = {"A": "daily", "HK": "hk_daily", "US": "us_daily"}[bucket]
    code = tushare_code(symbol)
    source_issue: Optional[str] = None
    retryable_causes: list[BaseException] = []
    try:
        df = _tushare_with_retry(
            ctx, api,
            ts_code=code,
            start_date=_to_yyyymmdd(start),
            end_date=_to_yyyymmdd(end),
        )
        recs = df_to_records(df)
        if recs:
            source_issue = _records_issue(recs, start, end, f"{api} {symbol}")
            if source_issue is None:
                return recs
            ctx.log(f"{source_issue}，尝试港美兜底", "WARN")
        else:
            ctx.log(f"{api} {symbol} 空结果，尝试港美兜底", "WARN")
    except Exception as ex:  # noqa: BLE001
        if is_retryable_job_error(ex):
            retryable_causes.append(ex)
        if bucket == "A":
            failed.append(f"{symbol}:{ex}")
            ctx.log(f"{api} {symbol} 失败: {ex}", "ERROR")
            if retryable_causes:
                raise
            return []
        ctx.log(f"{api} {symbol} 失败，改走兜底: {ex}", "WARN")
    if bucket in ("HK", "US"):
        errors: list[str] = []
        for name, fn in (
            ("mirror", _mirror_history),
            ("yfinance", _yf_history),
            ("yahoo_v8", _yahoo_v8_history),
        ):
            try:
                recs = _call_with_timeout(fn, 25.0, symbol, start, end)
                if recs:
                    issue = _records_issue(recs, start, end, f"{name} {symbol}")
                    if issue is None:
                        ctx.log(f"{name} {symbol} recs={len(recs)}")
                        return recs
                    errors.append(issue)
                    ctx.log(issue, "WARN")
                else:
                    errors.append(f"{name}:empty")
            except Exception as yex:  # noqa: BLE001
                if is_retryable_job_error(yex):
                    retryable_causes.append(yex)
                errors.append(f"{name}:{yex}")
                ctx.log(f"{name} {symbol} 失败: {yex}", "WARN")
        failed.append(f"{symbol}:{' | '.join(errors)}")
        ctx.log(f"{symbol} 港美兜底均失败", "ERROR")
        if retryable_causes:
            raise RetryableJobError(
                f"{symbol} transient sources exhausted: {' | '.join(errors)}"
            ) from retryable_causes[-1]
        return []
    failure = source_issue or f"{api} {symbol} empty"
    failed.append(failure)
    ctx.log(failure, "ERROR")
    return []


def _want_aux(params: dict[str, Any]) -> tuple[bool, bool]:
    basic = params.get("include_basic")
    adj = params.get("include_adj")
    if basic is None:
        basic = True
    if adj is None:
        adj = True
    return bool(basic), bool(adj)


def _a_day_batch(
    ctx: JobContext,
    trade_date: str,
    cache: dict[str, int],
    want_basic: bool,
    want_adj: bool,
    failed: list[str],
    symbol_filter: Optional[set[str]] = None,
) -> dict[str, int]:
    """A 股单日：daily + daily_basic + adj_factor 各一次全市场，再按 instrument 批量 upsert。"""
    ymd = _to_yyyymmdd(trade_date)
    stats = {"kline": 0, "basic": 0, "adj": 0, "recs": 0}

    df = _tushare_with_retry(ctx, "daily", trade_date=ymd)
    recs = df_to_records(df)
    if symbol_filter:
        kept = []
        for r in recs:
            try:
                if parse_ts_code(str(r.get("ts_code") or ""))["symbol"] in symbol_filter:
                    kept.append(r)
            except SymbolError:
                continue
        recs = kept
    stats["recs"] = len(recs)
    issue = _records_issue(
        recs,
        trade_date,
        trade_date,
        f"A daily {trade_date}",
        exact_date=trade_date,
    )
    if issue:
        failed.append(issue)
        ctx.log(issue, "ERROR")
        return stats
    failure_start = len(failed)
    payload = _map_recs(recs, cache, _row_from_tushare, failed)
    if len(failed) > failure_start or not payload:
        failure = "; ".join(failed[failure_start:]) or f"A daily {trade_date}: no mappable rows"
        if len(failed) == failure_start:
            failed.append(failure)
        ctx.log(failure, "ERROR")
        return stats

    basic_payload: list[tuple] = []
    adj_payload: list[tuple] = []

    if want_basic:
        try:
            bdf = _tushare_with_retry(ctx, "daily_basic", trade_date=ymd)
            brecs = df_to_records(bdf)
            if symbol_filter:
                kept = []
                for r in brecs:
                    try:
                        if parse_ts_code(str(r.get("ts_code") or ""))["symbol"] in symbol_filter:
                            kept.append(r)
                    except SymbolError:
                        continue
                brecs = kept
            issue = _records_issue(
                brecs,
                trade_date,
                trade_date,
                f"A daily_basic {trade_date}",
                exact_date=trade_date,
            )
            if issue:
                failed.append(issue)
                ctx.log(issue, "ERROR")
                return stats
            failure_start = len(failed)
            basic_payload = _map_recs(brecs, cache, _basic_row, failed)
            if len(failed) > failure_start or not basic_payload:
                failure = (
                    "; ".join(failed[failure_start:])
                    or f"A daily_basic {trade_date}: no mappable rows"
                )
                if len(failed) == failure_start:
                    failed.append(failure)
                ctx.log(failure, "ERROR")
                return stats
        except Exception as ex:  # noqa: BLE001
            ctx.log(f"daily_basic {trade_date} 失败: {ex}", "WARN")
            failed.append(f"daily_basic:{trade_date}:{ex}")
            if is_retryable_job_error(ex):
                raise
            return stats

    if want_adj:
        try:
            adf = _tushare_with_retry(ctx, "adj_factor", trade_date=ymd)
            arecs = df_to_records(adf)
            if symbol_filter:
                kept = []
                for r in arecs:
                    try:
                        if parse_ts_code(str(r.get("ts_code") or ""))["symbol"] in symbol_filter:
                            kept.append(r)
                    except SymbolError:
                        continue
                arecs = kept
            issue = _records_issue(
                arecs,
                trade_date,
                trade_date,
                f"A adj_factor {trade_date}",
                exact_date=trade_date,
            )
            if issue:
                failed.append(issue)
                ctx.log(issue, "ERROR")
                return stats
            failure_start = len(failed)
            adj_payload = _map_recs(arecs, cache, _adj_row, failed)
            if len(failed) > failure_start or not adj_payload:
                failure = (
                    "; ".join(failed[failure_start:])
                    or f"A adj_factor {trade_date}: no mappable rows"
                )
                if len(failed) == failure_start:
                    failed.append(failure)
                ctx.log(failure, "ERROR")
                return stats
        except Exception as ex:  # noqa: BLE001
            ctx.log(f"adj_factor {trade_date} 失败: {ex}", "WARN")
            failed.append(f"adj_factor:{trade_date}:{ex}")
            if is_retryable_job_error(ex):
                raise
            return stats

    # 所有需要的响应和映射都通过校验后才落库，失败批次不推进水位、不覆盖旧值。
    stats["kline"] = _upsert_market_daily(payload)
    ctx.log(f"A daily {trade_date} recs={len(recs)} wrote={stats['kline']}")
    if want_basic:
        stats["basic"] = _upsert_daily_basic(basic_payload)
        ctx.log(f"A daily_basic {trade_date} recs={len(basic_payload)} wrote={stats['basic']}")
    if want_adj:
        stats["adj"] = _upsert_adj_factor(adj_payload)
        ctx.log(f"A adj_factor {trade_date} recs={len(adj_payload)} wrote={stats['adj']}")

    return stats


def _run_kline_job(ctx: JobContext, *, mode: str) -> str:
    params = dict(ctx.params())
    symbols = parse_ts_codes(params)
    markets = parse_markets(params)
    want_basic, want_adj = _want_aux(params)
    raw_cursor = ctx.cursor()
    cursor = raw_cursor if isinstance(raw_cursor, dict) else {}
    last_done = cursor.get("last_trade_date") if cursor else None
    last_symbol = cursor.get("last_symbol") if cursor else None
    run_start_last_done = last_done
    run_start_last_symbol = last_symbol

    if mode == "incremental":
        start, end = incremental_window(params, cursor)
    else:
        if not params.get("start_date") or not params.get("end_date"):
            raise ValueError("backfill daily_kline 需要 params.start_date / end_date")
        start, end = _to_ymd(params["start_date"]), _to_ymd(params["end_date"])
        if start > end:
            raise ValueError("start_date 必须 <= end_date")

    ctx.job["params"] = {
        **params,
        "start_date": start,
        "end_date": end,
        "markets": markets,
        "ts_codes": symbols,
    }
    cal_market = "HK" if markets == ["HK"] else ("US" if markets == ["US"] else CN_CAL_MARKET)
    dates = _list_trade_dates(start, end, market=cal_market)
    if last_done and mode in ("incremental", "backfill"):
        dates = [d for d in dates if d > last_done]
    if not dates:
        ctx.log(f"{mode} 无交易日可跑 window={start}~{end} last_cursor={last_done}")
        ctx.progress(done=1, total=1, cursor={"last_trade_date": last_done or end, "upserted": 0})
        ctx.step("fetch_upsert", status="done", progress=100, details={"dates": 0})
        return "done"

    # failed 只记录本次执行的错误；游标里的历史诊断信息不能让修复后的重试再次失败。
    failed: list[str] = []
    wrote_kline = int(cursor.get("upserted") or 0) if cursor else 0
    wrote_basic = 0
    wrote_adj = 0
    ctx.step("fetch_upsert", status="running")
    ctx.log(
        f"{mode} start window={dates[0]}~{dates[-1]} days={len(dates)} "
        f"markets={markets} symbols={symbols or 'ALL'} "
        f"aux=basic:{want_basic}/adj:{want_adj} rl={rate_limit_summary()}"
    )

    a_symbols = [s for s in symbols if market_bucket(s) == "A"]
    hk_symbols = [s for s in symbols if market_bucket(s) == "HK"]
    us_symbols = [s for s in symbols if market_bucket(s) == "US"]
    do_a = "A" in markets
    do_hk = "HK" in markets
    do_us = "US" in markets

    units = 0
    if do_a:
        if a_symbols:
            units += len(a_symbols)
        elif not symbols:
            units += len(dates)
    if do_hk:
        units += len(hk_symbols)
    if do_us:
        units += len(us_symbols)
    units = max(units, 1)
    done = 0
    ctx.progress(
        done=0,
        total=units,
        cursor={"mode": mode, "last_trade_date": last_done, "window": [dates[0], dates[-1]]},
    )

    if do_a:
        cache = _load_instrument_cache(list(A_MARKETS))
        ctx.log(f"A 标的缓存 inst={len(cache)}")
        if symbols and not a_symbols:
            ctx.log("A 市场已选但 ts_codes 无 A 股，跳过 A")
        elif symbols and a_symbols:
            # 子集：按标的拉区间（少次调用），再按日推进进度
            start_sym = 0
            if last_symbol and last_symbol in a_symbols:
                start_sym = a_symbols.index(last_symbol) + 1
            for si, sym in enumerate(a_symbols[start_sym:], start=start_sym):
                reason = ctx.should_yield()
                if reason:
                    ctx.save_cursor({
                        "last_trade_date": last_done,
                        "last_symbol": a_symbols[si - 1] if si else last_symbol,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    return reason
                iid = cache.get(sym) or _lookup_instrument_id(sym)
                if iid is None:
                    failure = f"A {sym}: instruments 找不到"
                    failed.append(failure)
                    ctx.log(failure, "ERROR")
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failure)
                failure_start = len(failed)
                recs = _fetch_symbol_kline(ctx, sym, dates[0], dates[-1], failed)
                if len(failed) > failure_start or not recs:
                    failure = "; ".join(failed[failure_start:]) or f"A {sym}: no usable data"
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failure)
                try:
                    kline_payload = [_row_from_tushare(r, iid) for r in recs]
                except Exception as ex:
                    failed.append(f"A {sym}: kline mapping failed: {ex}")
                    ctx.log(f"A {sym} kline 映射失败: {ex}", "ERROR")
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failed[-1]) from ex

                basic_payload: list[tuple] = []
                adj_payload: list[tuple] = []
                if want_basic or want_adj:
                    code = tushare_code(sym)
                    if want_basic:
                        try:
                            bdf = _tushare_with_retry(
                                ctx, "daily_basic", ts_code=code,
                                start_date=_to_yyyymmdd(dates[0]),
                                end_date=_to_yyyymmdd(dates[-1]),
                            )
                            brecs = df_to_records(bdf)
                            issue = _records_issue(
                                brecs,
                                dates[0],
                                dates[-1],
                                f"daily_basic {sym}",
                            )
                            if issue:
                                failed.append(issue)
                                ctx.log(issue, "WARN")
                            else:
                                basic_payload = [_basic_row(r, iid) for r in brecs]
                        except Exception as ex:  # noqa: BLE001
                            failed.append(f"daily_basic:{sym}:{ex}")
                            ctx.log(f"daily_basic {sym} 失败: {ex}", "WARN")
                            if is_retryable_job_error(ex):
                                raise
                    if want_adj and len(failed) == failure_start:
                        try:
                            adf = _tushare_with_retry(
                                ctx, "adj_factor", ts_code=code,
                                start_date=_to_yyyymmdd(dates[0]),
                                end_date=_to_yyyymmdd(dates[-1]),
                            )
                            arecs = df_to_records(adf)
                            issue = _records_issue(
                                arecs,
                                dates[0],
                                dates[-1],
                                f"adj_factor {sym}",
                            )
                            if issue:
                                failed.append(issue)
                                ctx.log(issue, "WARN")
                            else:
                                adj_payload = [_adj_row(r, iid) for r in arecs]
                        except Exception as ex:  # noqa: BLE001
                            failed.append(f"adj_factor:{sym}:{ex}")
                            ctx.log(f"adj_factor {sym} 失败: {ex}", "WARN")
                            if is_retryable_job_error(ex):
                                raise
                if len(failed) > failure_start:
                    failure = "; ".join(failed[failure_start:])
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failure)
                wrote = _upsert_market_daily(kline_payload)
                wrote_kline += wrote
                if want_basic:
                    wrote_basic += _upsert_daily_basic(basic_payload)
                if want_adj:
                    wrote_adj += _upsert_adj_factor(adj_payload)
                last_d = _latest_record_date(recs)
                ctx.log(f"A symbol {sym} recs={len(recs)} wrote={wrote}")
                done += 1
                ctx.progress(
                    done=min(done, units),
                    total=units,
                    cursor={
                        "last_trade_date": last_d,
                        "last_symbol": sym,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    },
                    processed_key=f"A:{sym}:{dates[0]}:{dates[-1]}",
                )
                ctx.heartbeat()
        else:
            for i, d in enumerate(dates):
                reason = ctx.should_yield()
                if reason:
                    ctx.save_cursor({
                        "last_trade_date": dates[i - 1] if i else last_done,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    return reason
                failure_start = len(failed)
                stats = _a_day_batch(ctx, d, cache, want_basic, want_adj, failed)
                if len(failed) > failure_start:
                    failure = "; ".join(failed[failure_start:])
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failure)
                wrote_kline += stats["kline"]
                wrote_basic += stats["basic"]
                wrote_adj += stats["adj"]
                done += 1
                ctx.progress(
                    done=min(done, units),
                    total=units,
                    cursor={
                        "last_trade_date": d,
                        "market": "A",
                        "upserted": wrote_kline,
                        "basic": wrote_basic,
                        "adj": wrote_adj,
                        "failed": failed[-50:],
                    },
                    processed_key=f"A:{d}",
                )
                ctx.heartbeat()

    def _run_overseas(bucket: str, slist: list[str], api_hint: str) -> Optional[str]:
        nonlocal done, wrote_kline, last_done
        if not slist:
            ctx.log(f"{bucket} 未指定 ts_codes，跳过全市场（限频无法日更 {api_hint} 全量）", "WARN")
            return None
        start_i = 0
        if last_symbol and last_symbol in slist:
            start_i = slist.index(last_symbol) + 1
        for si, sym in enumerate(slist[start_i:], start=start_i):
            reason = ctx.should_yield()
            if reason:
                ctx.save_cursor({
                    "last_trade_date": last_done,
                    "last_symbol": slist[si - 1] if si else last_symbol,
                    "upserted": wrote_kline,
                    "failed": failed[-50:],
                })
                return reason
            iid = _lookup_instrument_id(sym)
            if iid is None:
                failure = f"{bucket} {sym}: instruments 找不到"
                failed.append(failure)
                ctx.log(failure, "ERROR")
                ctx.save_cursor({
                    "last_trade_date": run_start_last_done,
                    "last_symbol": run_start_last_symbol,
                    "market": bucket,
                    "upserted": wrote_kline,
                    "failed": failed[-50:],
                })
                raise RuntimeError(failure)
            if bucket == "US":
                try:
                    result = sync_us_daily(
                        sym,
                        iid,
                        start_date=(
                            dates[0]
                            if mode != "incremental" or params.get("start_date")
                            else None
                        ),
                        fallback_start=dates[0],
                        end_date=dates[-1],
                        log=lambda message: ctx.log(message),
                    )
                except Exception as ex:
                    failure = f"US {sym}: {ex}"
                    failed.append(failure)
                    ctx.log(failure, "ERROR")
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "market": bucket,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failure) from ex
                wrote = result.canonical_written
                last_d = result.last_complete_date
                processed_start = result.start_date
                ctx.log(
                    f"US {sym} source={result.source} recs={result.rows_in} "
                    f"canonical={result.canonical_written} mirror={result.mirror_written} "
                    f"watermark={result.watermark_advanced}"
                )
            else:
                failure_start = len(failed)
                recs = _fetch_symbol_kline(ctx, sym, dates[0], dates[-1], failed)
                if len(failed) > failure_start or not recs:
                    failure = "; ".join(failed[failure_start:]) or f"{bucket} {sym}: no usable data"
                    ctx.save_cursor({
                        "last_trade_date": run_start_last_done,
                        "last_symbol": run_start_last_symbol,
                        "market": bucket,
                        "upserted": wrote_kline,
                        "failed": failed[-50:],
                    })
                    raise RuntimeError(failure)
                wrote = _upsert_market_daily([_row_from_tushare(r, iid) for r in recs])
                last_d = _latest_record_date(recs)
                processed_start = dates[0]
            wrote_kline += wrote
            last_done = last_d
            done += 1
            ctx.progress(
                done=min(done, units),
                total=units,
                cursor={
                    "last_trade_date": last_d,
                    "last_symbol": sym,
                    "market": bucket,
                    "upserted": wrote_kline,
                    "failed": failed[-50:],
                },
                processed_key=f"{bucket}:{sym}:{processed_start}:{dates[-1]}",
            )
            if bucket != "US":
                ctx.log(f"{bucket} {sym} recs={len(recs)} wrote={wrote}")
            ctx.heartbeat()
        return None

    if do_hk:
        y = _run_overseas("HK", hk_symbols, "hk_daily")
        if y:
            return y
    if do_us:
        y = _run_overseas("US", us_symbols, "us_daily")
        if y:
            return y

    if failed:
        uniq = []
        seen_f: set[str] = set()
        for x in failed:
            if x not in seen_f:
                seen_f.add(x)
                uniq.append(x)
        failed = uniq
        ctx.log(f"失败摘要 n={len(failed)} sample={failed[:8]}", "WARN")
        raise RuntimeError(f"partial_fail n={len(failed)}: {'; '.join(failed[:12])}"[:4000])

    ctx.progress(
        done=units,
        total=units,
        cursor={
            "last_trade_date": dates[-1],
            "upserted": wrote_kline,
            "basic": wrote_basic,
            "adj": wrote_adj,
            "failed": failed[-50:],
        },
        processed_key=f"{mode}:{dates[0]}:{dates[-1]}",
    )
    ctx.step(
        "fetch_upsert",
        status="done",
        progress=100,
        details={
            "wrote_kline": wrote_kline,
            "wrote_basic": wrote_basic,
            "wrote_adj": wrote_adj,
            "days": len(dates),
            "failed": len(failed),
        },
    )
    ctx.log(
        f"{mode} done kline={wrote_kline} basic={wrote_basic} adj={wrote_adj} "
        f"failed={len(failed)}"
    )
    return "done"


def backfill_daily_kline(ctx: JobContext) -> str:
    """指定区间日线回填。params: start_date, end_date, 可选 ts_code(s)/markets。"""
    return _run_kline_job(ctx, mode="backfill")


def incremental_daily(ctx: JobContext) -> str:
    """增量：默认 max(trade_date)+1 .. 最近交易日；可用 start/end/ts_codes/markets 限制。"""
    return _run_kline_job(ctx, mode="incremental")


def full_build_daily_kline(ctx: JobContext) -> str:
    """全量构建骨架：有区间则回填；仅单标的时默认近 365 天。"""
    params = dict(ctx.params())
    if not params.get("start_date"):
        if not parse_ts_codes(params):
            raise ValueError("full_build daily_kline 无 ts_code 时必须指定 start_date")
        params["start_date"] = (date.today() - timedelta(days=365)).isoformat()
    if not params.get("end_date"):
        params["end_date"] = date.today().isoformat()
    ctx.job["params"] = params
    ctx.log(f"full_build 转 backfill {params['start_date']}~{params['end_date']}")
    return backfill_daily_kline(ctx)


def _financial_codes(raw: Any) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        values = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        values = raw
    else:
        values = (raw,)
    return tuple(str(value).strip().upper() for value in values if str(value).strip())


def _financial_universe_hash(instruments: list[Any]) -> str:
    payload = [
        [item.instrument_id, item.market, item.upstream_code] for item in instruments
    ]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _financial_cooperative_sleep(ctx: JobContext, seconds: float) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        chunk = min(5.0, remaining)
        time.sleep(chunk)
        remaining -= chunk
        ctx.heartbeat()
        status = ctx.should_yield()
        if status:
            raise financial_backfill.BackfillControlYield(status)


def _finalize_financial_job(
    ctx: JobContext, *, run_id: str, succeeded: int, failed: int
) -> str:
    status = "failed" if failed > 0 else "done"
    ctx.step(
        "financial_backfill",
        status=status,
        progress=100,
        details={"run_id": run_id, "succeeded": succeeded, "failed": failed},
    )
    if failed > 0:
        raise RuntimeError(
            f"financial backfill partial failure: failed={failed} succeeded={succeeded}"
        )
    return "done"


def tushare_financial_backfill(ctx: JobContext) -> str:
    """A/HK/US finance parent handler with resumable symbol micro-shards."""
    params = dict(ctx.params())
    mode = str(params.get("mode") or "full")
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    confirm = params.get("confirm") or params.get("confirm_production_write")
    if mode == "pilot" and confirm != "PILOT":
        raise ValueError("pilot requires confirm=PILOT")
    if mode == "full" and confirm != "FULL":
        raise ValueError("full requires confirm=FULL")
    financial_backfill.require_mysql_production("jobs.tushare_financial_backfill")

    requested_phase = str(params.get("phase") or "all").lower()
    if requested_phase == "all":
        phases = financial_backfill.PHASE_ORDER
    elif requested_phase in financial_backfill.PHASES:
        phases = (requested_phase,)
    else:
        raise ValueError(f"unknown financial phase: {requested_phase}")
    micro_shard_size = int(
        params.get("micro_shard_size")
        or financial_backfill.DEFAULT_MICRO_SHARD_SIZE
    )
    if micro_shard_size <= 0:
        raise ValueError("micro_shard_size must be positive")
    rate_per_min = float(
        params.get("rate_per_min")
        or financial_backfill.DEFAULT_FINANCE_RATE_PER_MIN
    )
    start_date = str(params.get("start") or params.get("start_date") or financial_backfill.DEFAULT_START)
    end_date = str(params.get("end") or params.get("end_date") or financial_backfill.DEFAULT_END)

    markets = {financial_backfill.PHASES[phase][0] for phase in phases}
    instruments_by_market: dict[str, list[Any]] = {}
    for market in sorted(markets):
        default_limit = None
        if mode == "dry-run":
            default_limit = 3
        elif mode == "pilot":
            default_limit = 3 if market == "A" else 20 if market == "HK" else 50
        limit = params.get(f"{market.lower()}_limit", default_limit)
        codes = _financial_codes(params.get(f"symbols_{market.lower()}"))
        if codes is None and mode == "dry-run":
            codes = financial_backfill.DRY_RUN_CODES[market]
        elif codes is None and mode == "pilot":
            codes = financial_backfill.PILOT_CODES[market]
        instruments_by_market[market] = financial_backfill.load_instruments(
            market=market,
            codes=codes,
            limit=int(limit) if limit is not None else None,
        )

    all_instruments = [
        instrument
        for market in sorted(instruments_by_market)
        for instrument in instruments_by_market[market]
    ]
    universe_hash = _financial_universe_hash(all_instruments)
    shards = list(
        financial_backfill.iter_phase_micro_shards(
            instruments_by_market,
            phases=phases,
            micro_shard_size=micro_shard_size,
        )
    )
    cursor = ctx.cursor() if isinstance(ctx.cursor(), dict) else {}
    if cursor.get("universe_hash") and cursor["universe_hash"] != universe_hash:
        raise RuntimeError("financial universe changed; refusing unsafe cursor resume")
    completed_phase = cursor.get("phase")
    completed_shard = int(cursor.get("shard_no", -1))
    run_id = str(params.get("run_id") or cursor.get("run_id") or f"job-{ctx.job_id}")
    manifest_dir = Path(
        str(
            params.get("manifest_dir")
            or "/root/.fin-data/tushare-financial-manifests"
        )
    )
    writers: dict[str, Any] = {}
    endpoint_rate_per_min = float(
        params.get("endpoint_rate_per_min")
        or financial_backfill.DEFAULT_ENDPOINT_RATE_PER_MIN
    )
    endpoint_names = tuple(
        endpoint for phase in phases for endpoint in financial_backfill.PHASES[phase][1]
    )
    endpoint_limiters = financial_backfill.build_endpoint_limiters(
        endpoint_names,
        global_rate_per_min=rate_per_min,
        endpoint_rate_per_min=endpoint_rate_per_min,
        sleep=lambda seconds: _financial_cooperative_sleep(ctx, seconds),
    )
    phase_indexes = {phase: index for index, phase in enumerate(phases)}
    completed_phase_index = phase_indexes.get(completed_phase, -1)
    succeeded = int(cursor.get("succeeded") or 0)
    failed = int(cursor.get("failed") or 0)

    ctx.step("financial_backfill", status="running", progress=0)
    ctx.log(
        f"financial backfill run={run_id} phases={list(phases)} "
        f"shards={len(shards)} micro={micro_shard_size} "
        f"global_rate={rate_per_min:.0f}/min endpoint_rate={endpoint_rate_per_min:.0f}/min "
        f"universe_hash={universe_hash}"
    )
    for done_index, shard in enumerate(shards):
        phase_index = phase_indexes[shard.phase]
        if phase_index < completed_phase_index or (
            phase_index == completed_phase_index and shard.shard_no <= completed_shard
        ):
            continue
        status = ctx.should_yield()
        if status:
            return status
        writer = None
        if mode != "dry-run":
            writer = writers.get(shard.phase)
            if writer is None:
                writer = financial_backfill.RepairManifestWriter(
                    manifest_dir / f"{run_id}.{shard.phase}.jsonl",
                    run_id=run_id,
                )
                writers[shard.phase] = writer
        shard_id = f"{shard.phase}-{shard.shard_no:05d}"
        report = financial_backfill.run_backfill(
            shard.instruments,
            start_date=start_date,
            end_date=end_date,
            dry_run=mode == "dry-run",
            rate_per_min=rate_per_min,
            replay=bool(params.get("idempotency_replay")),
            endpoints=shard.endpoints,
            endpoint_limiters=endpoint_limiters,
            history_window_years=int(
                params.get("history_window_years")
                or financial_backfill.DEFAULT_HISTORY_WINDOW_YEARS
            ),
            resume=bool(params.get("resume", True)),
            canonical_only=bool(params.get("canonical_only", shard.market == "A")),
            rate_limit_retries=int(
                params.get("rate_limit_retries")
                or financial_backfill.DEFAULT_RATE_LIMIT_RETRIES
            ),
            manifest_writer=writer,
            shard_id=shard_id,
            should_yield=ctx.should_yield,
            heartbeat=ctx.heartbeat,
            log=lambda message: ctx.log(message),
        )
        if report.get("yielded"):
            return str(report["yielded"])
        _raise_retryable_report_failures(report, f"financial shard {shard_id}")
        succeeded += int(report["watermarks_advanced"])
        failed += int(report["failure_count"])
        last_instrument_id = (
            shard.instruments[-1].instrument_id if shard.instruments else None
        )
        shard_cursor = {
            "run_id": run_id,
            "dataset": shard.phase,
            "phase": shard.phase,
            "market": shard.market,
            "universe_hash": universe_hash,
            "shard_no": shard.shard_no,
            "last_instrument_id": last_instrument_id,
            "succeeded": succeeded,
            "failed": failed,
            "rate_limit_events": len(report["rate_limit_events"]),
        }
        ctx.progress(
            done=done_index + 1,
            total=len(shards),
            cursor=shard_cursor,
            processed_key=shard_id,
        )
        ctx.log(
            f"shard={shard_id} instruments={len(shard.instruments)} "
            f"watermarks={report['watermarks_advanced']} "
            f"failures={report['failure_count']} "
            f"rate_events={len(report['rate_limit_events'])}"
        )
    return _finalize_financial_job(
        ctx,
        run_id=run_id,
        succeeded=succeeded,
        failed=failed,
    )


def _adj_factor_cooperative_sleep(ctx: JobContext, seconds: float) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        chunk = min(5.0, remaining)
        time.sleep(chunk)
        remaining -= chunk
        ctx.heartbeat()
        status = ctx.should_yield()
        if status:
            raise adj_factor_backfill.BackfillControlYield(status)


def tushare_adj_factor_backfill(ctx: JobContext) -> str:
    """Resumable A/HK/US adjustment-factor backfill handler."""
    params = dict(ctx.params())
    mode = str(params.get("mode") or "full")
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    confirm = params.get("confirm") or params.get("confirm_production_write")
    if mode == "pilot" and confirm != "PILOT":
        raise ValueError("pilot requires confirm=PILOT")
    if mode == "full" and confirm != "FULL":
        raise ValueError("full requires confirm=FULL")
    adj_factor_backfill.require_mysql_production("jobs.tushare_adj_factor_backfill")

    requested_phase = str(params.get("phase") or "all").lower()
    phases = (
        adj_factor_backfill.PHASE_ORDER
        if requested_phase == "all"
        else (requested_phase,)
    )
    if any(phase not in adj_factor_backfill.PHASES for phase in phases):
        raise ValueError(f"unknown adjustment-factor phase: {requested_phase}")
    raw_markets = params.get("markets")
    if raw_markets is None:
        markets = tuple(
            market for phase in phases for market in adj_factor_backfill.PHASES[phase]
        )
    else:
        markets = _financial_codes(raw_markets) or ()
    start_date = str(
        params.get("start")
        or params.get("start_date")
        or adj_factor_backfill.DEFAULT_START
    )
    end_date = str(
        params.get("end") or params.get("end_date") or adj_factor_backfill.DEFAULT_END
    )
    micro_shard_size = int(
        params.get("micro_shard_size") or adj_factor_backfill.DEFAULT_MICRO_SHARD_SIZE
    )
    date_shard_size = int(
        params.get("date_shard_size") or adj_factor_backfill.DEFAULT_DATE_SHARD_SIZE
    )
    rate_per_min = float(
        params.get("rate_per_min") or adj_factor_backfill.DEFAULT_RATE_PER_MIN
    )
    codes_by_market = {
        market: _financial_codes(params.get(f"symbols_{market.lower()}"))
        for market in adj_factor_backfill.ALL_MARKETS
    }
    limits_by_market = {
        market: (
            int(params[f"{market.lower()}_limit"])
            if params.get(f"{market.lower()}_limit") is not None
            else None
        )
        for market in adj_factor_backfill.ALL_MARKETS
    }
    limiter = GlobalAdaptiveLimiter(
        rate_per_min=rate_per_min,
        sleep=lambda seconds: _adj_factor_cooperative_sleep(ctx, seconds),
    )
    try:
        prepared = adj_factor_backfill.prepare_run(
            mode=mode,
            phases=phases,
            markets=markets,
            start_date=start_date,
            end_date=end_date,
            micro_shard_size=micro_shard_size,
            date_shard_size=date_shard_size,
            codes_by_market=codes_by_market,
            limits_by_market=limits_by_market,
            limiter=limiter,
        )
    except adj_factor_backfill.BackfillControlYield as exc:
        return exc.status

    cursor_value = ctx.cursor()
    cursor = cursor_value if isinstance(cursor_value, dict) else {}
    if (
        cursor.get("universe_hash")
        and cursor["universe_hash"] != prepared.universe_hash
    ):
        raise RuntimeError("adj-factor universe changed; refusing unsafe cursor resume")
    phase_indexes = {phase: index for index, phase in enumerate(phases)}
    completed_phase = cursor.get("phase")
    completed_phase_index = phase_indexes.get(completed_phase, -1)
    completed_shard = int(cursor.get("shard_no", -1))
    succeeded = int(cursor.get("succeeded") or 0)
    run_id = str(params.get("run_id") or cursor.get("run_id") or f"job-{ctx.job_id}")
    ctx.step("adj_factor_backfill", status="running", progress=0)
    ctx.log(
        f"adj-factor backfill run={run_id} mode={mode} phases={list(phases)} "
        f"shards={len(prepared.shards)} micro={micro_shard_size} "
        f"date_shard={date_shard_size} rate={rate_per_min:.0f}/min "
        f"effective_end={dict(prepared.effective_end_by_market)} "
        f"universe_hash={prepared.universe_hash}"
    )
    for done_index, shard in enumerate(prepared.shards):
        phase_index = phase_indexes[shard.phase]
        if phase_index < completed_phase_index or (
            phase_index == completed_phase_index and shard.shard_no <= completed_shard
        ):
            continue
        status = ctx.should_yield()
        if status:
            return status
        report = adj_factor_backfill.run_prepared_shard(
            prepared,
            shard,
            mode=mode,
            start_date=start_date,
            limiter=limiter,
            replay=bool(params.get("idempotency_replay")),
            rate_limit_retries=int(
                params.get("rate_limit_retries")
                or adj_factor_backfill.DEFAULT_RATE_LIMIT_RETRIES
            ),
            should_yield=ctx.should_yield,
            heartbeat=ctx.heartbeat,
            log=lambda message: ctx.log(message),
        )
        if report.get("yielded"):
            return str(report["yielded"])
        if report["failure_count"]:
            ctx.log(
                f"shard={shard.shard_id} failed without cursor advance: "
                f"{json.dumps(report['failures'], ensure_ascii=False)}",
                level="ERROR",
            )
            _raise_retryable_report_failures(
                report, f"adj-factor shard {shard.shard_id}"
            )
            raise RuntimeError(
                f"adj-factor shard {shard.shard_id} has "
                f"{report['failure_count']} failure(s)"
            )
        succeeded += int(report["watermarks_advanced"])
        shard_cursor = {
            "run_id": run_id,
            "dataset": "adj_factor",
            "phase": shard.phase,
            "market": ",".join(shard.markets),
            "universe_hash": prepared.universe_hash,
            "shard_no": shard.shard_no,
            "succeeded": succeeded,
            "rate_limit_events": len(report["rate_limit_events"]),
        }
        ctx.progress(
            done=done_index + 1,
            total=len(prepared.shards),
            cursor=shard_cursor,
            processed_key=shard.shard_id,
        )
        ctx.log(
            f"shard={shard.shard_id} calls={report['api_calls']} "
            f"canonical={report['canonical_upserts']} "
            f"mirror={report['mirror_upserts']} "
            f"watermarks={report['watermarks_advanced']}"
        )
    ctx.step(
        "adj_factor_backfill",
        status="done",
        progress=100,
        details={"run_id": run_id, "succeeded": succeeded},
    )
    return "done"


def _daily_kline_cooperative_sleep(ctx: JobContext, seconds: float) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        chunk = min(5.0, remaining)
        time.sleep(chunk)
        remaining -= chunk
        ctx.heartbeat()
        status = ctx.should_yield()
        if status:
            raise daily_kline_backfill.BackfillControlYield(status)


def tushare_daily_kline_backfill(ctx: JobContext) -> str:
    """Resumable, Tushare-only HK/US canonical daily-kline backfill."""
    params = dict(ctx.params())
    mode = str(params.get("mode") or "full")
    if mode not in {"dry-run", "pilot", "full"}:
        raise ValueError("mode must be dry-run, pilot, or full")
    confirm = params.get("confirm") or params.get("confirm_production_write")
    if mode == "pilot" and confirm != "PILOT":
        raise ValueError("pilot requires confirm=PILOT")
    if mode == "full" and confirm != "FULL":
        raise ValueError("full requires confirm=FULL")
    daily_kline_backfill.require_mysql_production("jobs.tushare_daily_kline_backfill")

    requested_phase = str(params.get("phase") or "all").lower()
    phases = (
        daily_kline_backfill.PHASE_ORDER
        if requested_phase == "all"
        else (requested_phase,)
    )
    if any(phase not in daily_kline_backfill.PHASE_ORDER for phase in phases):
        raise ValueError(f"unknown daily-kline phase: {requested_phase}")
    start_date = str(
        params.get("start")
        or params.get("start_date")
        or daily_kline_backfill.DEFAULT_START
    )
    end_date = str(
        params.get("end") or params.get("end_date") or daily_kline_backfill.DEFAULT_END
    )
    micro_shard_size = int(
        params.get("micro_shard_size") or daily_kline_backfill.DEFAULT_MICRO_SHARD_SIZE
    )
    date_shard_size = int(
        params.get("date_shard_size") or daily_kline_backfill.DEFAULT_DATE_SHARD_SIZE
    )
    rate_per_min = float(
        params.get("rate_per_min") or daily_kline_backfill.DEFAULT_RATE_PER_MIN
    )
    us_limit = int(params["us_limit"]) if params.get("us_limit") is not None else None
    limiter = GlobalAdaptiveLimiter(
        rate_per_min=rate_per_min,
        sleep=lambda seconds: _daily_kline_cooperative_sleep(ctx, seconds),
    )
    try:
        prepared = daily_kline_backfill.prepare_run(
            mode=mode,
            phases=phases,
            start_date=start_date,
            end_date=end_date,
            micro_shard_size=micro_shard_size,
            date_shard_size=date_shard_size,
            us_codes=_financial_codes(params.get("symbols_us")),
            us_limit=us_limit,
            limiter=limiter,
        )
    except daily_kline_backfill.BackfillControlYield as exc:
        return exc.status

    cursor_value = ctx.cursor()
    cursor = cursor_value if isinstance(cursor_value, dict) else {}
    if (
        cursor.get("universe_hash")
        and cursor["universe_hash"] != prepared.universe_hash
    ):
        raise RuntimeError(
            "daily-kline universe changed; refusing unsafe cursor resume"
        )
    phase_indexes = {phase: index for index, phase in enumerate(phases)}
    completed_phase = cursor.get("phase")
    completed_phase_index = phase_indexes.get(completed_phase, -1)
    completed_shard = int(cursor.get("shard_no", -1))
    succeeded = int(cursor.get("succeeded") or 0)
    failed = int(cursor.get("failed") or 0)
    run_id = str(params.get("run_id") or cursor.get("run_id") or f"job-{ctx.job_id}")
    ctx.step("daily_kline_backfill", status="running", progress=0)
    ctx.log(
        f"daily-kline backfill run={run_id} mode={mode} phases={list(phases)} "
        f"source=tushare_only shards={len(prepared.shards)} micro={micro_shard_size} "
        f"date_shard={date_shard_size} rate={rate_per_min:.0f}/min "
        f"effective_end={dict(prepared.effective_end_by_market)} "
        f"universe_hash={prepared.universe_hash}"
    )
    for done_index, shard in enumerate(prepared.shards):
        phase_index = phase_indexes[shard.phase]
        if phase_index < completed_phase_index or (
            phase_index == completed_phase_index and shard.shard_no <= completed_shard
        ):
            continue
        status = ctx.should_yield()
        if status:
            return status
        report = daily_kline_backfill.run_prepared_shard(
            prepared,
            shard,
            mode=mode,
            start_date=start_date,
            limiter=limiter,
            replay=bool(params.get("idempotency_replay")),
            rate_limit_retries=int(
                params.get("rate_limit_retries")
                or daily_kline_backfill.DEFAULT_RATE_LIMIT_RETRIES
            ),
            should_yield=ctx.should_yield,
            heartbeat=ctx.heartbeat,
            log=lambda message: ctx.log(message),
        )
        if report.get("yielded"):
            return str(report["yielded"])
        if report["retryable_failure_count"]:
            ctx.log(
                f"shard={shard.shard_id} failed without cursor advance: "
                f"{json.dumps(report['failures'], ensure_ascii=False)}",
                level="ERROR",
            )
            raise RetryableJobError(
                f"daily-kline shard {shard.shard_id} has "
                f"{report['retryable_failure_count']} retryable failure(s)"
            )
        succeeded += int(report["watermarks_advanced"])
        failed += int(report["failure_count"])
        shard_cursor = {
            "run_id": run_id,
            "dataset": "daily_kline",
            "phase": shard.phase,
            "market": shard.market,
            "universe_hash": prepared.universe_hash,
            "shard_no": shard.shard_no,
            "succeeded": succeeded,
            "failed": failed,
            "rate_limit_events": len(report["rate_limit_events"]),
        }
        ctx.progress(
            done=done_index + 1,
            total=len(prepared.shards),
            cursor=shard_cursor,
            processed_key=shard.shard_id,
        )
        ctx.log(
            f"shard={shard.shard_id} calls={report['api_calls']} "
            f"canonical={report['canonical_upserts']} "
            f"mirror={report['mirror_upserts']} "
            f"watermarks={report['watermarks_advanced']} "
            f"permanent_unsupported={report['permanent_unsupported']}"
        )
    ctx.step(
        "daily_kline_backfill",
        status="done",
        progress=100,
        details={"run_id": run_id, "succeeded": succeeded, "failed": failed},
    )
    return "done"


def refresh_snapshot(ctx: JobContext) -> str:
    """刷新快照占位（quote_snapshot / onepage 下一轮）。"""
    ctx.step("placeholder", status="running")
    ctx.log("refresh_snapshot 占位：本轮不刷新缓存/快照")
    ctx.progress(done=1, total=1, cursor={"placeholder": True})
    ctx.step("placeholder", status="done", progress=100)
    return "done"


def quality_placeholder(ctx: JobContext) -> str:
    """每周质量巡检占位：不实现 coverage/freshness 逻辑。"""
    ctx.step("quality", status="running")
    ctx.log("quality 巡检占位：本轮不实现 quality 逻辑，仅登记任务骨架")
    ctx.progress(done=1, total=1, cursor={"placeholder": True, "kind": "quality"})
    ctx.step("quality", status="done", progress=100)
    return "done"
