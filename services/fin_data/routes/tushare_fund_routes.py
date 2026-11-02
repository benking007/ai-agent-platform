# -*- coding: utf-8 -*-
"""
Tushare 公募基金 API 路由：/api/v1/tushare/fund/...

10 个端点（Tushare 文档共列 11 项，``基金销售行业数据`` doc 264 是占位
"陆续上线中"，未对外开放，故剔除）：

| 路由                      | tushare api        | 描述                              |
|---------------------------|--------------------|-----------------------------------|
| GET  /fund/basic          | fund_basic         | 公募基金列表（场内 E / 场外 O）   |
| GET  /fund/company        | fund_company       | 公募基金公司                       |
| GET  /fund/manager        | fund_manager       | 基金经理简历                       |
| GET  /fund/share          | fund_share         | 基金份额变化                       |
| GET  /fund/nav            | fund_nav           | 基金净值                           |
| GET  /fund/div            | fund_div           | 基金分红                           |
| GET  /fund/portfolio      | fund_portfolio     | 基金持仓（季报）                   |
| GET  /fund/factor         | fund_factor_pro    | 基金技术面因子（专业版，场内）     |
| GET  /fund/sales-ratio    | fund_sales_ratio   | 渠道销售保有规模占比（年度）       |
| GET  /fund/sales-vol      | fund_sales_vol     | 销售机构保有规模（季度）           |

设计同 ETF 路由：实时透传 + TTL 缓存 + 错误归一为 503。
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
from typing import Optional

import httpx
from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_ANN_DATE,
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_LIMIT,
    DESC_OFFSET,
    DESC_START_DATE,
    DESC_TRADE_DATE,
    DESC_YEAR,
)
import clients.tushare_client_pool as _pool
from clients.ifund_client import IfundClient, IfundError
from core.dossier_identity import enrich_items_response
from routes.tushare.routes_util import call as _wrap
from routes.tushare.routes_util import df_to_records as _df_to_records
from routes.tushare.routes_util import err as _err

router = APIRouter(prefix="/api/v1/tushare/fund", tags=["tushare-fund"])
_log = logging.getLogger("fin-data.tushare-fund")
_ifund_client = IfundClient()

_DATE_RE = re.compile(r"^(\d{4})[-/]?(\d{2})[-/]?(\d{2})$")
_QUARTER_RE = re.compile(r"^(\d{4})\s*Q([1-4])$", re.IGNORECASE)

async def _maybe_await(value):
    """Allow simple synchronous fakes in route tests as well as async clients."""
    return await value if inspect.isawaitable(value) else value

def _first(row: dict, *keys: str):
    for key in keys:
        if key not in row or row[key] is None:
            continue
        if isinstance(row[key], str) and not row[key].strip():
            continue
        return row[key]
    return None

def _payload_rows(payload, *keys: str) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
        if isinstance(value, dict):
            nested = _payload_rows(value, *keys)
            if nested:
                return nested
    return []

def _tushare_date(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = _DATE_RE.fullmatch(text)
    return "".join(match.groups()) if match else text

def _bare_code(value) -> str:
    text = str(value or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    for prefix in ("SH", "SZ", "BJ", "OF"):
        if text.startswith(prefix) and len(text) > len(prefix):
            text = text[len(prefix):]
            break
    return text

def _as_ts_code(row: dict, fallback=None):
    value = _first(row, "ts_code", "code", "fund_code") or fallback
    if value is None:
        return None
    text = str(value).strip().upper()
    if "." in text:
        return text
    bare = _bare_code(text)
    if not bare:
        return text or None
    market = str(_first(row, "market", "exchange") or "").strip().upper()
    if market in {"SH", "SSE", "XSHG"}:
        suffix = "SH"
    elif market in {"SZ", "SZSE", "XSHE"}:
        suffix = "SZ"
    elif bare.startswith(("5", "6")):
        suffix = "SH"
    elif bare.startswith(("15", "16")):
        suffix = "SZ"
    else:
        suffix = "OF"
    return f"{bare}.{suffix}"

def _fund_code_matches(value, wanted: str) -> bool:
    return _bare_code(value) == _bare_code(wanted)

def _map_ifund_basic(row: dict) -> dict:
    fund_type = _first(row, "fund_type")
    # iFund's list table uses fund_type=stock/non_stock as a broad bucket and
    # type as the human-readable Tushare-style classification.
    if fund_type in {None, "", "stock", "non_stock"}:
        fund_type = _first(row, "type", "fund_type")
    return {
        "ts_code": _as_ts_code(row),
        "name": _first(row, "name", "fund_name", "fund_full_name"),
        "management": _first(row, "management", "fund_company", "company"),
        "custodian": _first(row, "custodian", "custodian_bank"),
        "fund_type": fund_type,
        "found_date": _tushare_date(_first(row, "found_date", "establish_date")),
        "issue_date": _tushare_date(_first(row, "issue_date", "issue_start_date")),
        "expire_date": _tushare_date(_first(row, "expire_date", "due_date")),
        "due_date": _tushare_date(_first(row, "due_date", "expire_date")),
        "list_date": _tushare_date(_first(row, "list_date")),
        "delist_date": _tushare_date(_first(row, "delist_date")),
        "issue_amount": _first(row, "issue_amount"),
        "market": _first(row, "market", "exchange"),
        "status": _first(row, "status", "list_status"),
        "invest_type": _first(row, "invest_type"),
        "type": _first(row, "type"),
        "benchmark": _first(row, "benchmark"),
        "purc_startdate": _tushare_date(_first(row, "purc_startdate")),
        "redm_startdate": _tushare_date(_first(row, "redm_startdate")),
    }

def _period_keys(value) -> set[str]:
    text = str(value or "").strip().upper()
    if not text:
        return set()
    out = {text}
    quarter = _QUARTER_RE.fullmatch(text)
    if quarter:
        year, q = quarter.groups()
        out.add(f"{year}Q{q}")
        month = int(q) * 3
        day = 31 if month in {3, 12} else 30
        out.add(f"{year}{month:02d}{day:02d}")
        return out
    date_match = _DATE_RE.fullmatch(text)
    if date_match:
        year, month, day = date_match.groups()
        out.add(f"{year}{month}{day}")
        out.add(f"{year}Q{(int(month) - 1) // 3 + 1}")
    return out

def _filter_ifund_holdings(
    rows: list[dict],
    *,
    symbol: str | None,
    period: str | None,
    ann_date: str | None,
    start_date: str | None,
    end_date: str | None,
) -> list[dict]:
    if symbol:
        wanted_symbol = _bare_code(symbol)
        rows = [
            row for row in rows
            if _bare_code(_first(row, "symbol", "asset_code", "stock_code")) == wanted_symbol
        ]
    if period:
        wanted = _period_keys(period)
        filtered = []
        for row in rows:
            candidate = _first(row, "period", "quarter", "end_date", "report_period")
            candidate_keys = _period_keys(candidate)
            if not candidate_keys or wanted.intersection(candidate_keys):
                filtered.append(row)
        rows = filtered
    if ann_date:
        wanted_ann = _period_keys(ann_date)
        rows = [
            row for row in rows
            if not _first(row, "ann_date", "public_date", "disclosure_date")
            or wanted_ann.intersection(_period_keys(_first(row, "ann_date", "public_date", "disclosure_date")))
        ]
    # iFund is quarter-granular. Apply date bounds only when the response has
    # a comparable period field; otherwise retain the row rather than invent
    # an ann_date/end_date that iFund did not disclose.
    for bound, is_start in ((start_date, True), (end_date, False)):
        if not bound:
            continue
        bound_keys = _period_keys(bound)
        comparable = []
        for row in rows:
            candidate = _first(row, "period", "quarter", "end_date", "report_period")
            if not candidate:
                comparable.append(row)
                continue
            candidate_keys = _period_keys(candidate)
            if not candidate_keys:
                comparable.append(row)
                continue
            # A range bound is most useful for YYYYMMDD values; use lexical
            # comparison on their normalized date representation.
            candidate_date = next((x for x in candidate_keys if re.fullmatch(r"\d{8}", x)), None)
            bound_date = next((x for x in bound_keys if re.fullmatch(r"\d{8}", x)), None)
            if not candidate_date or not bound_date or (candidate_date >= bound_date if is_start else candidate_date <= bound_date):
                comparable.append(row)
        rows = comparable
    return rows

def _map_ifund_holding(row: dict, fund_code: str, requested_period: str | None) -> dict:
    source_period = _first(row, "period", "quarter", "report_period")
    period = source_period if source_period is not None else requested_period
    end_date = _first(row, "end_date")
    if end_date is None and isinstance(period, str):
        quarter = _QUARTER_RE.fullmatch(period.strip().upper())
        if quarter:
            year, q = quarter.groups()
            month = int(q) * 3
            day = 31 if month in {3, 12} else 30
            end_date = f"{year}{month:02d}{day:02d}"
        else:
            end_date = _tushare_date(period)
    ratio = _first(row, "ratio", "hold_ratio", "stk_mkv_ratio")
    return {
        "ts_code": _as_ts_code(row, fallback=fund_code),
        "ann_date": _tushare_date(_first(row, "ann_date", "public_date", "disclosure_date")),
        "end_date": _tushare_date(end_date),
        "period": period,
        "symbol": _first(row, "symbol", "asset_code", "stock_code"),
        "name": _first(row, "name", "asset_name", "stock_name"),
        "mkv": _first(row, "mkv", "hold_market_value"),
        "amount": _first(row, "amount", "hold_amount"),
        "ratio": ratio,
        "stk_mkv_ratio": ratio,
        "stk_float_ratio": _first(row, "stk_float_ratio", "float_ratio"),
    }

def _source_response(rows: list[dict], source: str, *, cached: str | None = None) -> dict:
    result = {"count": len(rows), "items": rows, "meta": {"source": source}}
    if cached:
        result["_cached"] = cached
    return result

def _fund_basic_tushare(ts_code, market, status, fields, limit, offset=None):
    try:
        pagination = {} if offset is None else {"offset": offset, "limit": limit}
        df = _wrap(
            "fund_basic", ts_code=ts_code, market=market, status=status, fields=fields,
            **pagination,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return _source_response(_df_to_records(df)[:limit], "tushare")

def _feeder_holdings(
    ts_code,
    *,
    symbol,
    period,
    ann_date,
    start_date,
    end_date,
    limit,
):
    """ETF feeder / FOF rows when iFund stock holdings are an empty success.

    iFund sync stores stock/bond look-through. 000216's stock table is empty;
    Eastmoney still discloses the target ETF. Failures fall through to Tushare.
    """
    try:
        from clients.eastmoney_feeder_holdings import load_feeder_holdings

        rows = load_feeder_holdings(ts_code)
    except Exception as exc:  # noqa: BLE001 - optional disclosure source
        _log.warning("feeder holdings unavailable ts_code=%s error=%s", ts_code, exc)
        return []
    rows = _filter_ifund_holdings(
        rows,
        symbol=symbol,
        period=period,
        ann_date=ann_date,
        start_date=start_date,
        end_date=end_date,
    )
    return rows[:limit]


def _fund_portfolio_tushare(
    ts_code,
    symbol,
    ann_date,
    period,
    start_date,
    end_date,
    limit,
):
    try:
        rows = list(_fund_portfolio_cached(
            ts_code, symbol, ann_date, period, start_date, end_date
        ))[:limit]
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return _source_response(rows, "tushare", cached="fund_portfolio_lru1h")

async def _fund_basic_ifund(ts_code: str | None, limit: int) -> list[dict]:
    payload = await _maybe_await(
        _ifund_client.get_fund_list(ts_code=ts_code, limit=limit, page=1)
    )
    rows = _payload_rows(payload, "items", "records", "data", "results")
    if ts_code:
        wanted = [value.strip() for value in ts_code.split(",") if value.strip()]
        rows = [
            row for row in rows
            if any(_fund_code_matches(_first(row, "ts_code", "code", "fund_code"), value) for value in wanted)
        ]
    return [_map_ifund_basic(row) for row in rows[:limit]]

# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

@router.get("/basic")
async def fund_basic(
    ts_code: Optional[str] = Query(None, description="基金代码"),
    market: Optional[str] = Query("E", description="E 场内 / O 场外（默认 E）"),
    status: Optional[str] = Query(None, description="存续状态：D 摘牌 / I 发行 / L 上市中"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
    source: str = Query("auto", description="auto|tushare"),
    offset: int | None = Query(None, ge=0, description="仅 source=tushare 时的分页偏移"),
):
    """公募基金列表（fund_basic）。需 2000 积分。"""
    if source == "tushare":
        if offset is not None:
            body = _fund_basic_tushare(ts_code, market, status, fields, limit, offset)
        else:
            body = _fund_basic_tushare(ts_code, market, status, fields, limit)
        return enrich_items_response(body)
    try:
        rows = await _fund_basic_ifund(ts_code, limit)
        if not rows:
            # 混合模式约定：iFund 未命中（含 ts_code 精确匹配不到）回退 Tushare
            _log.info("iFund fund_basic 未命中 ts_code=%s，回退 Tushare", ts_code)
            return enrich_items_response(
                _fund_basic_tushare(ts_code, market, status, fields, limit)
            )
        return enrich_items_response(_source_response(rows, "ifund"))
    except (IfundError, httpx.TimeoutException, asyncio.TimeoutError, TimeoutError) as exc:
        _log.warning("iFund fund_basic unavailable; falling back to Tushare: %s", exc)
        return enrich_items_response(
            _fund_basic_tushare(ts_code, market, status, fields, limit)
        )
    except Exception as exc:  # noqa: BLE001 - isolate optional upstream
        _log.warning("iFund fund_basic adapter failed; falling back to Tushare: %s", exc)
        return enrich_items_response(
            _fund_basic_tushare(ts_code, market, status, fields, limit)
        )

@router.get("/company")
def fund_company(
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=20000, description=DESC_LIMIT),
):
    """公募基金管理人列表（fund_company）。需 1500 积分。"""
    try:
        df = _wrap("fund_company", fields=fields)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

from core.ttl_lru import ttl_lru_cache as _ttl_lru

@_ttl_lru(ttl_seconds=3600, maxsize=2000)
def _fund_manager_cached(ts_code, ann_date, name, offset, page_limit):
    df = _wrap("fund_manager",
               ts_code=ts_code, ann_date=ann_date, name=name,
               offset=offset, limit=page_limit)
    return tuple(_df_to_records(df))

@router.get("/manager")
def fund_manager(
    ts_code: Optional[str] = Query(None, description="基金代码（多只用逗号）"),
    ann_date: Optional[str] = Query(None, description="公告日 YYYYMMDD"),
    name: Optional[str] = Query(None, description="基金经理姓名"),
    offset: Optional[int] = Query(None, ge=0, description=DESC_OFFSET),
    page_limit: Optional[int] = Query(None, ge=1, le=5000,
                                      alias="page_limit",
                                      description="Tushare 分页 limit"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """基金经理（fund_manager）。需 500 积分。内置 1 小时 TTL LRU cache。"""
    try:
        rows = list(_fund_manager_cached(ts_code, ann_date, name, offset, page_limit))[:limit]
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return {"count": len(rows), "items": rows, "_cached": "fund_manager_lru1h"}

@router.get("/share")
def fund_share(
    ts_code: Optional[str] = Query(None, description="基金代码（多只用逗号）"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    market: Optional[str] = Query(None, description="SH / SZ"),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """基金份额（fund_share）。需 2000 积分。"""
    try:
        df = _wrap(
            "fund_share",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, market=market,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# NAV & 分红
# ---------------------------------------------------------------------------

@router.get("/nav")
def fund_nav(
    ts_code: Optional[str] = Query(None, description="TS基金代码（与 nav_date 二选一）"),
    nav_date: Optional[str] = Query(None, description="净值日期（与 ts_code 二选一）"),
    market: Optional[str] = Query(None, description="E 场内 / O 场外"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=10000, description=DESC_LIMIT),
):
    """基金净值（fund_nav）。需 2000 积分。

    本端点接入 data_mirror 读穿透：单 ts_code + 无 nav_date/market 过滤 时
    优先查 mirror_fund_nav，缺失部分按 nav_date 范围补齐。
    """
    if not ts_code and not nav_date:
        return _err("ts_code 与 nav_date 至少提供一个", status=400)

    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and nav_date is None and market is None):
        try:
            rows = get_or_fetch("fund_nav", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit,
                                path="routes.fund.nav")
            return {"count": len(rows), "items": rows, "_mirror": "fund_nav"}
        except Exception:
            pass

    try:
        df = _wrap(
            "fund_nav",
            ts_code=ts_code, nav_date=nav_date, market=market,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/div")
def fund_div(
    ts_code: Optional[str] = Query(None, description="基金TS代码（如 510300.SH）；注意参数名是 ts_code；ts_code / ann_date / ex_date / pay_date 至少提供一个"),
    ann_date: Optional[str] = Query(None, description="公告日"),
    ex_date: Optional[str] = Query(None, description="除息日"),
    pay_date: Optional[str] = Query(None, description="派息日"),
    limit: int = Query(500, ge=1, le=10000, description=DESC_LIMIT),
):
    """基金分红（fund_div）。需 400 积分。四个参数四选一。"""
    if not any([ts_code, ann_date, ex_date, pay_date]):
        return _err("ts_code / ann_date / ex_date / pay_date 至少提供一个", status=400)
    try:
        df = _wrap(
            "fund_div",
            ts_code=ts_code, ann_date=ann_date,
            ex_date=ex_date, pay_date=pay_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# 持仓 & 因子
# ---------------------------------------------------------------------------

@router.get("/portfolio")
async def fund_portfolio(
    ts_code: Optional[str] = Query(None, description="基金代码"),
    symbol: Optional[str] = Query(None, description="股票代码"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    period: Optional[str] = Query(None, description="季度末日 e.g. 20251231"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=10000, description=DESC_LIMIT),
):
    """基金持仓（fund_portfolio，季度更新）。需 5000 积分。
    `ts_code`、`ann_date`、`period` 至少输入一个。内置 1 小时 TTL LRU cache。"""
    if not any([ts_code, ann_date, period]):
        return _err("ts_code / ann_date / period 至少提供一个", status=400)

    # iFund's holdings endpoint is keyed by one fund code.  The existing
    # Tushare path remains authoritative for reverse lookup (symbol only),
    # multiple codes, and filters iFund cannot represent.
    if ts_code and "," not in ts_code:
        try:
            payload = await _maybe_await(
                _ifund_client.get_fund_holdings(ts_code, period=period)
            )
            rows = _payload_rows(payload, "holdings", "items", "records", "data")
            if rows:
                rows = _filter_ifund_holdings(
                    rows,
                    symbol=symbol,
                    period=period,
                    ann_date=ann_date,
                    start_date=start_date,
                    end_date=end_date,
                )
                mapped = [
                    _map_ifund_holding(row, ts_code, period)
                    for row in rows
                ][:limit]
                return _source_response(mapped, "ifund")
            feeder = _feeder_holdings(
                ts_code,
                symbol=symbol,
                period=period,
                ann_date=ann_date,
                start_date=start_date,
                end_date=end_date,
                limit=limit,
            )
            if feeder:
                return _source_response(feeder, "eastmoney")
        except (IfundError, httpx.TimeoutException, asyncio.TimeoutError, TimeoutError) as exc:
            _log.warning("iFund fund_portfolio unavailable; falling back to Tushare: %s", exc)
        except Exception as exc:  # noqa: BLE001 - isolate optional upstream
            _log.warning("iFund fund_portfolio adapter failed; falling back to Tushare: %s", exc)

    return _fund_portfolio_tushare(
        ts_code, symbol, ann_date, period, start_date, end_date, limit
    )

@_ttl_lru(ttl_seconds=3600, maxsize=2000)
def _fund_portfolio_cached(ts_code, symbol, ann_date, period, start_date, end_date):
    df = _wrap("fund_portfolio",
               ts_code=ts_code, symbol=symbol, ann_date=ann_date,
               period=period, start_date=start_date, end_date=end_date)
    return tuple(_df_to_records(df))

@router.get("/factor")
def fund_factor(
    ts_code: Optional[str] = Query(None, description="场内基金代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=8000, description=DESC_LIMIT),
):
    """场内基金技术面因子（fund_factor_pro，专业版）。需 5000 积分。"""
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err("ts_code / trade_date / start_date / end_date 至少提供一个", status=422)
    try:
        df = _wrap(
            "fund_factor_pro",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# 销售保有规模
# ---------------------------------------------------------------------------

@router.get("/sales-ratio")
def fund_sales_ratio(
    year: Optional[str] = Query(None, description="年份 YYYY"),
    limit: int = Query(50, ge=1, le=100, description=DESC_LIMIT),
):
    """各渠道公募基金销售保有规模占比（fund_sales_ratio，年度）。"""
    try:
        df = _wrap("fund_sales_ratio", year=year)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/sales-vol")
def fund_sales_vol(
    year: Optional[str] = Query(None, description=DESC_YEAR),
    quarter: Optional[str] = Query(None, description="季度 1/2/3/4"),
    name: Optional[str] = Query(None, description="销售机构名"),
    limit: int = Query(200, ge=1, le=500, description=DESC_LIMIT),
):
    """销售机构公募基金保有规模（fund_sales_vol，季度，2021 Q1 起）。"""
    try:
        df = _wrap("fund_sales_vol", year=year, quarter=quarter, name=name)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
