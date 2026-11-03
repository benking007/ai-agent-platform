"""Small, independently dated facts modules; no page aggregation or AI calls.

Identity comes from the canonical security master, including explicit codes.
All reads go through the request-scoped loader so consumers can share identical
atomic requests without invoking OnePage, a dossier, or the UI view model.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import math
import re
from typing import Any

from .loader import fetch_json


_VENUES = {"SH": "SH", "XSHG": "SH", "SSE": "SH", "SZ": "SZ", "XSHE": "SZ",
           "SZSE": "SZ", "BJ": "BJ", "BSE": "BJ", "XBEI": "BJ", "HK": "HK",
           "HKEX": "HK", "XHKG": "HK", "US": "US", "NASDAQ": "NASDAQ",
           "NYSE": "NYSE", "AMEX": "AMEX", "XNAS": "NASDAQ", "XNYS": "NYSE"}
_MARKETS = {"A": "CN", "ASHARE": "CN", "CN": "CN", "SH": "CN", "SZ": "CN", "BJ": "CN",
            "HK": "HK", "US": "US"}
_CN_VENUES = {"SH", "SZ", "BJ"}
_MODULES = {"quote", "fundamentals", "valuation", "events", "ownership", "technicals", "specialty"}
# Independent sources must finish before the service's default eight-second
# module deadline. The optional derived quote has its own smaller budget, so
# valuation's sequential worst case remains bounded at six seconds.
OPTIONAL_READ_TIMEOUT_SECONDS = 4.0
DERIVED_QUOTE_TIMEOUT_SECONDS = 2.0


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _date(value: Any) -> str | None:
    text = _text(value)
    if re.fullmatch(r"\d{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _time(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    if re.fullmatch(r"\d{14}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}T{text[8:10]}:{text[10:12]}:{text[12:14]}"
    if re.fullmatch(r"\d{8}|\d{4}-\d{2}-\d{2}", text):
        return _date(text)
    try:
        # Do not manufacture a provider observation time from cache insertion.
        return datetime.fromisoformat(text.replace("Z", "+00:00")).isoformat()
    except ValueError:
        return None


def _first(row: dict, *keys: str) -> Any:
    for key in keys:
        if row.get(key) is not None:
            return row[key]
    return None


def _rows(payload: Any, *keys: str) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in keys or ("items",):
            if isinstance(payload.get(key), list):
                return [row for row in payload[key] if isinstance(row, dict)]
    return []


def _latest(rows: list[dict], *keys: str) -> dict:
    return max(rows, key=lambda row: _text(_first(row, *keys)), default={})


def _subject(row: dict) -> dict | None:
    venue = _text(row.get("market")).upper()
    code = _text(row.get("code")).upper()
    if venue in _CN_VENUES and re.fullmatch(r"\d{6}", code):
        symbol, market = f"{code}.{venue}", "CN"
    elif venue == "HK" and re.fullmatch(r"\d{1,5}", code):
        symbol, market = f"{code.zfill(5)}.HK", "HK"
    elif venue == "US" and re.fullmatch(r"[A-Z][A-Z0-9.\-^=]{0,24}", code):
        symbol, market = code, "US"
    else:
        return None
    return {"id": f"{market}:{symbol}", "symbol": symbol, "market": market,
            "exchange": venue if market == "CN" else (_text(row.get("exchange") or row.get("venue")) or None),
            "name": _text(row.get("name") or row.get("name_en")) or None,
            "asset_type": "stock", "currency": _text(row.get("currency")).upper() or None}


def _is_equity(row: dict) -> bool:
    return (_text(row.get("instrument_type")).lower() == "equity"
            and _text(row.get("governance_flag")).lower() != "quarantine"
            and str(row.get("is_index") or "0") not in {"1", "True"})


async def resolve_subject(query: str, market: str = "", exchange: str = "") -> dict:
    """Resolve code/name against the master; never infer a mainland exchange."""
    query = _text(query)
    market_arg, exchange_arg = _text(market).upper(), _text(exchange).upper()
    if not query or len(query) > 120:
        return {"status": "not_found", "message": "请输入产品代码或名称。"}
    if market_arg and market_arg not in _MARKETS:
        return {"status": "unsupported", "message": "本期仅支持 A 股、港股和美股股票。"}
    if exchange_arg and exchange_arg not in _VENUES:
        return {"status": "unsupported", "message": "该交易所暂不支持。"}
    selected_market = _MARKETS.get(market_arg, "")
    selected_venue = _VENUES.get(exchange_arg, "")
    if market_arg in _CN_VENUES:
        if selected_venue and selected_venue != market_arg:
            return {"status": "not_found", "message": "市场与交易所不一致。"}
        selected_venue = market_arg
    if selected_venue:
        venue_market = "CN" if selected_venue in _CN_VENUES else "HK" if selected_venue == "HK" else "US"
        if selected_market and selected_market != venue_market:
            return {"status": "not_found", "message": "市场与交易所不一致。"}
        selected_market = venue_market

    token, embedded = query.upper(), ""
    match = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)|(?:SH|SZ|BJ)(\d{6})", token)
    if match:
        token = match[1] or match[3]
        embedded = match[2] or query[:2].upper()
    elif match := re.fullmatch(r"(\d{1,5})\.HK|HK(\d{1,5})", token):
        token, embedded = (match[1] or match[2]).zfill(5), "HK"
    elif match := re.fullmatch(r"([A-Z][A-Z0-9.\-^=]{0,24})\.(US|NASDAQ|NYSE|AMEX)", token):
        token, embedded = match[1], match[2]
    if embedded:
        embedded_market = "CN" if embedded in _CN_VENUES else "HK" if embedded == "HK" else "US"
        if ((selected_market and selected_market != embedded_market)
                or (selected_venue and selected_venue != embedded and embedded != "US")):
            return {"status": "not_found", "message": "代码中的市场与指定市场不一致。"}
        selected_market = embedded_market
        if embedded != "US":
            selected_venue = embedded
    code_query = bool(re.fullmatch(r"\d{1,6}|[A-Z][A-Z0-9.\-^=]{0,24}", token))
    params: dict[str, Any] = {"limit": 21, "offset": 0}
    if selected_market:
        params["market"] = selected_venue if selected_venue in _CN_VENUES else selected_market
    if code_query:
        params["code"] = token.zfill(5) if token.isdigit() and (selected_market == "HK" or (not selected_market and len(token) < 6)) else token
    else:
        params["name"] = query
    payload = await fetch_json("/api/v1/instruments", params)
    if not isinstance(payload, dict) or payload.get("error"):
        raise RuntimeError("security_master_unavailable")
    rows = _rows(payload)
    if code_query and not rows and not embedded and not token.isdigit():
        # English company names may resemble tickers. An empty exact code lookup
        # can fall back to the master's name index, never a provider guess.
        params = {**params, "name": query}
        params.pop("code", None)
        payload = await fetch_json("/api/v1/instruments", params)
        if not isinstance(payload, dict) or payload.get("error"):
            raise RuntimeError("security_master_unavailable")
        rows = _rows(payload)
    filtered = []
    for row in rows:
        row_market = _text(row.get("market")).upper()
        actual_market = "CN" if row_market in _CN_VENUES else row_market
        actual_venue = row_market if row_market in _CN_VENUES | {"HK"} else _VENUES.get(_text(row.get("exchange")).upper(), _text(row.get("exchange")).upper())
        if selected_market and actual_market != selected_market:
            continue
        if selected_venue and actual_venue != selected_venue and not (selected_venue == "US" and actual_market == "US"):
            continue
        # Enforce exact code matching even if an upstream route returns a stray
        # row or the same numeric code exists on another mainland exchange.
        if "code" in params:
            expected = params["code"]
            actual = _text(row.get("code")).upper()
            if row_market == "HK" and actual.isdigit():
                actual, expected = actual.zfill(5), expected.zfill(5)
            if actual != expected:
                continue
        filtered.append(row)
    candidates = {subject["id"]: subject for row in filtered if _is_equity(row)
                  if (subject := _subject(row)) is not None}
    values = list(candidates.values())
    if len(values) == 1 and not payload.get("has_more"):
        return {"status": "resolved", "subject": values[0]}
    if values:
        return {"status": "ambiguous", "candidates": values[:20], "message": "找到多个可能的股票，请指定市场或完整代码。"}
    if filtered:
        return {"status": "unsupported", "message": "该产品不是本期支持的股票类型。"}
    return {"status": "not_found", "message": "产品主档中未找到该股票，请核对代码与市场。"}


def _base(status: str = "unavailable", *, as_of: Any = None) -> dict:
    return {"status": status, "as_of": as_of, "metrics": [], "items": [], "missing": [], "limitations": [], "evidence": []}


async def _read(path: str, params: dict, result: dict) -> Any:
    result["evidence"].append({"endpoint": path, "params": dict(params)})
    payload = await fetch_json(path, params)
    if not isinstance(payload, (dict, list)):
        raise ValueError("invalid_atomic_payload")
    if isinstance(payload, dict) and (payload.get("error") or payload.get("success") is False):
        raise ValueError("atomic_source_unavailable")
    return payload


async def _optional_read(path: str, params: dict, result: dict, missing: str) -> Any:
    """An unavailable dependency does not erase independent available facts."""
    try:
        return await asyncio.wait_for(_read(path, params, result), OPTIONAL_READ_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        result["missing"].extend([missing, f"{missing.removesuffix('_request_failed')}_timeout"])
        result["limitations"].append("部分数据源超过单独采集预算；已返回的独立事实仍保留，超时部分未用零值替代。")
        return {}
    except Exception:
        result["missing"].append(missing)
        result["limitations"].append("部分数据源暂不可用；已返回的独立事实仍保留。")
        return {}


def _add(result: dict, key: str, value: Any, unit: str, *, period: Any = None, as_of: Any = None,
         currency: str | None = None, scale: float = 1) -> None:
    numeric = _number(value)
    scaled = numeric * scale if numeric is not None else None
    if scaled is None or not math.isfinite(scaled):
        result["missing"].append(key)
        return
    metric = {"key": key, "value": scaled, "unit": unit, "period": period,
              "as_of": as_of if as_of is not None else result["as_of"]}
    if currency:
        metric["currency"] = currency
    result["metrics"].append(metric)


def _finish(result: dict, *, force_partial: bool = False) -> dict:
    result["missing"] = list(dict.fromkeys(result["missing"]))
    result["limitations"] = list(dict.fromkeys(result["limitations"]))
    has_data = bool(result["metrics"] or result["items"])
    # Delay, page limits and methodology notes are informative, not failures.
    # Missing timestamps, stale values and uncertain semantics are explicitly
    # represented in `missing` or `force_partial` by the individual adapter.
    result["status"] = ("partial" if force_partial or result["missing"] else "ok") if has_data else "unavailable"
    return result


def _code(subject: dict) -> str:
    return subject["symbol"].rsplit(".", 1)[0] if subject["market"] != "US" else subject["symbol"]


def _matches(row: dict, subject: dict) -> bool:
    identity = _first(row, "ts_code", "symbol", "code")
    if identity is None:
        return True  # Some atomic financial rows are bound only by the request.
    token = _text(identity).upper()
    expected = subject["symbol"].upper()
    if token == expected:
        return True
    if ":" in token:
        # The web quote's Google path emits 0700:HKG / AAPL:NASDAQ. Keep
        # exchange information: stripping every suffix would accept a ticker
        # from the wrong market or contradict a verified master venue.
        if token.count(":") != 1:
            return False
        code, venue = token.split(":", 1)
        if subject["market"] == "HK":
            return venue in {"HKG", "HKEX"} and code.isdigit() and code.zfill(5) == _code(subject)
        if subject["market"] == "US" and venue in {"NASDAQ", "NYSE", "AMEX"}:
            master_venue = _VENUES.get(_text(subject.get("exchange")).upper())
            return code == expected and (master_venue not in {"NASDAQ", "NYSE", "AMEX"} or master_venue == venue)
        return False
    if subject["market"] == "CN":
        return token in {_code(subject), f"{subject['exchange']}{_code(subject)}"}
    if subject["market"] == "HK":
        token = token.removeprefix("HK").removesuffix(".HK")
        return token.isdigit() and token.zfill(5) == _code(subject)
    return token.removesuffix(".US").removeprefix("US") == expected


async def _quote(subject: dict) -> dict:
    result = _base()
    market, currency = subject["market"], subject.get("currency")
    if market == "US":
        payload = await _read("/api/v1/tushare/us/quote/daily", {"ts_code": subject["symbol"], "limit": 1}, result)
        row = _latest([r for r in _rows(payload) if _matches(r, subject)], "trade_date")
        result["limitations"].append("美股报价为最近可用日线收盘数据，并非盘中实时价格。")
        result["as_of"] = _date(row.get("trade_date"))
    else:
        symbol = f"{subject['exchange'].lower()}{_code(subject)}" if market == "CN" else f"hk{_code(subject)}"
        payload = await _read("/api/v1/realtime/quotes", {"symbols": symbol}, result)
        row = next((row for row in _rows(payload) if _matches(row, subject)), {})
        result["as_of"] = _time(_first(row, "time", "timestamp", "trade_date"))
        if market == "HK":
            result["limitations"].append("港股行情延迟 15 分钟。")
    if not row:
        result["missing"].append("quote")
        return result
    actual_currency = _text(row.get("currency")).upper()
    if actual_currency and currency and actual_currency != currency:
        result["missing"].append("quote_currency_conflict")
        return result
    currency = actual_currency or currency
    for key, fields in {"price": ("last", "price", "close"), "previous_close": ("prev_close", "pre_close"),
                        "open": ("open",), "high": ("high",), "low": ("low",)}.items():
        _add(result, key, _first(row, *fields), "currency", currency=currency)
    _add(result, "change_pct", _first(row, "change_percent", "changePercent", "pct_change", "pct_chg"), "percent")
    if not result["as_of"]:
        result["missing"].append("quote_observation_time")
        result["limitations"].append("报价未提供可核验的观察时间。")
    if not currency:
        result["missing"].append("quote_currency")
        result["limitations"].append("报价币种未核验。")
    return _finish(result)


async def _fundamentals(subject: dict) -> dict:
    result = _base()
    market = subject["market"]
    path = "/api/v1/tushare/fina/indicator" if market == "CN" else f"/api/v1/tushare/{market.lower()}/fina/indicator"
    params = {"ts_code": subject["symbol"], "limit": 1}
    statement_payloads = []
    if market == "CN":
        payload, income, cashflow = await asyncio.gather(
            _optional_read(path, params, result, "financial_indicator_request_failed"),
            _optional_read("/api/v1/tushare/fina/income", {"ts_code": subject["symbol"], "limit": 2, "report_type": "1"}, result, "income_statement_request_failed"),
            _optional_read("/api/v1/tushare/fina/cashflow", {"ts_code": subject["symbol"], "limit": 2, "report_type": "1"}, result, "cashflow_statement_request_failed"),
        )
        statement_payloads = [("income", income), ("cashflow", cashflow)]
    else:
        payload = await _read(path, params, result)
    row = _latest([r for r in _rows(payload) if _matches(r, subject)], "end_date")
    if not row:
        result["missing"].append("financial_indicator")
    period = _date(row.get("end_date"))
    disclosed_at = _date(_first(row, "f_ann_date", "ann_date", "notice_date"))
    result["as_of"] = disclosed_at or period
    if not period:
        result["missing"].append("financial_report_period")
        result["limitations"].append("财务指标缺少报告期，不能进行跨期比较。")
    if not disclosed_at:
        result["missing"].append("financial_disclosure_date")
        result["limitations"].append("报告披露日期未知；报告期不代表披露时间。")
    if market == "CN":
        fields = {"roe": "roe", "roa": "roa", "gross_margin": "grossprofit_margin", "net_margin": "netprofit_margin",
                  "debt_to_assets": "debt_to_assets", "revenue_growth_yoy": "tr_yoy", "net_profit_growth_yoy": "netprofit_yoy"}
    elif market == "HK":
        fields = {"revenue_growth_yoy": "operate_income_yoy", "net_profit_growth_yoy": "holder_profit_yoy",
                  "gross_margin": "gross_profit_ratio"}
    else:
        fields = {"revenue_growth_yoy": "operate_income_yoy", "net_profit_growth_yoy": "parent_holder_netprofit_yoy",
                  "gross_margin": "gross_profit_ratio", "net_margin": "net_profit_ratio", "roe": "roe_avg", "roa": "roa"}
    for key, field in fields.items():
        _add(result, key, row.get(field), "percent", period=period)
    # Trading currency is not necessarily the financial reporting currency.
    reporting_currency = "CNY" if market == "CN" else _text(row.get("currency")).upper()
    if reporting_currency:
        _add(result, "eps", _first(row, "eps", "basic_eps"), "currency/share", period=period, currency=reporting_currency)
    elif _first(row, "eps", "basic_eps") is not None:
        result["missing"].append("eps_reporting_currency")
        result["limitations"].append("每股收益的报表币种未核验，未套用交易币种。")
    for kind, statement_payload in statement_payloads:
        _statement_facts(result, subject, kind, statement_payload)
    return _finish(result)


def _statement_facts(result: dict, subject: dict, kind: str, payload: Any) -> None:
    """Two disclosed cumulative consolidated periods, not fabricated YoY."""
    rows = [row for row in _rows(payload) if _matches(row, subject)
            and _text(row.get("report_type")) in {"1", "4", "5"} and _date(row.get("end_date"))]
    by_period = {}
    for row in rows:
        period = _date(row["end_date"])
        previous = by_period.get(period)
        if previous is None or _text(_first(row, "f_ann_date", "ann_date")) > _text(_first(previous, "f_ann_date", "ann_date")):
            by_period[period] = row
    rows = [by_period[period] for period in sorted(by_period, reverse=True)[:2]]
    fields = {"revenue": ("revenue", "total_revenue"), "net_profit": ("n_income",),
              "net_profit_attributable": ("n_income_attr_p",)} if kind == "income" else {"operating_cashflow": ("n_cashflow_act",)}
    if not rows:
        result["missing"].append(f"{kind}_consolidated_statements")
        return
    for index, row in enumerate(rows):
        period = _date(row["end_date"])
        disclosed_at = _date(_first(row, "f_ann_date", "ann_date"))
        as_of = disclosed_at or period
        if not disclosed_at:
            result["missing"].append(f"{kind}_disclosure_date")
        values = {key: _number(_first(row, *aliases)) for key, aliases in fields.items()}
        result["items"].append({"kind": f"{kind}_statement", "period": period, "as_of": as_of,
                                "currency": "CNY", "unit": "currency", "basis": "cumulative_consolidated",
                                "comparison": "reported_periods_not_yoy", "values": values})
        if index == 0:
            for key, value in values.items():
                _add(result, key, value, "currency", currency="CNY", period=period, as_of=as_of)
        if as_of and (not result["as_of"] or as_of > result["as_of"]):
            result["as_of"] = as_of
    result["limitations"].append("收入、利润和经营现金流为已披露的累计合并报表；相邻报告期仅作列示，同比使用财务指标中披露的同比口径。")


async def _valuation(subject: dict) -> dict:
    result = _base()
    if subject["market"] == "CN":
        payload, forecast = await asyncio.gather(
            _optional_read("/api/v1/tushare/stock/daily-basic", {"ts_code": subject["symbol"], "limit": 1}, result, "daily_valuation_request_failed"),
            _optional_read("/api/v1/aspd/eps-forecast", {"code": _code(subject)}, result, "eps_forecast_request_failed"),
        )
        row = _latest([r for r in _rows(payload) if _matches(r, subject)], "trade_date")
        result["as_of"] = _date(row.get("trade_date"))
        if not row:
            result["missing"].append("daily_valuation")
        for key, field, unit, period, scale in [
            ("pe_ttm", "pe_ttm", "multiple", "TTM", 1), ("pb", "pb", "multiple", None, 1),
            ("ps_ttm", "ps_ttm", "multiple", "TTM", 1), ("dividend_yield_ttm", "dv_ttm", "percent", "TTM", 1),
            ("market_cap", "total_mv", "currency", None, 10000), ("circulating_market_cap", "circ_mv", "currency", None, 10000),
            ("turnover_rate", "turnover_rate", "percent", result["as_of"], 1),
        ]:
            _add(result, key, row.get(field), unit, period=period, scale=scale,
                 currency="CNY" if unit == "currency" else None)
        if row and not result["as_of"]:
            result["missing"].append("valuation_observation_time")
        await _forecast_facts(result, subject, forecast)
    else:
        payload = await _read("/api/v1/web/quote", {"symbol": _code(subject), "market": subject["market"]}, result)
        if not isinstance(payload, dict) or not _matches(payload, subject):
            result["missing"].append("valuation_identity_mismatch")
            return result
        row = payload
        epoch = _number(row.get("quote_time_epoch"))
        if epoch is not None:
            try:
                result["as_of"] = datetime.fromtimestamp(epoch, timezone.utc).isoformat()
            except (OverflowError, ValueError, OSError):
                pass
        result["as_of"] = result["as_of"] or _time(_first(row, "time", "timestamp", "trade_date"))
        for key, field, period in [("pe_ttm", "trailing_pe", "TTM"), ("pb", "price_to_book", None),
                                   ("forward_pe", "forward_pe", None)]:
            _add(result, key, row.get(field), "multiple", period=period)
        if _number(row.get("forward_pe")) is not None:
            result["missing"].append("forward_pe_fiscal_year")
            result["limitations"].append("前瞻市盈率未标明预测财年，不能等同于下一财年市盈率。")
        currency = _text(row.get("currency")).upper()
        if currency and (not subject.get("currency") or currency == subject["currency"]):
            _add(result, "market_cap", row.get("market_cap"), "currency", currency=currency)
        elif row.get("market_cap") is not None:
            result["missing"].append("market_cap_currency_unverified")
        if row.get("_stale"):
            result["missing"].append("valuation_stale")
            result["limitations"].append("估值使用过期缓存，尚未成功刷新。")
        if not result["as_of"]:
            result["missing"].append("valuation_observation_time")
            result["limitations"].append("估值观察时间未知，不能据此声称当前估值。")
    return _finish(result)


async def _forecast_facts(result: dict, subject: dict, payload: Any) -> None:
    if not isinstance(payload, dict) or (payload.get("code") is not None and _text(payload["code"]) != _code(subject)):
        result["missing"].append("forecast_identity_unverified")
        return
    rows = _rows(payload, "records")
    forecasts = []
    for row in rows:
        year, eps, institutions = _number(row.get("year")), _number(row.get("eps_avg")), _number(row.get("n_institutions"))
        # The existing HTML adapter substitutes zero on parser failures. Zero
        # EPS/zero coverage therefore cannot be promoted to a factual forecast.
        if (year is None or not year.is_integer() or not 2000 <= year <= 2100
                or eps is None or eps == 0 or institutions is None or institutions <= 0 or not institutions.is_integer()):
            continue
        forecasts.append((int(year), eps, int(institutions), row))
    if not forecasts:
        result["missing"].append("consensus_eps_forecast")
        return
    # Never rename the third listed forecast year as "next year".
    by_year: dict[int, list] = {}
    for value in forecasts:
        by_year.setdefault(value[0], []).append(value)
    eligible = []
    for year in sorted(by_year)[:3]:
        group = by_year[year]
        if len({(item[1], item[2]) for item in group}) != 1:
            result["missing"].append("forecast_year_conflict")
            continue
        year, eps, institutions, row = group[0]
        as_of = _time(row.get("as_of") or payload.get("as_of"))
        result["items"].append({"kind": "consensus_eps", "forecast_year": year, "eps": eps,
                                "unit": "currency/share", "currency": "CNY", "n_institutions": institutions,
                                "as_of": as_of, "low_coverage": institutions < 3})
        _add(result, f"consensus_eps_{year}", eps, "currency/share", period=f"FY{year}", as_of=as_of, currency="CNY")
        # An unknown EPS observation time must remain unknown even if valuation
        # has a valid trading date. It is not the price's observation time.
        result["metrics"][-1]["as_of"] = as_of
        if as_of and eps > 0:
            eligible.append((year, eps, as_of))
        else:
            result["missing"].append("forecast_observation_time" if not as_of else f"forward_pe_nonpositive_eps_{year}")
        if institutions < 3:
            result["limitations"].append(f"FY{year} 一致预期机构覆盖少于 3 家，参考价值有限。")
    if "forecast_observation_time" in result["missing"]:
        result["limitations"].append("一致预期未提供更新时间；预测财年已保留，未以行情时间替代预测时间，也未强行计算前瞻市盈率。")
    if not eligible:
        return
    try:
        # Identical atomic params share the loader. Failure of this optional
        # derived-price input must never discard daily valuation or EPS facts.
        quote = await asyncio.wait_for(_quote(subject), DERIVED_QUOTE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        result["missing"].append("forward_pe_quote_timeout")
        result["limitations"].append("前瞻估值所需报价超过单独采集预算，已返回的估值与一致预期仍保留。")
        return
    except Exception:
        result["missing"].append("forward_pe_quote_request_failed")
        result["limitations"].append("前瞻估值所需报价暂不可用，已返回的估值与一致预期仍保留。")
        return
    result["evidence"].extend(quote.get("evidence", []))
    price = next((metric for metric in quote.get("metrics", []) if metric["key"] == "price"), None)
    if not price or not price.get("as_of") or price.get("currency") != "CNY" or price["value"] <= 0:
        result["missing"].append("forward_pe_price_or_time_unverified")
        return
    price_day = _date(price["as_of"])
    for year, eps, forecast_time in eligible:
        forecast_day = _date(forecast_time)
        if not price_day or not forecast_day or forecast_day > price_day or year < int(price_day[:4]):
            result["missing"].append(f"forward_pe_time_incompatible_{year}")
            continue
        if forecast_day == price_day:
            if len(forecast_time) <= 10 or len(price["as_of"]) <= 10:
                result["missing"].append(f"forward_pe_time_precision_unverified_{year}")
                continue
            forecast_at = datetime.fromisoformat(forecast_time)
            price_at = datetime.fromisoformat(price["as_of"])
            local_tz = timezone(timedelta(hours=8))
            if forecast_at.tzinfo is None:
                forecast_at = forecast_at.replace(tzinfo=local_tz)
            if price_at.tzinfo is None:
                price_at = price_at.replace(tzinfo=local_tz)
            if forecast_at > price_at:
                result["missing"].append(f"forward_pe_time_incompatible_{year}")
                continue
        previous_count = len(result["metrics"])
        _add(result, f"forward_pe_{year}", price["value"] / eps, "multiple", period=f"FY{year}", as_of=price["as_of"])
        if len(result["metrics"]) > previous_count:
            result["metrics"][-1]["basis"] = {"formula": "price / consensus_eps", "price_as_of": price["as_of"], "forecast_as_of": forecast_time}
            if not result["as_of"] or price["as_of"] > result["as_of"]:
                result["as_of"] = price["as_of"]


async def _events(subject: dict) -> dict:
    result = _base()
    payload = await _read("/api/v1/aspd/announcements", {"code": _code(subject), "page_size": 10, "page_num": 1}, result)
    rows = _rows(payload, "records")
    result["items"] = [{"kind": "announcement", "title": _text(row.get("title"))[:500],
                        "date": _date(row.get("date")), "url": row.get("url")}
                       for row in rows[:10] if _text(row.get("title"))]
    result["as_of"] = max((item["date"] for item in result["items"] if item["date"]), default=None)
    result["limitations"].append("仅返回最近一页最多 10 条公告，空页不代表没有重大事件。")
    if not result["items"]:
        result["missing"].append("recent_announcements")
    elif any(not item["date"] for item in result["items"]):
        result["missing"].append("announcement_dates")
    return _finish(result)


async def _ownership(subject: dict) -> dict:
    result = _base()
    payload = await _read("/api/v1/tushare/fina/holdernumber", {"ts_code": subject["symbol"], "limit": 2}, result)
    counts = [row for row in _rows(payload) if _matches(row, subject) and _date(row.get("end_date"))]
    counts.sort(key=lambda row: (_text(row.get("end_date")), _text(row.get("ann_date"))), reverse=True)
    if not counts:
        result["missing"].append("shareholder_count")
        return result
    latest = counts[0]
    period = _date(latest.get("end_date"))
    disclosed_at = _date(latest.get("ann_date"))
    result["as_of"] = disclosed_at or period
    if not disclosed_at:
        result["missing"].append("holder_disclosure_date")
    _add(result, "shareholder_count", _first(latest, "holder_num", "holder_number"), "holder", period=period)
    result["items"] = [{"kind": "shareholder_count", "period": _date(row.get("end_date")),
                        "as_of": _date(row.get("ann_date")), "value": _number(_first(row, "holder_num", "holder_number")),
                        "unit": "holder"} for row in counts[:2]]
    result["limitations"].append("股东户数为报告期数据，非日频；不等同于机构持仓或十大股东明细。")
    return _finish(result)


async def _technicals(subject: dict) -> dict:
    result = _base()
    payload = await _read("/api/v1/tushare/stock/quote/factor-pro", {"ts_code": subject["symbol"], "limit": 1}, result)
    row = _latest([r for r in _rows(payload) if _matches(r, subject)], "trade_date")
    result["as_of"] = _date(row.get("trade_date"))
    if not row:
        result["missing"].append("technical_factors")
        return result
    if not result["as_of"]:
        result["missing"].append("technical_observation_time")
    for key, field, unit in [("rsi_6", "rsi_qfq_6", "index"), ("rsi_12", "rsi_qfq_12", "index"),
                             ("rsi_24", "rsi_qfq_24", "index"), ("kdj_k", "kdj_k_qfq", "index"),
                             ("kdj_d", "kdj_d_qfq", "index"), ("kdj_j", "kdj_qfq", "index"),
                             ("macd_dif", "macd_dif_qfq", "currency"), ("macd_dea", "macd_dea_qfq", "currency")]:
        _add(result, key, row.get(field), unit, period=result["as_of"], currency="CNY" if unit == "currency" else None)
    result["basis"] = "forward_adjusted"
    result["limitations"].append("技术指标采用前复权日线口径，仅反映历史价格，不构成买卖信号。")
    return _finish(result)


_UNSAFE_SPECIALTY_WARNINGS = {"cache_expired", "snapshot_date_mismatch", "stock_name_conflict",
                              "last_attempt_failed_using_snapshot", "tag_schema_changed", "field_contract_unverified"}
_SAFE_SPECIALTY_KEYS = {"price", "change_pct", "turnover", "main_net_amount", "pb", "pe_static", "pe_dynamic", "pe_ttm",
                        "foreign_holding_shares", "days_since_new_high"}


async def _specialty(subject: dict) -> dict:
    result = _base()
    payload = await _read("/api/v1/kaipanla/stock-deep-analysis", {"symbol": _code(subject), "limit": 10}, result)
    if not isinstance(payload, dict):
        result["missing"].append("specialty_payload")
        return result
    day = _date(payload.get("data_date"))
    stock = payload.get("stock") or {}
    if _text(stock.get("symbol")) != _code(subject) or not day:
        result["missing"].append("specialty_identity_or_date_unverified")
        result["analysis_ready"] = False
        return result
    result["as_of"] = day
    result["analysis_ready"] = payload.get("ready") is True
    result["coverage"] = {"status": (payload.get("completeness") or {}).get("status"),
                          "missing_sections": (payload.get("completeness") or {}).get("missing_sections", [])}
    if not result["analysis_ready"]:
        result["missing"].append(payload.get("reason_code") or "specialty_coverage_incomplete")
        result["limitations"].append("特色数据覆盖不完整；已验证的单项事实可参考，不能形成完整个股深度分析结论，未命中不代表不存在。")
    global_warnings = set(payload.get("warnings") or [])
    if "stock_name_conflict" in global_warnings:
        result["missing"].append("specialty_stock_name_conflict")
        return result
    seen = set()
    for section in payload.get("sections") or []:
        if not isinstance(section, dict):
            continue
        for evidence in section.get("evidence") or []:
            if not isinstance(evidence, dict) or _date(evidence.get("data_date")) != day or not evidence.get("evidence_ids"):
                continue
            warnings = set(evidence.get("warnings") or []) | (set(section.get("warnings") or []) & _UNSAFE_SPECIALTY_WARNINGS)
            if warnings & _UNSAFE_SPECIALTY_WARNINGS:
                continue
            dataset, scope = evidence.get("dataset"), _text(evidence.get("scope"))
            if dataset in {"auction", "stock_profile"} and scope != _code(subject):
                continue
            if dataset == "auction":
                auction = evidence.get("auction") or {}
                first, last = _text(auction.get("first_label")), _text(auction.get("last_label"))
                if not all(re.fullmatch(r"09:(?:1[5-9]|2[0-5])", label) for label in (first, last)):
                    continue
                period = f"{day} {first}–{last} +08:00"
                observed_at = f"{day}T{last}:00+08:00"
                for key, value in [("auction_min_price", auction.get("min_price")), ("auction_max_price", auction.get("max_price"))]:
                    if _number(value) is not None:
                        _add(result, key, value, "currency", currency="CNY", period=period, as_of=observed_at)
                result["limitations"].append("竞价数据为指定竞价时窗的历史观察，重复分钟标签不合成为分钟线，不代表当前报价。")
            metrics = evidence.get("metrics") or {}
            for field in evidence.get("field_schema") or []:
                if not isinstance(field, dict):
                    continue
                key = field.get("key")
                if (evidence.get("semantic_status") not in {"partial", "verified"}
                        or key not in _SAFE_SPECIALTY_KEYS or field.get("unit_status") != "verified" or not field.get("unit")):
                    continue
                value = _number(metrics.get(key))
                if value is None:
                    continue
                period = field.get("report_period")
                if isinstance(period, dict) and period.get("year") is None:
                    continue
                # These are independently labelled observed fields; unverified
                # neighbouring columns never inherit this field's semantics.
                identity = (key, value, day, str(period))
                if identity in seen:
                    continue
                seen.add(identity)
                _add(result, f"specialty_{key}", value, "currency" if field["unit"] == "CNY" else field["unit"],
                     period=period or ("TTM" if key == "pe_ttm" else day),
                     currency="CNY" if field["unit"] == "CNY" else None)
            theme = evidence.get("theme_text")
            if isinstance(theme, str) and theme.strip() and len(result["items"]) < 10:
                item = {"kind": "observed_theme", "text": theme.strip()[:1000], "as_of": day}
                if item not in result["items"]:
                    result["items"].append(item)
    if not result["metrics"] and not result["items"]:
        result["missing"].append("verified_specialty_facts")
    return _finish(result, force_partial=not result["analysis_ready"])


async def load_module(subject: dict, name: str) -> dict:
    """Fetch only the selected module. Unsupported markets never fan out."""
    if name not in _MODULES:
        return {**_base("unsupported"), "missing": ["unknown_module"]}
    market = subject.get("market")
    if (subject.get("asset_type") != "stock" or market not in {"CN", "HK", "US"}
            or not subject.get("symbol") or (market == "CN" and subject.get("exchange") not in _CN_VENUES)):
        return {**_base("unsupported"), "missing": ["unsupported_subject"]}
    if market != "CN" and name in {"events", "ownership", "technicals", "specialty"}:
        return {**_base("unsupported"), "missing": [f"{name}_not_supported_for_{market.lower()}"]}
    loader = {"quote": _quote, "fundamentals": _fundamentals, "valuation": _valuation, "events": _events,
              "ownership": _ownership, "technicals": _technicals, "specialty": _specialty}[name]
    try:
        return await loader(subject)
    except Exception:
        # Never expose upstream exception text, URLs with credentials, or tokens.
        return {**_base("error"), "missing": ["atomic_request_failed"],
                "limitations": ["该数据模块暂不可用，未以零值或模拟数据替代。"]}
