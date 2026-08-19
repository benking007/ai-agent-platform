#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内置任务执行体：daily_kline backfill/incremental + 可扩展占位。"""

from __future__ import annotations

import math
import os
import time
from datetime import date, datetime, timedelta
from typing import Any, Optional

from clients.tushare_client_pool import TushareSkillUnavailable, call as tushare_call
from core.db_connection import get_connection
from core.symbol_utils import SymbolError, parse_ts_code
from jobs.job_manager import JobContext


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

BASE_SLEEP = float(os.environ.get("FIN_DATA_JOB_BASE_SLEEP", "2"))


def _is_rate_limit(ex: Exception) -> bool:
    s = str(ex).lower()
    return ("频率超限" in str(ex)) or ("限频" in str(ex)) or ("rate limit" in s)


def _is_permanent(ex: Exception) -> bool:
    s = str(ex)
    markers = ("权限不足", "没有接口", "参数错误", "请指定正确", "非法", "not set")
    return any(m in s for m in markers) and not _is_rate_limit(ex)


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


def _tushare_with_retry(ctx: JobContext, api_name: str, **kwargs: Any) -> Any:
    max_retry = max(0, ctx.max_retry)
    attempt = 0
    while True:
        try:
            return tushare_call(api_name, ttl=0, **kwargs)
        except Exception as ex:  # noqa: BLE001
            if _is_permanent(ex):
                raise
            if _is_rate_limit(ex) or isinstance(ex, TushareSkillUnavailable):
                if attempt >= max_retry:
                    raise
                sleep_s = BASE_SLEEP * (2 ** attempt)
                ctx.log(
                    f"限频/瞬时错误 {api_name} retry={attempt + 1}/{max_retry} "
                    f"sleep={sleep_s:.1f}s err={ex}",
                    "WARN",
                )
                time.sleep(sleep_s)
                attempt += 1
                ctx.heartbeat()
                if ctx.should_yield():
                    raise
                continue
            raise


def _list_trade_dates(start: str, end: str, market: str = "SH") -> list[str]:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT trade_date FROM `core`.`trade_calendar` "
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


def _recent_trade_dates(n: int, market: str = "SH") -> list[str]:
    today = date.today().isoformat()
    start = (date.today() - timedelta(days=max(14, n * 3))).isoformat()
    dates = _list_trade_dates(start, today, market=market)
    return dates[-n:] if dates else []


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
            "SELECT id FROM `core`.`instruments` WHERE symbol = %s LIMIT 1",
            (symbol,),
        )
        row = cur.fetchone()
        return int(row["id"]) if row else None
    finally:
        conn.close()


def _load_instrument_cache() -> dict[str, int]:
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, symbol FROM `core`.`instruments`")
        return {r["symbol"]: int(r["id"]) for r in cur.fetchall()}
    finally:
        conn.close()


def _upsert_market_daily(rows: list[tuple]) -> int:
    """幂等写入 market.daily_kline。UNIQUE(instrument_id, trade_date)。"""
    if not rows:
        return 0
    sql = (
        "INSERT INTO `market`.`daily_kline` "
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


def _ts_code_of(raw: str) -> str:
    parsed = parse_ts_code(raw)
    return parsed["symbol"]


def backfill_daily_kline(ctx: JobContext) -> str:
    """指定区间日线回填。params: start_date, end_date, 可选 ts_code。"""
    params = ctx.params()
    if not params.get("start_date") or not params.get("end_date"):
        raise ValueError("backfill daily_kline 需要 params.start_date / end_date")
    start = _to_ymd(params["start_date"])
    end = _to_ymd(params["end_date"])
    if start > end:
        raise ValueError("start_date 必须 <= end_date")

    ts_code = params.get("ts_code") or params.get("symbol")
    step_id = ctx.step("fetch_upsert", status="running")
    ctx.heartbeat()

    cursor = ctx.cursor() or {}
    last_done = None
    if isinstance(cursor, dict):
        last_done = cursor.get("last_trade_date")

    if ts_code:
        symbol = _ts_code_of(str(ts_code))
        iid = _lookup_instrument_id(symbol)
        if iid is None:
            raise ValueError(f"instruments 中找不到 {symbol}")
        ctx.log(f"backfill {symbol} iid={iid} {start}~{end}")
        df = _tushare_with_retry(
            ctx, "daily",
            ts_code=symbol,
            start_date=_to_yyyymmdd(start),
            end_date=_to_yyyymmdd(end),
        )
        recs = df_to_records(df)
        if last_done:
            recs = [r for r in recs if _to_ymd(r.get("trade_date")) > last_done]
        recs.sort(key=lambda r: _to_ymd(r.get("trade_date")))
        total = len(recs)
        ctx.progress(done=0, total=max(total, 1), cursor={"mode": "symbol", "ts_code": symbol})
        if ctx.should_yield():
            return ctx.job["status"]
        payload = [_row_from_tushare(r, iid) for r in recs]
        wrote = _upsert_market_daily(payload)
        last_date = _to_ymd(recs[-1]["trade_date"]) if recs else end
        ctx.progress(
            done=total,
            total=max(total, 1),
            cursor={"last_trade_date": last_date, "ts_code": symbol, "upserted": wrote},
            processed_key=f"{symbol}:{start}:{end}",
        )
        ctx.log(f"upsert {symbol} recs={total} wrote={wrote}")
        ctx.step("fetch_upsert", status="done", progress=100, details={"wrote": wrote, "recs": total})
        return "done"

    # 无 ts_code：按交易日拉全市场
    dates = _list_trade_dates(start, end)
    if last_done:
        dates = [d for d in dates if d > last_done]
    if not dates:
        ctx.log("无交易日可回填")
        ctx.progress(done=1, total=1)
        ctx.step("fetch_upsert", status="done", progress=100, details={"dates": 0})
        return "done"

    cache = _load_instrument_cache()
    ctx.log(f"backfill 全市场 {dates[0]}~{dates[-1]} days={len(dates)} inst={len(cache)}")
    ctx.progress(done=0, total=len(dates))
    skipped = 0
    wrote_sum = 0
    for i, d in enumerate(dates):
        reason = ctx.should_yield()
        if reason:
            ctx.save_cursor({"last_trade_date": dates[i - 1] if i else last_done})
            return reason
        df = _tushare_with_retry(ctx, "daily", trade_date=_to_yyyymmdd(d))
        recs = df_to_records(df)
        payload = []
        for r in recs:
            raw_code = r.get("ts_code") or ""
            try:
                sym = _ts_code_of(str(raw_code))
            except SymbolError:
                skipped += 1
                continue
            iid = cache.get(sym)
            if iid is None:
                skipped += 1
                continue
            payload.append(_row_from_tushare(r, iid))
        wrote = _upsert_market_daily(payload)
        wrote_sum += wrote
        ctx.progress(
            done=i + 1,
            total=len(dates),
            cursor={"last_trade_date": d, "upserted": wrote},
            processed_key=f"market:{d}",
        )
        ctx.log(f"day {d} recs={len(recs)} wrote={wrote} skipped={skipped}")
        ctx.heartbeat()
    ctx.step(
        "fetch_upsert",
        status="done",
        progress=100,
        details={"wrote": wrote_sum, "days": len(dates), "skipped": skipped},
    )
    return "done"


def incremental_daily(ctx: JobContext) -> str:
    """拉最近交易日日线。params: lookback_days(默认 2)、可选 ts_code。"""
    params = dict(ctx.params())
    lookback = int(params.get("lookback_days") or params.get("days") or 2)
    lookback = max(1, min(lookback, 15))
    dates = _recent_trade_dates(lookback)
    if not dates:
        raise ValueError("找不到最近交易日")
    params["start_date"] = dates[0]
    params["end_date"] = dates[-1]
    ctx.job["params"] = params
    ctx.log(f"incremental window {params['start_date']}~{params['end_date']}")
    return backfill_daily_kline(ctx)


def full_build_daily_kline(ctx: JobContext) -> str:
    """全量构建骨架：有区间则回填；仅单标的时默认近 365 天。"""
    params = dict(ctx.params())
    if not params.get("start_date"):
        if not (params.get("ts_code") or params.get("symbol")):
            raise ValueError("full_build daily_kline 无 ts_code 时必须指定 start_date")
        params["start_date"] = (date.today() - timedelta(days=365)).isoformat()
    if not params.get("end_date"):
        params["end_date"] = date.today().isoformat()
    ctx.job["params"] = params
    ctx.log(f"full_build 转 backfill {params['start_date']}~{params['end_date']}")
    return backfill_daily_kline(ctx)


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
