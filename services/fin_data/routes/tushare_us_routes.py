# -*- coding: utf-8 -*-
"""
Tushare 美股 API 路由：/api/v1/tushare/us/...

9 个端点 / 2 个 skill 分组（B5）：

| 路由                              | tushare api          | 描述                              |
|-----------------------------------|----------------------|-----------------------------------|
| GET  /us/basic                    | us_basic             | 美股基础信息                      |
| GET  /us/trade-cal                | us_tradecal          | 美股交易日历                      |
| GET  /us/quote/daily              | us_daily             | 美股日线（不复权）                |
| GET  /us/quote/daily-adj          | us_daily_adj         | 美股复权日线（入参 exchange=NAS/NYS/OTC；输出列 exchange）|
| GET  /us/quote/adj-factor         | us_adjfactor         | 美股复权因子                      |
| GET  /us/fina/indicator           | us_fina_indicator    | 美股财务指标（ts_code 必填）     |
| GET  /us/fina/income              | us_income            | 美股利润表（ts_code 必填）        |
| GET  /us/fina/balancesheet        | us_balancesheet      | 美股资产负债表（ts_code 必填）    |
| GET  /us/fina/cashflow            | us_cashflow          | 美股现金流量表（ts_code 必填）    |

注：
* 美股代码无后缀，e.g. ``AAPL`` / ``MSFT`` / ``NVDA``（与 A 股 ``600519.SH`` 和港股
  ``00700.HK`` 完全不同）。
* 美股财报与港股一样是 **长表 + ``ind_name``** 格式（A 股是宽表）。
* ``report_type`` 取 Q1/Q2/Q3/Q4（与港股一致）。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from routes.param_desc import (
    DESC_END_DATE,
    DESC_IND_NAME,
    DESC_LIMIT,
    DESC_OFFSET,
    DESC_PERIOD,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from core.dossier_identity import enrich_items_response
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/us", tags=["tushare-us"])

def _need_one(*vals):
    return any(vals)


def _compact_ymd(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return digits[:8] if len(digits) >= 8 else str(value)


def _iso_ymd(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    raw = str(value).strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return raw[:10]


def _local_us_basic(ts_code: Optional[str], classify: Optional[str], offset: Optional[str], limit: int) -> Optional[dict]:
    if not ts_code and not classify:
        return None
    from core.db_connection import get_connection
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        off = int(offset) if offset and str(offset).isdigit() else 0
        # 1. Try us_basic table if present
        try:
            where, params = ["1=1"], []
            if ts_code:
                where.append("ts_code = %s")
                params.append(ts_code.strip().upper().removesuffix(".US"))
            if classify:
                where.append("classify = %s")
                params.append(classify)
            wsql = " AND ".join(where)
            cur.execute(f"SELECT COUNT(*) AS n FROM us_basic WHERE {wsql}", tuple(params))
            row0 = cur.fetchone()
            total = int((dict(row0) if row0 else {}).get("n") or 0)
            if total > 0:
                cur.execute(
                    f"SELECT ts_code, name, enname, classify, list_date, delist_date "
                    f"FROM us_basic WHERE {wsql} ORDER BY ts_code LIMIT %s OFFSET %s",
                    (*params, limit, off),
                )
                rows = [dict(r) for r in cur.fetchall()]
                return enrich_items_response({"count": total, "total": total, "items": rows, "source": "local"})
        except Exception:
            pass
        # 2. Fallback to core_instruments (market='US')
        where, params = ["market = 'US'", "is_index = 0", "governance_flag = 'active'"], []
        if ts_code:
            where.append("code = %s")
            params.append(ts_code.strip().upper().removesuffix(".US"))
        if classify:
            where.append("(exchange = %s OR list_board = %s)")
            params.extend([classify, classify])
        wsql = " AND ".join(where)
        cur.execute(f"SELECT COUNT(*) AS n FROM core_instruments WHERE {wsql}", tuple(params))
        row0 = cur.fetchone()
        total = int((dict(row0) if row0 else {}).get("n") or 0)
        if total > 0:
            cur.execute(
                f"SELECT code AS ts_code, name, name_en AS enname, COALESCE(exchange, list_board) AS classify, "
                f"REPLACE(list_date, '-', '') AS list_date, REPLACE(delist_date, '-', '') AS delist_date "
                f"FROM core_instruments WHERE {wsql} ORDER BY code LIMIT %s OFFSET %s",
                (*params, limit, off),
            )
            rows = [dict(r) for r in cur.fetchall()]
            return enrich_items_response({"count": total, "total": total, "items": rows, "source": "local"})
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()
    return None


def _local_us_tradecal(start_date: Optional[str], end_date: Optional[str], is_open: Optional[str], limit: int) -> Optional[dict]:
    from core.db_connection import get_connection
    conn = None
    try:
        conn = get_connection()
        cur = conn.cursor()
        where, params = ["market = 'US'"], []
        if start_date:
            where.append("trade_date >= %s")
            params.append(_iso_ymd(start_date))
        if end_date:
            where.append("trade_date <= %s")
            params.append(_iso_ymd(end_date))
        if is_open in {"0", "1"}:
            where.append("is_trade_day = %s")
            params.append(int(is_open))
        wsql = " AND ".join(where)
        cur.execute(f"SELECT COUNT(*) AS n FROM core_trade_calendar WHERE {wsql}", tuple(params))
        row0 = cur.fetchone()
        total = int((dict(row0) if row0 else {}).get("n") or 0)
        if total > 0:
            cur.execute(
                f"SELECT REPLACE(trade_date, '-', '') AS cal_date, is_trade_day AS is_open "
                f"FROM core_trade_calendar WHERE {wsql} ORDER BY trade_date ASC LIMIT %s",
                (*params, limit),
            )
            rows = [dict(r) for r in cur.fetchall()]
            return {"count": total, "total": total, "items": rows, "source": "local"}
    except Exception:
        return None
    finally:
        if conn is not None:
            conn.close()
    return None


def _local_us_daily(ts_code: Optional[str], trade_date: Optional[str], start_date: Optional[str], end_date: Optional[str], limit: int) -> Optional[dict]:
    from data_mirror._read_source import query_canonical_rows, query_mirror_rows
    code = ts_code.strip().upper().removesuffix(".US") if ts_code else None
    s_date = _iso_ymd(trade_date or start_date)
    e_date = _iso_ymd(trade_date or end_date)
    for fn in (query_canonical_rows, query_mirror_rows):
        try:
            rows = fn("us_daily", ts_code=code, start_date=s_date, end_date=e_date, limit=None, descending=False)
            if rows:
                return {"count": len(rows), "total": len(rows), "items": rows[:limit], "_mirror": "us_daily"}
        except Exception:
            continue
    return None


def _local_us_adj_factor(ts_code: Optional[str], trade_date: Optional[str], start_date: Optional[str], end_date: Optional[str], limit: int) -> Optional[dict]:
    from data_mirror._read_source import query_canonical_rows
    if not ts_code:
        return None
    code = ts_code.strip().upper().removesuffix(".US")
    s_date = _iso_ymd(trade_date or start_date)
    e_date = _iso_ymd(trade_date or end_date)
    try:
        rows = query_canonical_rows("adj_factor", ts_code=code, start_date=s_date, end_date=e_date, limit=None, descending=False)
        if rows:
            return {"count": len(rows), "total": len(rows), "items": rows[:limit], "source": "local"}
    except Exception:
        pass
    return None


def _local_us_daily_adj(ts_code: Optional[str], trade_date: Optional[str], start_date: Optional[str], end_date: Optional[str], limit: int) -> Optional[dict]:
    daily = _local_us_daily(ts_code, trade_date, start_date, end_date, limit=6000)
    if not daily or not daily.get("items"):
        return None
    factors = _local_us_adj_factor(ts_code, trade_date, start_date, end_date, limit=6000)
    f_map = {str(r["trade_date"]): float(r["adj_factor"]) for r in (factors or {}).get("items", []) if r.get("adj_factor") is not None}
    items = []
    if f_map:
        anchor = f_map.get(str(daily["items"][-1]["trade_date"]), 1.0) or 1.0
        for row in daily["items"]:
            d = str(row["trade_date"])
            ratio = (f_map.get(d, anchor) / anchor) if anchor else 1.0
            adj_row = dict(row)
            for k in ("open", "high", "low", "close", "pre_close"):
                if adj_row.get(k) is not None:
                    adj_row[k] = round(float(adj_row[k]) * ratio, 6)
            adj_row["adj_factor"] = f_map.get(d, anchor)
            items.append(adj_row)
    else:
        items = list(daily["items"])
    return {"count": len(items), "total": len(items), "items": items[:limit], "source": "local"}


def _local_us_fina_indicator(ts_code: str, period: Optional[str], report_type: Optional[str], start_date: Optional[str], end_date: Optional[str], limit: int) -> Optional[dict]:
    from data_mirror._read_source import query_canonical_rows, query_mirror_rows
    code = ts_code.strip().upper().removesuffix(".US")
    s_date = _iso_ymd(period or start_date)
    e_date = _iso_ymd(period or end_date)
    for fn in (query_canonical_rows, query_mirror_rows):
        try:
            rows = fn("us_fina_indicator", ts_code=code, start_date=s_date, end_date=e_date, limit=None, descending=True)
            if report_type and rows:
                rows = [r for r in rows if r.get("report_type") in (None, report_type) or r.get("ind_type") == report_type]
            if rows:
                return {"count": len(rows), "total": len(rows), "items": rows[:limit], "_mirror": "us_fina_indicator"}
        except Exception:
            continue
    return None

# ---------------------------------------------------------------------------
# us-quote skill: 基础 / 日历 / 日线 / 复权 / 因子
# ---------------------------------------------------------------------------

@router.get("/basic")
def us_basic(
    ts_code: Optional[str] = Query(None, description="股票代码 e.g. AAPL"),
    classify: Optional[str] = Query(None, description="股票分类"),
    offset: Optional[str] = Query(None, description=DESC_OFFSET),
    page_limit: Optional[str] = Query(
        None, alias="page_limit", description="Tushare 端分页 limit"
    ),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """美股基础信息（us_basic）。"""
    try:
        df = _wrap(
            "us_basic",
            ts_code=ts_code, classify=classify,
            offset=offset, limit=page_limit,
        )
    except _pool.TushareSkillUnavailable as e:
        local = _local_us_basic(ts_code, classify, offset, limit)
        if local is not None:
            return local
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    if not rows:
        local = _local_us_basic(ts_code, classify, offset, limit)
        if local is not None:
            return local
    return enrich_items_response({"count": len(rows), "items": rows})

@router.get("/trade-cal")
def us_tradecal(
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    is_open: Optional[str] = Query(None, description='"0" 休市 / "1" 交易'),
    limit: int = Query(2000, ge=1, le=20000, description=DESC_LIMIT),
):
    """美股交易日历（us_tradecal）。"""
    try:
        df = _wrap(
            "us_tradecal",
            start_date=start_date, end_date=end_date, is_open=is_open,
        )
    except _pool.TushareSkillUnavailable as e:
        local = _local_us_tradecal(start_date, end_date, is_open, limit)
        if local is not None:
            return local
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    if not rows:
        local = _local_us_tradecal(start_date, end_date, is_open, limit)
        if local is not None:
            return local
    return {"count": len(rows), "items": rows}

@router.get("/quote/daily")
def us_quote_daily(
    ts_code: Optional[str] = Query(None, description="美股代码 e.g. AAPL"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """美股日线（us_daily，不复权）。

    本端点接入 data_mirror 读穿透：单 ts_code + (start/end_date 或 limit) 模式
    优先查 mirror_us_daily，缺失部分自动补齐。
    """
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )

    local = _local_us_daily(ts_code, trade_date, start_date, end_date, limit)
    if local is not None:
        return local

    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and trade_date is None):
        try:
            rows = get_or_fetch("us_daily", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit,
                                path="routes.us.quote.daily")
            if rows:
                return {"count": len(rows), "items": rows, "_mirror": "us_daily"}
        except Exception:
            pass

    try:
        df = _wrap(
            "us_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/daily-adj")
def us_quote_daily_adj(
    ts_code: Optional[str] = Query(None, description="美股TS代码（如 AAPL）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date / exchange 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(
        None,
        description="NAS 纳斯达克 / NYS 纽交所 / OTC 场外",
    ),
    offset: Optional[int] = Query(None, ge=0, description=DESC_OFFSET),
    page_limit: Optional[int] = Query(
        None, ge=1, le=10000, alias="page_limit",
        description="Tushare 端分页 limit"
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """美股复权日线（us_daily_adj）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date, exchange):
        return _err(
            "ts_code / trade_date / start_date / end_date / exchange "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "us_daily_adj",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            exchange=exchange, offset=offset, limit=page_limit,
        )
    except _pool.TushareSkillUnavailable as e:
        local = _local_us_daily_adj(ts_code, trade_date, start_date, end_date, limit)
        if local is not None:
            return local
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    if not rows:
        local = _local_us_daily_adj(ts_code, trade_date, start_date, end_date, limit)
        if local is not None:
            return local
    return {"count": len(rows), "items": rows}

@router.get("/quote/adj-factor")
def us_quote_adj_factor(
    ts_code: Optional[str] = Query(None, description="美股TS代码（如 AAPL）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """美股复权因子（us_adjfactor）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "us_adjfactor",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        local = _local_us_adj_factor(ts_code, trade_date, start_date, end_date, limit)
        if local is not None:
            return local
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    if not rows:
        local = _local_us_adj_factor(ts_code, trade_date, start_date, end_date, limit)
        if local is not None:
            return local
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# us-fina skill: 财务指标 + 三表
# ---------------------------------------------------------------------------

def _us_fina_call(api_name: str, **kwargs):
    try:
        df = _wrap(api_name, **kwargs)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return df

@router.get("/fina/indicator")
def us_fina_indicator(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    report_type: Optional[str] = Query(
        None,
        description="Q1 一季报 / Q2 半年报 / Q3 三季报 / Q4 年报",
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美股财务指标（us_fina_indicator）。

    本端点接入 data_mirror 读穿透：单 ts_code + 无 period/report_type 时优先查
    mirror_us_fina_indicator（精简 18 字段，end_date 主键）。
    """
    from data_mirror import MIRROR_ENABLED, get_or_fetch
    rows = None
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and not period and not report_type):
        try:
            rows = get_or_fetch("us_fina_indicator", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit,
                                path="routes.us.fina.indicator")
        except Exception:
            rows = None
        if rows:
            return {"count": len(rows), "items": rows, "_mirror": "us_fina_indicator"}

    # An empty mirror is not a Tushare answer. BRK.B is a known empty upstream;
    # live empty success then falls through to yfinance / SEC companyfacts.
    df = _us_fina_call(
        "us_fina_indicator",
        ts_code=ts_code, period=period, report_type=report_type,
        start_date=start_date, end_date=end_date,
    )
    if hasattr(df, "status_code"):
        local = _local_us_fina_indicator(ts_code, period, report_type, start_date, end_date, limit)
        if local is not None:
            return local
        return df
    rows = _df_to_records(df)[:limit]
    if not rows:
        local = _local_us_fina_indicator(ts_code, period, report_type, start_date, end_date, limit)
        if local is not None:
            return local
    if not rows and not period and not report_type:
        fallback = _sparse_us_fallback(ts_code, "indicator", limit)
        if fallback is not None:
            return fallback
    return {"count": len(rows), "items": rows}

def _sparse_us_fallback(ts_code: str, table: str, limit: int):
    """yfinance, then SEC companyfacts, when Tushare US finance is an empty success."""
    try:
        from clients.us_sparse_fina import SecUserAgentError, rows_for

        rows = rows_for(ts_code, table, limit=limit)
    except SecUserAgentError as exc:
        return JSONResponse(status_code=503, content={"error": str(exc)})
    except Exception:
        return None
    if not rows:
        return None
    return {
        "count": len(rows),
        "items": rows,
        "_source": rows[0].get("_source") or "sec/companyfacts",
        "_fallback": "tushare_us_finance_empty",
    }


def _us_statement_route(api_name: str, *, ts_code, period, ind_name,
                        report_type, start_date, end_date, limit):
    df = _us_fina_call(
        api_name,
        ts_code=ts_code, period=period, ind_name=ind_name,
        report_type=report_type,
        start_date=start_date, end_date=end_date,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    table = {
        "us_income": "income",
        "us_balancesheet": "balancesheet",
        "us_cashflow": "cashflow",
    }.get(api_name)
    if table and not rows and not period and not report_type and not ind_name:
        fallback = _sparse_us_fallback(ts_code, table, limit)
        if fallback is not None:
            return fallback
    return {"count": len(rows), "items": rows}

@router.get("/fina/income")
def us_income(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    ind_name: Optional[str] = Query(
        None, description="指标名 e.g. 净销售额 / 营业收入"
    ),
    report_type: Optional[str] = Query(None, description="Q1/Q2/Q3/Q4"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美股利润表（us_income）。"""
    return _us_statement_route(
        "us_income",
        ts_code=ts_code, period=period, ind_name=ind_name,
        report_type=report_type,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/fina/balancesheet")
def us_balancesheet(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    ind_name: Optional[str] = Query(None, description=DESC_IND_NAME),
    report_type: Optional[str] = Query(None, description="Q1/Q2/Q3/Q4"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美股资产负债表（us_balancesheet）。"""
    return _us_statement_route(
        "us_balancesheet",
        ts_code=ts_code, period=period, ind_name=ind_name,
        report_type=report_type,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/fina/cashflow")
def us_cashflow(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    ind_name: Optional[str] = Query(None, description=DESC_IND_NAME),
    report_type: Optional[str] = Query(None, description="Q1/Q2/Q3/Q4"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """美股现金流量表（us_cashflow）。"""
    return _us_statement_route(
        "us_cashflow",
        ts_code=ts_code, period=period, ind_name=ind_name,
        report_type=report_type,
        start_date=start_date, end_date=end_date, limit=limit,
    )
