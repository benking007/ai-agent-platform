"""tasksdk 稳定字段映射层。每个公开方法的 docstring 写明所用端点。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

_CN_TZ = timezone(timedelta(hours=8))

try:
    from ..market_time import (
        BEIJING_TZ,
        market_today,
        normalize_quote_as_of,
        session_day,
    )
except ImportError:
    try:
        from market_time import (  # type: ignore[import-not-found]
            BEIJING_TZ,
            market_today,
            normalize_quote_as_of,
            session_day,
        )
    except ImportError:
        from app.market_time import (  # type: ignore[import-not-found]
            BEIJING_TZ,
            market_today,
            normalize_quote_as_of,
            session_day,
        )
from .errors import DataError
from .fin_data_client import FinDataClient
from .ifund_client import IfundClient
from .symbols import a_share_digits, bare_code, tencent_symbol, ts_code, web_symbol

_QUOTE_KEYS = (
    "symbol",
    "name",
    "last",
    "prev_close",
    "change",
    "change_percent",
    "time",
    "source",
)


def _client(client: FinDataClient | None) -> FinDataClient:
    return client or FinDataClient()


def _ifund(client: IfundClient | None) -> IfundClient:
    return client or IfundClient()


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _norm_date(value: Any, *, market: str = "CN") -> str | None:
    text = _as_str(value)
    if not text:
        return None
    day = session_day(text, market, naive_tz=BEIJING_TZ)
    if day:
        return day
    compact = text.replace("-", "")[:8]
    if len(compact) == 8 and compact.isdigit():
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return text[:10]


def _first_item(payload: Any, *keys: str) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        for key in ("rows",) + (keys or ("items", "records", "data")):
            rows = payload.get(key)
            if isinstance(rows, list) and rows and isinstance(rows[0], dict):
                return rows[0]
            if isinstance(rows, dict) and rows:
                first = next(iter(rows.values()), None)
                if isinstance(first, dict):
                    return first
        if any(k in payload for k in ("last", "price", "current_price", "symbol")):
            return payload
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        return payload[0]
    return None


def _rows(payload: Any, *keys: str) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    seen: set[str] = set()
    order = ("rows",) + (keys or ("items", "records", "data"))
    for key in order:
        if key in seen:
            continue
        seen.add(key)
        rows = payload.get(key)
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
    return []


def _date_window(days: int, *, market: str = "CN") -> tuple[str, str]:
    end = market_today(market)
    start = end - timedelta(days=max(int(days * 1.8) + 14, days))
    return start.strftime("%Y%m%d"), end.strftime("%Y%m%d")


def quote(
    symbol: str,
    market: str = "A",
    *,
    client: FinDataClient | None = None,
    open_client: Any = None,
) -> dict[str, Any]:
    """最新报价。

    A 股、港股、指数和 ETF 走开放库实时表，价格保持上游原类型。
    美股实时公开库还没有，临时仍读 fin-data（待金融库纳入）。
    """
    http = _client(client)
    mkt = (market or "A").upper()
    if mkt != "US":
        from ..a_share_open import a_share_equity_open_code
        from ..open_cutover import _realtime_target, read_legacy

        # A 股个股仍走下面已经核对过的 rt_k 映射。这里补港股、指数、ETF、可转债。
        if mkt in {"A", "CN"} and a_share_equity_open_code(symbol):
            target = None
        else:
            target = _realtime_target(tencent_symbol(symbol, "HK" if mkt == "HK" else "A"))
        if target:
            dataset_id, code = target
            payload = read_legacy(
                f"/v1/realtime/{dataset_id}",
                {"symbols": code},
                client=open_client,
            )
            rows = payload.get("rows") or []
            if rows:
                row = rows[0]
                return {
                    "symbol": row.get("ts_code") or code,
                    "ts_code": row.get("ts_code"),
                    "name": row.get("name"),
                    "close": row.get("close"),
                    "last": row.get("close"),
                    "pre_close": row.get("pre_close"),
                    "open": row.get("open"),
                    "high": row.get("high"),
                    "low": row.get("low"),
                    "vol": row.get("vol"),
                    "amount": row.get("amount"),
                    "source_time": normalize_quote_as_of(
                        row.get("source_time") or row.get("collected_at"),
                        naive_tz=BEIJING_TZ,
                    ),
                    "source": payload.get("source") or f"open:{dataset_id}",
                }
    if mkt in {"A", "CN"}:
        from ..a_share_open import a_share_equity_open_code, fetch_realtime_quotes

        if a_share_equity_open_code(symbol):
            result = fetch_realtime_quotes([symbol], client=open_client)
            item = (result.get("items") or [None])[0]
            if result.get("partial") or not isinstance(item, dict):
                raise DataError(
                    "open realtime incomplete",
                    source="open_financedb:rt_k",
                )
            return {
                "symbol": item.get("symbol") or tencent_symbol(symbol, "A"),
                "name": item.get("name"),
                "last": item.get("close"),
                "prev_close": item.get("pre_close"),
                "change": None,
                "change_percent": None,
                "time": item.get("time"),
                "source": "open_financedb:rt_k",
                "close": item.get("close"),
                "last_from": "close",
                "stale": item.get("stale"),
                "unavailable_fields": item.get("unavailable_fields"),
            }
    if mkt in {"A", "CN", "INDEX"}:
        tencent = tencent_symbol(symbol, "A")
        payload = http.get(
            "/api/v1/realtime/quotes",
            {"symbols": tencent},
            source="/api/v1/realtime/quotes",
        )
        item = _first_item(payload, "items")
        if not item:
            raise DataError("empty quote items", source="/api/v1/realtime/quotes")
        return {
            "symbol": item.get("symbol") or item.get("ts_code") or tencent,
            "name": item.get("name"),
            "close": item.get("close", item.get("last")),
            "pre_close": item.get("pre_close"),
            "change": item.get("change"),
            "pct_chg": item.get("pct_chg", item.get("change_percent")),
            "time": normalize_quote_as_of(
                item.get("source_time") or item.get("time") or payload.get("fetched_at"),
                naive_tz=BEIJING_TZ,
            ),
            "source": payload.get("source") or "fin-data",
            "pending_finance_db": True,
        }
    web_mkt = "HK" if mkt == "HK" else "US"
    web_sym = web_symbol(symbol, web_mkt)
    payload = http.get(
        "/api/v1/web/quote",
        {"symbol": web_sym, "market": web_mkt},
        source="/api/v1/web/quote",
    )
    if isinstance(payload, dict) and payload.get("success") is False:
        raise DataError(
            str(payload.get("error") or "web quote failed"),
            source="/api/v1/web/quote",
        )
    last = _as_float((payload or {}).get("price") or (payload or {}).get("last"))
    prev = _as_float(
        (payload or {}).get("previous_close") or (payload or {}).get("prev_close")
    )
    change = _as_float((payload or {}).get("change"))
    pct = _as_float(
        (payload or {}).get("change_pct") or (payload or {}).get("change_percent")
    )
    return {
        "symbol": (payload or {}).get("symbol") or web_sym,
        "name": (payload or {}).get("name")
        or (payload or {}).get("longname")
        or (payload or {}).get("shortname"),
        "last": last,
        "prev_close": prev,
        "change": change,
        "change_percent": pct,
        "time": (payload or {}).get("time")
        or (payload or {}).get("regular_market_time"),
        "source": (payload or {}).get("source")
        or (payload or {}).get("_strategy")
        or "web/quote",
    }


def kline(
    symbol: str,
    market: str = "A",
    days: int = 250,
    *,
    client: FinDataClient | None = None,
    open_client: Any = None,
) -> list[dict[str, Any]]:
    """日 K。返回 ``[{date,open,high,low,close,volume}]``，按日期升序。

    A 股、港股、美股日线走开放库对应数据集，价格和成交量保持上游原类型。
    美股字段名是 ``pct_change``。分钟多周期 K 线公开库还没有，临时仍读 fin-data。
    """
    http = _client(client)
    mkt = (market or "A").upper()
    start, end = _date_window(int(days), market=mkt)
    limit = max(int(days), 1)
    if mkt not in {"HK", "US"}:
        from ..a_share_open import a_share_equity_open_code, fetch_daily_rows

        if a_share_equity_open_code(symbol):
            rows = fetch_daily_rows(
                symbol,
                start=start,
                end=end,
                limit=limit,
                client=open_client,
            )
            mapped: list[dict[str, Any]] = []
            for row in rows:
                mapped.append(
                    {
                        "date": _norm_date(row.get("trade_date") or row.get("date")),
                        "open": row.get("open"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "close": row.get("close"),
                        "volume": row.get("vol")
                        if row.get("vol") is not None
                        else row.get("volume"),
                    }
                )
            mapped = [row for row in mapped if row.get("date")]
            mapped.sort(key=lambda row: row["date"] or "")
            return mapped[-limit:]
    if mkt == "HK":
        path = "/api/v1/findata/hk/quote/daily"
        params = {
            "ts_code": ts_code(symbol, "HK"),
            "start_date": start,
            "end_date": end,
            "limit": limit,
        }
    elif mkt == "US":
        path = "/api/v1/findata/us/quote/daily"
        params = {
            "ts_code": ts_code(symbol, "US"),
            "start_date": start,
            "end_date": end,
            "limit": limit,
        }
    else:
        path = "/api/v1/findata/stock/quote/daily"
        params = {
            "ts_code": ts_code(symbol, "A"),
            "start_date": start,
            "end_date": end,
            "limit": limit,
        }
    payload = http.get(path, params, source=path)
    rows = _rows(payload, "items")
    mapped: list[dict[str, Any]] = []
    for row in rows:
        mapped.append(
            {
                "date": _norm_date(row.get("trade_date") or row.get("date")),
                "open": row.get("open"),
                "high": row.get("high"),
                "low": row.get("low"),
                "close": row.get("close"),
                "vol": row.get("vol") if row.get("vol") is not None else row.get("volume"),
                "volume": row.get("vol") if row.get("vol") is not None else row.get("volume"),
                "pct_chg": row.get("pct_chg", row.get("pct_change")),
            }
        )
    mapped = [r for r in mapped if r.get("date")]
    mapped.sort(key=lambda r: r["date"] or "")
    return mapped[-limit:]


def money_flow(
    symbol: str,
    *,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """个股日级资金流。``GET /api/v1/aspd/moneyflow/daily120``（东财；失败走 Tushare moneyflow）。"""
    http = _client(client)
    code = a_share_digits(symbol)
    path = "/api/v1/aspd/moneyflow/daily120"
    payload = http.get(path, {"code": code}, source=path)
    records = _rows(payload, "records")
    return {
        "symbol": payload.get("code") if isinstance(payload, dict) else code,
        "unit": (payload or {}).get("unit") if isinstance(payload, dict) else "元",
        "records": records,
        "source": (
            payload.get("source")
            if isinstance(payload, dict) and str(payload.get("source") or "").startswith("open:")
            else "aspd.moneyflow.daily120"
        ),
    }


def announcements(
    symbol: str,
    page_size: int = 30,
    *,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """巨潮公告。``GET /api/v1/aspd/announcements``（cninfo，免 Tushare key）。"""
    http = _client(client)
    code = a_share_digits(symbol)
    path = "/api/v1/aspd/announcements"
    payload = http.get(path, {"code": code, "page_size": page_size}, source=path)
    return {
        "symbol": (payload or {}).get("code") if isinstance(payload, dict) else code,
        "count": (payload or {}).get("count")
        if isinstance(payload, dict)
        else len(_rows(payload, "records")),
        "records": _rows(payload, "records"),
        "source": (
            payload.get("source")
            if isinstance(payload, dict) and str(payload.get("source") or "").startswith("open:")
            else "aspd.announcements"
        ),
    }


def news(
    page_size: int = 50,
    *,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """东财 7×24。``GET /api/v1/aspd/news/global``（免 key）。"""
    http = _client(client)
    path = "/api/v1/aspd/news/global"
    payload = http.get(path, {"page_size": page_size}, source=path)
    records = _rows(payload, "records")
    count = payload.get("count") if isinstance(payload, dict) else None
    if count is None and isinstance(payload, dict):
        count = payload.get("page_count")
    if count is None:
        count = len(records)
    return {
        "count": count,
        "records": records,
        "source": (
            payload.get("source")
            if isinstance(payload, dict) and str(payload.get("source") or "").startswith("open:")
            else "aspd.news.global"
        ),
    }


def fundamentals(
    symbol: str,
    market: str = "A",
    *,
    client: FinDataClient | None = None,
    open_client: Any = None,
) -> dict[str, Any]:
    """财务指标最新一期。

    A 股个股：开放库 ``fina_indicator``，小数保持原类型。
    港：``GET /api/v1/findata/hk/fina/indicator``。
    美：``GET /api/v1/findata/us/fina/indicator``。
    """
    http = _client(client)
    mkt = (market or "A").upper()
    if mkt == "HK":
        path = "/api/v1/findata/hk/fina/indicator"
        params = {"ts_code": ts_code(symbol, "HK"), "limit": 4}
    elif mkt == "US":
        path = "/api/v1/findata/us/fina/indicator"
        params = {"ts_code": ts_code(symbol, "US"), "limit": 4}
    else:
        from ..a_share_open import a_share_equity_open_code
        from ..open_financedb import OpenFinanceDbError
        from ..open_masterdata import fetch_point

        open_code = a_share_equity_open_code(symbol)
        if open_code:
            try:
                payload = fetch_point(
                    "fina_indicator", code=open_code, limit=4, client=open_client
                )
            except OpenFinanceDbError as exc:
                raise DataError(str(exc), source="/v1/datasets/fina_indicator/rows") from exc
            rows = payload.get("items") if isinstance(payload, dict) else None
            item = rows[-1] if isinstance(rows, list) and rows else {}
            if not isinstance(item, dict):
                item = {}
            return {
                "symbol": item.get("ts_code") or open_code,
                "end_date": _norm_date(item.get("end_date")),
                "roe": item.get("roe"),
                "roa": item.get("roa"),
                "gross_margin": item.get("grossprofit_margin"),
                "net_margin": item.get("netprofit_margin"),
                "debt_to_assets": item.get("debt_to_assets"),
                "source": "/v1/datasets/fina_indicator/rows",
                "decimal_json": "passthrough",
                "not_aligned": payload.get("not_aligned") if isinstance(payload, dict) else None,
                "raw": item,
            }
        path = "/api/v1/findata/fina/indicator"
        params = {"ts_code": ts_code(symbol, "A"), "limit": 4}
        payload = http.get(path, params, source=path)
        item = _first_item(payload, "items") or {}
        return {
            "symbol": item.get("ts_code") or ts_code(symbol, "A"),
            "end_date": _norm_date(item.get("end_date") or item.get("period")),
            "roe": _as_float(item.get("roe")),
            "roa": _as_float(item.get("roa")),
            "gross_margin": _as_float(
                item.get("grossprofit_margin") or item.get("gross_margin")
            ),
            "net_margin": _as_float(item.get("netprofit_margin") or item.get("net_margin")),
            "debt_to_assets": _as_float(item.get("debt_to_assets")),
            "source": path,
            "raw": item,
        }
    payload = http.get(path, params, source=path)
    item = _first_item(payload, "items") or {}
    source = (
        payload.get("source")
        if isinstance(payload, dict) and str(payload.get("source") or "").startswith("open:")
        else path
    )
    return {
        "symbol": item.get("ts_code")
        or ts_code(symbol, mkt if mkt in {"HK", "US"} else "A"),
        "end_date": _norm_date(item.get("end_date") or item.get("period")),
        "roe": item.get("roe"),
        "roa": item.get("roa"),
        "gross_margin": item.get("grossprofit_margin") or item.get("gross_margin"),
        "net_margin": item.get("netprofit_margin") or item.get("net_margin"),
        "debt_to_assets": item.get("debt_to_assets"),
        "source": source,
        "raw": item,
    }


def research(
    symbol: str,
    max_pages: int = 2,
    *,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """东财研报列表。``GET /api/v1/aspd/research/reports``（免 Tushare key）。"""
    http = _client(client)
    code = a_share_digits(symbol)
    path = "/api/v1/aspd/research/reports"
    payload = http.get(path, {"code": code, "max_pages": max_pages}, source=path)
    return {
        "symbol": (payload or {}).get("code") if isinstance(payload, dict) else code,
        "total": (payload or {}).get("total") if isinstance(payload, dict) else None,
        "records": _rows(payload, "records"),
        "source": "aspd.research.reports",
    }


def gold(*, client: FinDataClient | None = None) -> dict[str, Any]:
    """伦敦金现货。``GET /api/v1/realtime/precious-metals?products=hf_XAU``（黄金价格网，免 key）。

    返回 ``{symbol,name,last,change_percent,source}``。
    """
    http = _client(client)
    path = "/api/v1/realtime/precious-metals"
    payload = http.get(path, {"products": "hf_XAU"}, source=path)
    if isinstance(payload, dict) and payload.get("success") is False:
        raise DataError(
            str(
                payload.get("error") or payload.get("detail") or "gold upstream failed"
            ),
            source=path,
        )
    item = _first_item(payload, "items")
    if not item:
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            item = data.get("hf_XAU") if isinstance(data.get("hf_XAU"), dict) else None
    if not item:
        raise DataError("empty gold items", source=path)
    return {
        "symbol": item.get("product_key") or "hf_XAU",
        "name": item.get("name") or "伦敦金",
        "last": _as_float(item.get("current_price") or item.get("last")),
        "change_percent": _as_float(item.get("change_percent")),
        "source": (
            (payload.get("source") if isinstance(payload, dict) else None)
            or "黄金价格网"
        ),
    }


def _pick_cn_yield(curve: Any, term: str) -> float | None:
    if not isinstance(curve, list):
        return None
    for point in curve:
        if (
            isinstance(point, dict)
            and str(point.get("term") or "").upper() == term.upper()
        ):
            return _as_float(
                point.get("value") or point.get("yield") or point.get("rate")
            )
    return None


def _bond_from_overview(payload: Any) -> dict[str, Any]:
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, dict):
        items = payload if isinstance(payload, dict) else {}
    cn = items.get("cn_curve")
    us = items.get("us_tycr") if isinstance(items.get("us_tycr"), dict) else {}
    funding = items.get("funding") if isinstance(items.get("funding"), dict) else {}
    shibor = items.get("shibor") if isinstance(items.get("shibor"), dict) else {}
    lpr = items.get("lpr") if isinstance(items.get("lpr"), dict) else {}
    dr007 = (
        funding.get("dr007_latest")
        if isinstance(funding.get("dr007_latest"), dict)
        else {}
    )
    return {
        "yield_cn_10y": _pick_cn_yield(cn, "10Y"),
        "yield_cn_2y": _pick_cn_yield(cn, "2Y"),
        "yield_cn_30y": _pick_cn_yield(cn, "30Y"),
        "yield_us_10y": _as_float(us.get("y10")),
        "yield_us_2y": _as_float(us.get("y2")),
        "dr007": _as_float(dr007.get("value")),
        "shibor_on": _as_float(shibor.get("on") or shibor.get("ON")),
        "lpr_1y": _as_float(lpr.get("y1") or lpr.get("1y")),
        "source": "/api/v1/composite/bond-overview",
    }


def _latest_tushare_value(rows: list[dict[str, Any]], *keys: str) -> float | None:
    if not rows:
        return None
    newest = max(rows, key=lambda r: str(r.get("trade_date") or r.get("date") or ""))
    for key in keys:
        val = _as_float(newest.get(key))
        if val is not None:
            return val
    return None


def bond(*, client: FinDataClient | None = None) -> dict[str, Any]:
    """中美 10Y 国债收益率等。优先 ``GET /api/v1/composite/bond-overview``；
    失败再拆 ``GET /api/v1/findata/rate/yc-cb`` + ``/us-tycr``。缺字段为 None。
    """
    http = _client(client)
    out = {
        "yield_cn_10y": None,
        "yield_cn_2y": None,
        "yield_cn_30y": None,
        "yield_us_10y": None,
        "yield_us_2y": None,
        "dr007": None,
        "shibor_on": None,
        "lpr_1y": None,
        "source": None,
    }
    errors: list[str] = []
    try:
        payload = http.get(
            "/api/v1/composite/bond-overview", source="/api/v1/composite/bond-overview"
        )
        mapped = _bond_from_overview(payload)
        for key, val in mapped.items():
            if val is not None:
                out[key] = val
        out["source"] = mapped.get("source")
    except DataError as exc:
        errors.append(str(exc))

    if out["yield_cn_10y"] is None:
        start, end = _date_window(21)
        try:
            cn = http.get(
                "/api/v1/findata/rate/yc-cb",
                {
                    "ts_code": "1001.CB",
                    "curve_term": 10.0,
                    "start_date": start,
                    "end_date": end,
                    "limit": 20,
                },
                source="/api/v1/findata/rate/yc-cb",
            )
            out["yield_cn_10y"] = _latest_tushare_value(
                _rows(cn, "items"), "yield", "rate", "curve_yield"
            )
            out["source"] = (
                (out["source"] or "") + "+yc-cb"
                if out["source"]
                else "/api/v1/findata/rate/yc-cb"
            )
        except DataError as exc:
            errors.append(str(exc))
    if out["yield_us_10y"] is None:
        start, end = _date_window(21, market="US")
        try:
            us = http.get(
                "/api/v1/findata/rate/us-tycr",
                {"start_date": start, "end_date": end, "fields": "y2,y10", "limit": 20},
                source="/api/v1/findata/rate/us-tycr",
            )
            rows = _rows(us, "items")
            out["yield_us_10y"] = _latest_tushare_value(rows, "y10")
            if out["yield_us_2y"] is None:
                out["yield_us_2y"] = _latest_tushare_value(rows, "y2")
            out["source"] = (
                (out["source"] or "") + "+us-tycr"
                if out["source"]
                else "/api/v1/findata/rate/us-tycr"
            )
        except DataError as exc:
            errors.append(str(exc))

    if out["source"] is None and errors:
        raise DataError("; ".join(errors), source="bond")
    return out


def _fund_from_ifund(code: str, ifund: IfundClient) -> dict[str, Any] | None:
    try:
        detail = ifund.detail(code)
    except DataError:
        detail = None
    name = None
    nav = None
    acc_nav = None
    nav_date = None
    if isinstance(detail, dict):
        name = detail.get("name") or detail.get("fund_name")
        nav = _as_float(
            detail.get("nav") or detail.get("unit_nav") or detail.get("nav_unit")
        )
        acc_nav = _as_float(
            detail.get("acc_nav") or detail.get("accum_nav") or detail.get("nav_acc")
        )
        nav_date = _norm_date(
            detail.get("nav_date") or detail.get("trade_date") or detail.get("date")
        )
    try:
        series = ifund.nav(code, limit=4)
    except DataError:
        series = None
    rows = _rows(series, "items") if series is not None else []
    if rows:
        last = rows[-1]
        nav_date = _norm_date(last.get("date")) or nav_date
        # ifund /nav 的 nav 字段实际是累计净值（acc_nav 优先）
        series_val = _as_float(last.get("nav"))
        if acc_nav is None:
            acc_nav = series_val
        if nav is None:
            nav = series_val
    if name is None and nav is None and acc_nav is None:
        return None
    return {
        "code": code,
        "name": name,
        "nav": nav,
        "acc_nav": acc_nav,
        "date": nav_date,
        "source": "ifund",
    }


def _fund_from_open(code: str, open_client: Any = None) -> dict[str, Any]:
    """基金净值和名称。``unit_nav`` 保持上游类型，日期列是 ``nav_date``。"""
    from ..open_financedb import OpenFinanceDbError
    from ..open_masterdata import fetch_point

    ts = ts_code(code, "FUND")
    source = "/v1/datasets/fund_nav/rows"
    try:
        payload = fetch_point("fund_nav", code=ts, limit=8, client=open_client)
    except OpenFinanceDbError as exc:
        raise DataError(str(exc), source=source) from exc
    rows = payload.get("items") if isinstance(payload, dict) else []
    newest = None
    if isinstance(rows, list) and rows:
        newest = max(rows, key=lambda r: str(r.get("nav_date") or ""))
    name = None
    try:
        basic = fetch_point("fund_basic", code=ts, limit=1, client=open_client)
        bitems = basic.get("items") if isinstance(basic, dict) else None
        bitem = bitems[0] if isinstance(bitems, list) and bitems else None
        if isinstance(bitem, dict):
            name = bitem.get("name")
    except OpenFinanceDbError:
        name = None
    if not newest and not name:
        raise DataError("empty fund nav", source=source)
    newest = newest or {}
    return {
        "code": bare_code(code),
        "name": name,
        "nav": newest.get("unit_nav"),
        "acc_nav": newest.get("accum_nav"),
        "date": _norm_date(newest.get("nav_date")),
        "source": source,
        "decimal_json": "passthrough",
        "not_aligned": "没有名为 nav 的字段；日期列是 nav_date",
    }


def fund(
    nav: str | None = None,
    code: str | None = None,
    *,
    client: FinDataClient | None = None,
    ifund: IfundClient | None = None,
    open_client: Any = None,
) -> dict[str, Any]:
    """基金净值。``fund(nav="000001")`` → ``{code,name,nav,acc_nav,date}``。

    优先 iFund ``GET /api/fund/{code}`` + ``/nav``（需 ``MYFUND_IFUND_TOKEN``）；
    无 token / 失败则走开放库 ``fund_nav`` 和 ``fund_basic``。净值保持上游类型。
    """
    raw = (nav or code or "").strip()
    if not raw:
        raise DataError("fund code required", source="tasksdk.fund")
    fund_code = _digits_or_code(raw)
    ifund_client = _ifund(ifund)
    mapped = _fund_from_ifund(fund_code, ifund_client)
    if mapped and (mapped.get("nav") is not None or mapped.get("acc_nav") is not None):
        return mapped
    _ = client
    return _fund_from_open(fund_code, open_client)


def _digits_or_code(symbol: str) -> str:
    body = bare_code(symbol)
    digits = "".join(ch for ch in body if ch.isdigit())
    return digits.zfill(6) if digits else body


def fund_detail(
    code: str,
    *,
    ifund: IfundClient | None = None,
) -> dict[str, Any]:
    """基金详情。``GET iFund /api/fund/{code}``。"""
    raw = _digits_or_code(code)
    payload = _ifund(ifund).detail(raw)
    if not isinstance(payload, dict):
        raise DataError("empty fund detail", source=f"/api/fund/{raw}")
    return payload


def fund_holdings(
    code: str,
    *,
    ifund: IfundClient | None = None,
) -> dict[str, Any]:
    """前十大/季度持仓。``GET iFund /api/fund/{code}/holdings``。"""
    raw = _digits_or_code(code)
    payload = _ifund(ifund).holdings(raw)
    rows = _rows(payload, "holdings", "items", "records")
    asof = None
    if isinstance(payload, dict):
        asof = (
            payload.get("quarter") or payload.get("end_date") or payload.get("period")
        )
    return {
        "code": raw,
        "holdings": rows,
        "asof": asof,
        "source": "ifund.holdings",
    }


def fund_portfolio(
    code: str,
    *,
    client: FinDataClient | None = None,
    open_client: Any = None,
) -> dict[str, Any]:
    """全持仓。开放库 ``fund_portfolio``，金额保持上游字符串。"""
    _ = client
    from ..open_financedb import OpenFinanceDbError
    from ..open_masterdata import fetch_point

    ts = ts_code(code, "FUND")
    source = "/v1/datasets/fund_portfolio/rows"
    try:
        payload = fetch_point("fund_portfolio", code=ts, limit=80, client=open_client)
    except OpenFinanceDbError as exc:
        raise DataError(str(exc), source=source) from exc
    items = payload.get("items") if isinstance(payload, dict) else []
    return {
        "code": bare_code(code),
        "ts_code": ts,
        "items": items if isinstance(items, list) else [],
        "source": source,
        "decimal_json": "passthrough",
        "not_aligned": payload.get("not_aligned") if isinstance(payload, dict) else None,
    }


def index_sector(
    src: str = "sw",
    *,
    ts_code_value: str | None = None,
    trade_date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """行业指数日行情。``GET /api/v1/findata/index/sector/{sw|ci|dc|ths}``。"""
    kind = (src or "sw").strip().lower()
    if kind not in {"sw", "ci", "dc", "ths"}:
        kind = "sw"
    http = _client(client)
    path = f"/api/v1/findata/index/sector/{kind}"
    params = {
        "ts_code": ts_code_value,
        "trade_date": trade_date,
        "start_date": start_date,
        "end_date": end_date,
    }
    payload = http.get(path, params, source=path)
    return {
        "src": kind,
        "items": _rows(payload, "items"),
        "source": path,
    }


__all__ = [
    "QUOTE_KEYS",
    "announcements",
    "bond",
    "fund",
    "fund_detail",
    "fund_holdings",
    "fund_portfolio",
    "fundamentals",
    "gold",
    "index_sector",
    "kline",
    "money_flow",
    "news",
    "quote",
    "research",
]
QUOTE_KEYS = _QUOTE_KEYS


def factor_catalog(query: str = "") -> list[dict[str, Any]]:
    """Same local callable catalogue as workflow data_factor; no HTTP request."""
    from app.factor_catalog import load_factor_catalog

    rows = load_factor_catalog()
    needle = query.strip().casefold()
    return [row for row in rows if not needle or needle in str(row).casefold()]


def factor_readings(
    symbol: str,
    factors: list[str],
    *,
    trade_date: str | None = None,
    window: Any = None,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """Same build_factor_insight as workflow, including PEG5Y and ROE percentiles.

    Returns factor_insight/v1, including current/percentiles/gaps and provenance;
    factor paths are resolved from the shared callable catalogue.
    """
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    from app.factor_insight import build_factor_insight

    http = _client(client)

    async def fetch(path, params):
        return await asyncio.to_thread(http.get, path, params, source=path)

    def run():
        return asyncio.run(
            build_factor_insight(
                symbol, factors, trade_date=trade_date, window=window, fetcher=fetch
            )
        )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return run()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(run).result()


def screen_execute(
    conditions: dict | list,
    *,
    universe: dict | None = None,
    sort: dict | None = None,
    limit: int = 100,
    as_of: str | None = None,
    client: FinDataClient | None = None,
) -> dict[str, Any]:
    """Compile shared ScreenSpec and POST /api/v1/screen/execute (read only)."""
    from app.screen_spec import compile_screen_spec

    spec = compile_screen_spec(
        universe or {"mode": "screening", "asset_type": "stock"},
        conditions,
        sort=sort,
        limit=limit,
        as_of=as_of,
    )
    return _client(client).post("/api/v1/screen/execute", spec.model_dump(mode="json"))


__all__ += ["factor_catalog", "factor_readings", "screen_execute"]
