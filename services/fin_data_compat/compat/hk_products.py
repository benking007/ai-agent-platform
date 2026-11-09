"""HK equity and Southbound (港股通) surface: compat pass-through to fin-data /api/v1/tushare/hk/*."""
from __future__ import annotations

from datetime import date
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import APIError


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _normalize_hk_code(value: str) -> str:
    code = value.strip().upper()
    if re.fullmatch(r"[0-9]{5}", code):
        return f"{code}.HK"
    if re.fullmatch(r"[0-9]{5}\.HK", code):
        return code
    raise ValueError("tsCode must be a 5-digit HK ticker such as 00700 or 00700.HK")


class HkCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tsCode: str = Field(min_length=5, max_length=16)
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @field_validator("tsCode")
    @classmethod
    def _code(cls, value: str) -> str:
        return _normalize_hk_code(value)


class HkWindowRequest(HkCodeRequest):
    beginDate: date
    endDate: date

    @model_validator(mode="after")
    def _order(self):
        if self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class HkTradeCalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    beginDate: date
    endDate: date
    isOpen: str | None = Field(default=None, pattern="^[01]$")
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=2000, ge=1, le=20000)

    @model_validator(mode="after")
    def _order(self):
        if self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class HkMinsRequest(HkCodeRequest):
    freq: Literal["1min", "5min", "15min", "30min", "60min"] = "5min"
    beginTime: str | None = Field(default=None, max_length=32)
    endTime: str | None = Field(default=None, max_length=32)


class HkFinaIndicatorRequest(HkCodeRequest):
    period: str | None = Field(default=None, max_length=16)
    reportType: str | None = Field(default=None, max_length=16)
    beginDate: date | None = None
    endDate: date | None = None

    @model_validator(mode="after")
    def _order(self):
        if self.beginDate is not None and self.endDate is not None and self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class HkGgtTop10Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tsCode: str | None = Field(default=None, max_length=16)
    tradeDate: date | None = None
    beginDate: date | None = None
    endDate: date | None = None
    marketType: Literal["2", "4"] | None = None
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @field_validator("tsCode")
    @classmethod
    def _code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_hk_code(value)

    @model_validator(mode="after")
    def _check(self):
        if self.tsCode is None and self.tradeDate is None:
            raise ValueError("Provide at least one of tsCode or tradeDate")
        if self.beginDate is not None and self.endDate is not None and self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class HkGgtDailyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tradeDate: date | None = None
    beginDate: date | None = None
    endDate: date | None = None
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @model_validator(mode="after")
    def _check(self):
        if self.tradeDate is None and self.beginDate is None and self.endDate is None:
            raise ValueError("Provide at least one of tradeDate, beginDate, or endDate")
        if self.beginDate is not None and self.endDate is not None and self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class HkGgtMonthlyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    month: str | None = Field(default=None, pattern=r"^\d{6}$")
    startMonth: str | None = Field(default=None, pattern=r"^\d{6}$")
    endMonth: str | None = Field(default=None, pattern=r"^\d{6}$")
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @model_validator(mode="after")
    def _check(self):
        if self.month is None and self.startMonth is None and self.endMonth is None:
            raise ValueError("Provide at least one of month, startMonth, or endMonth")
        if self.startMonth and self.endMonth and self.startMonth > self.endMonth:
            raise ValueError("startMonth must not exceed endMonth")
        return self


class HkTradeCalRow(Row):
    calDate: str
    isOpen: int | None = None
    pretradeDate: str | None = None


class HkDailyRow(Row):
    tsCode: str
    tradeDate: str
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    preClose: float | None = None
    change: float | None = None
    pctChg: float | None = None
    vol: float | None = None
    amount: float | None = None


class HkAdjFactorRow(Row):
    tsCode: str
    tradeDate: str
    adjFactor: float | None = None


class HkMinsRow(Row):
    tsCode: str
    tradeTime: str
    freq: str | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    vol: float | None = None
    amount: float | None = None


class HkRealtimeRow(Row):
    tsCode: str
    name: str | None = None
    tradeDate: str | None = None
    tradeTime: str | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    preClose: float | None = None
    vol: float | None = None
    amount: float | None = None


class HkFinaIndicatorRow(Row):
    model_config = ConfigDict(extra="allow")
    tsCode: str
    endDate: str | None = None
    name: str | None = None
    reportType: str | None = None
    stdReportDate: str | None = None
    operateIncome: float | None = None
    operateIncomeYoy: float | None = None
    operateIncomeQoq: float | None = None
    grossProfit: float | None = None
    grossProfitYoy: float | None = None
    grossProfitRatio: float | None = None
    holderProfit: float | None = None
    holderProfitYoy: float | None = None
    basicEps: float | None = None
    dilutedEps: float | None = None
    epsTtm: float | None = None
    bps: float | None = None
    perOi: float | None = None
    perNetcashOperate: float | None = None
    roe: float | None = None
    roa: float | None = None


class HkGgtTop10Row(Row):
    tsCode: str
    tradeDate: str
    name: str | None = None
    close: float | None = None
    pChange: float | None = None
    rank: int | None = None
    marketType: str | None = None
    amount: float | None = None
    netAmount: float | None = None
    shAmount: float | None = None
    shNetAmount: float | None = None
    shBuy: float | None = None
    shSell: float | None = None
    szAmount: float | None = None
    szNetAmount: float | None = None
    szBuy: float | None = None
    szSell: float | None = None


class HkGgtDailyRow(Row):
    tradeDate: str
    buyAmount: float | None = None
    buyVolume: float | None = None
    sellAmount: float | None = None
    sellVolume: float | None = None
    netAmount: float | None = None
    netVolume: float | None = None
    totalAmount: float | None = None
    totalVolume: float | None = None


class HkGgtMonthlyRow(Row):
    month: str
    dayBuyAmt: float | None = None
    dayBuyVol: float | None = None
    daySellAmt: float | None = None
    daySellVol: float | None = None
    totalBuyAmt: float | None = None
    totalBuyVol: float | None = None
    totalSellAmt: float | None = None
    totalSellVol: float | None = None
    totalAmount: float | None = None
    buyAmount: float | None = None
    sellAmount: float | None = None
    netAmount: float | None = None


NOTE = "直连 fin-data /api/v1/tushare/hk 与本地权威表（market_daily_kline / fundamental_fina_indicator / flow_hsgt_flow）；支持 00700 或 00700.HK。"

OPERATIONS = [
    dict(id="list_hk_trade_cal", name="港股交易日历", path="/hk-stock/trade-cal",
         upstream="findata", source_path="/api/v1/tushare/hk/trade-cal", mapper="hk_trade_cal",
         request=HkTradeCalRequest, row=HkTradeCalRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 hk_tradecal。"),
    dict(id="list_hk_unadjusted_quotes", name="港股未复权日行情", path="/hk-stock/unadjusted-quotes",
         upstream="findata", source_path="/api/v1/tushare/hk/quote/daily", mapper="hk_daily_raw",
         request=HkWindowRequest, row=HkDailyRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 hk_daily。"),
    dict(id="list_hk_adjustment_factors", name="港股复权因子", path="/hk-stock/adjustment-factors",
         upstream="findata", source_path="/api/v1/tushare/hk/quote/adj-factor", mapper="hk_adj_factor",
         request=HkWindowRequest, row=HkAdjFactorRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 hk_adjfactor。"),
    dict(id="list_hk_minute_quotes", name="港股分钟行情", path="/hk-stock/minute-quotes",
         upstream="findata", source_path="/api/v1/tushare/hk/quote/mins", mapper="hk_mins",
         request=HkMinsRequest, row=HkMinsRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 hk_mins。"),
    dict(id="list_hk_realtime_quotes", name="港股实时日K", path="/hk-stock/realtime-quotes",
         upstream="findata", source_path="/api/v1/tushare/hk/quote/realtime", mapper="hk_realtime",
         request=HkCodeRequest, row=HkRealtimeRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 rt_hk_k。"),
    dict(id="list_hk_financial_indicators", name="港股财务指标", path="/hk-stock/financial-indicators",
         upstream="findata", source_path="/api/v1/tushare/hk/fina/indicator", mapper="hk_fina_indicator",
         request=HkFinaIndicatorRequest, row=HkFinaIndicatorRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 hk_fina_indicator。"),
    dict(id="list_hk_ggt_top10", name="港股通十大成交股", path="/hk-stock/ggt-top10",
         upstream="findata", source_path="/api/v1/tushare/hk/ggt/top10", mapper="hk_ggt_top10",
         request=HkGgtTop10Request, row=HkGgtTop10Row, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 ggt_top10。"),
    dict(id="list_hk_ggt_daily", name="港股通每日成交统计", path="/hk-stock/ggt-daily",
         upstream="findata", source_path="/api/v1/tushare/hk/ggt/daily", mapper="hk_ggt_daily",
         request=HkGgtDailyRequest, row=HkGgtDailyRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 ggt_daily。"),
    dict(id="list_hk_ggt_monthly", name="港股通每月成交统计", path="/hk-stock/ggt-monthly",
         upstream="findata", source_path="/api/v1/tushare/hk/ggt/monthly", mapper="hk_ggt_monthly",
         request=HkGgtMonthlyRequest, row=HkGgtMonthlyRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 ggt_monthly。"),
]

_MAPPERS = {item["mapper"] for item in OPERATIONS}
OVERRIDES = {}


def _ymd(value: str | date) -> str:
    if isinstance(value, date):
        return value.strftime("%Y%m%d")
    return date.fromisoformat(str(value)[:10]).strftime("%Y%m%d")


def _day(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return raw[:10]


def source_params(op, request):
    if op.mapper not in _MAPPERS:
        return None
    values = request.model_dump(mode="json", exclude_none=True)
    page = int(values.get("pageNum", 1))
    size = int(values.get("pageSize", 100))
    max_limit = 20000 if op.mapper == "hk_trade_cal" else 5000 if op.mapper == "hk_fina_indicator" else 6000
    params: dict[str, Any] = {"limit": min(max_limit, max(size, page * size))}
    if "tsCode" in values:
        params["ts_code"] = values["tsCode"]
    if "tradeDate" in values:
        params["trade_date"] = _ymd(values["tradeDate"])
    if "beginDate" in values:
        params["start_date"] = _ymd(values["beginDate"])
    if "endDate" in values:
        params["end_date"] = _ymd(values["endDate"])
    if "beginTime" in values:
        params["start_date"] = values["beginTime"]
    if "endTime" in values:
        params["end_date"] = values["endTime"]
    if "freq" in values:
        params["freq"] = values["freq"]
    if "isOpen" in values:
        params["is_open"] = values["isOpen"]
    if "period" in values:
        params["period"] = values["period"]
    if "reportType" in values:
        params["report_type"] = values["reportType"]
    if "marketType" in values:
        params["market_type"] = values["marketType"]
    if "month" in values:
        params["month"] = values["month"]
    if "startMonth" in values:
        params["start_month"] = values["startMonth"]
    if "endMonth" in values:
        params["end_month"] = values["endMonth"]
    return params


def project(mapper, row):
    if mapper not in _MAPPERS:
        return None
    code = str(row.get("ts_code") or row.get("code") or row.get("symbol") or "")
    if mapper == "hk_trade_cal":
        return {
            "calDate": _day(row.get("cal_date") or row.get("trade_date")),
            "isOpen": int(row["is_open"]) if row.get("is_open") is not None else None,
            "pretradeDate": _day(row.get("pretrade_date")),
        }
    if mapper == "hk_daily_raw":
        pct = row.get("pct_chg")
        if pct is None:
            pct = row.get("pct_change")
        return {
            "tsCode": code,
            "tradeDate": _day(row.get("trade_date")),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "preClose": row.get("pre_close"),
            "change": row.get("change"),
            "pctChg": pct,
            "vol": row.get("vol"),
            "amount": row.get("amount"),
        }
    if mapper == "hk_adj_factor":
        factor = row.get("adj_factor")
        if factor is None:
            factor = row.get("cum_adjfactor")
        return {
            "tsCode": code,
            "tradeDate": _day(row.get("trade_date")),
            "adjFactor": factor,
        }
    if mapper == "hk_mins":
        return {
            "tsCode": code,
            "tradeTime": str(row.get("trade_time") or row.get("trade_date") or ""),
            "freq": row.get("freq"),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "vol": row.get("vol"),
            "amount": row.get("amount"),
        }
    if mapper == "hk_realtime":
        return {
            "tsCode": code,
            "name": row.get("name"),
            "tradeDate": _day(row.get("trade_date")),
            "tradeTime": row.get("trade_time"),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "preClose": row.get("pre_close"),
            "vol": row.get("vol"),
            "amount": row.get("amount"),
        }
    if mapper == "hk_fina_indicator":
        return {
            "tsCode": code,
            "endDate": _day(row.get("end_date") or row.get("period")),
            "name": row.get("name"),
            "reportType": row.get("report_type"),
            "stdReportDate": _day(row.get("std_report_date")),
            "operateIncome": row.get("operate_income"),
            "operateIncomeYoy": row.get("operate_income_yoy"),
            "operateIncomeQoq": row.get("operate_income_qoq"),
            "grossProfit": row.get("gross_profit"),
            "grossProfitYoy": row.get("gross_profit_yoy"),
            "grossProfitRatio": row.get("gross_profit_ratio") if row.get("gross_profit_ratio") is not None else row.get("grossprofit_margin"),
            "holderProfit": row.get("holder_profit"),
            "holderProfitYoy": row.get("holder_profit_yoy") if row.get("holder_profit_yoy") is not None else row.get("netprofit_yoy"),
            "basicEps": row.get("basic_eps"),
            "dilutedEps": row.get("diluted_eps"),
            "epsTtm": row.get("eps_ttm"),
            "bps": row.get("bps"),
            "perOi": row.get("per_oi"),
            "perNetcashOperate": row.get("per_netcash_operate") if row.get("per_netcash_operate") is not None else row.get("ocfps"),
            "roe": row.get("roe") if row.get("roe") is not None else row.get("roe_avg"),
            "roa": row.get("roa"),
        }
    if mapper == "hk_ggt_top10":
        return {
            "tsCode": code,
            "tradeDate": _day(row.get("trade_date")),
            "name": row.get("name"),
            "close": row.get("close"),
            "pChange": row.get("p_change") if row.get("p_change") is not None else row.get("close_pct"),
            "rank": int(row["rank"]) if row.get("rank") is not None else None,
            "marketType": str(row["market_type"]) if row.get("market_type") is not None else None,
            "amount": row.get("amount"),
            "netAmount": row.get("net_amount"),
            "shAmount": row.get("sh_amount"),
            "shNetAmount": row.get("sh_net_amount"),
            "shBuy": row.get("sh_buy"),
            "shSell": row.get("sh_sell"),
            "szAmount": row.get("sz_amount"),
            "szNetAmount": row.get("sz_net_amount"),
            "szBuy": row.get("sz_buy"),
            "szSell": row.get("sz_sell"),
        }
    if mapper == "hk_ggt_daily":
        return {
            "tradeDate": _day(row.get("trade_date")),
            "buyAmount": row.get("buy_amount"),
            "buyVolume": row.get("buy_volume"),
            "sellAmount": row.get("sell_amount"),
            "sellVolume": row.get("sell_volume"),
            "netAmount": row.get("net_amount"),
            "netVolume": row.get("net_volume"),
            "totalAmount": row.get("total_amount") if row.get("total_amount") is not None else row.get("amount"),
            "totalVolume": row.get("total_volume") if row.get("total_volume") is not None else row.get("volume"),
        }
    if mapper == "hk_ggt_monthly":
        return {
            "month": str(row.get("month") or ""),
            "dayBuyAmt": row.get("day_buy_amt"),
            "dayBuyVol": row.get("day_buy_vol"),
            "daySellAmt": row.get("day_sell_amt"),
            "daySellVol": row.get("day_sell_vol"),
            "totalBuyAmt": row.get("total_buy_amt") if row.get("total_buy_amt") is not None else row.get("buy_amount"),
            "totalBuyVol": row.get("total_buy_vol"),
            "totalSellAmt": row.get("total_sell_amt") if row.get("total_sell_amt") is not None else row.get("sell_amount"),
            "totalSellVol": row.get("total_sell_vol"),
            "totalAmount": row.get("total_amount"),
            "buyAmount": row.get("buy_amount"),
            "sellAmount": row.get("sell_amount"),
            "netAmount": row.get("net_amount"),
        }
    return None


def map_response(op, request, body):
    if op.mapper not in _MAPPERS:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise APIError(503, 50302, "数据服务返回不符合合同")
    items = body["items"]
    total = body.get("total")
    if type(total) is not int:
        total = body.get("count")
    if type(total) is not int or total < len(items):
        total = len(items)
    page = getattr(request, "pageNum", 1)
    size = getattr(request, "pageSize", 100)
    start = (page - 1) * size
    window = items[start:start + size]
    rows = []
    for row in window:
        if not isinstance(row, dict):
            raise APIError(503, 50302, "数据服务返回不符合合同")
        projected = project(op.mapper, row)
        if projected is None:
            raise APIError(503, 50302, "接口映射尚未就绪")
        rows.append(op.row.model_validate(projected).model_dump(mode="json", exclude_none=True))
    return {
        "code": 0,
        "message": "ok",
        "data": rows,
        "pageNum": page,
        "pageSize": size,
        "totalCount": total,
    }


def example_for(op):
    if op.mapper not in _MAPPERS:
        return None
    if op.mapper == "hk_trade_cal":
        return {"beginDate": "2026-01-02", "endDate": "2026-01-09", "pageNum": 1, "pageSize": 20}
    if op.mapper == "hk_mins":
        return {"tsCode": "00700.HK", "freq": "5min", "pageNum": 1, "pageSize": 20}
    if op.mapper == "hk_realtime":
        return {"tsCode": "00700.HK", "pageNum": 1, "pageSize": 20}
    if op.mapper == "hk_fina_indicator":
        return {"tsCode": "00700.HK", "pageNum": 1, "pageSize": 20}
    if op.mapper == "hk_ggt_top10":
        return {"tsCode": "00700.HK", "tradeDate": "2026-01-05", "pageNum": 1, "pageSize": 20}
    if op.mapper == "hk_ggt_daily":
        return {"beginDate": "2026-01-02", "endDate": "2026-01-09", "pageNum": 1, "pageSize": 20}
    if op.mapper == "hk_ggt_monthly":
        return {"month": "202601", "pageNum": 1, "pageSize": 20}
    return {"tsCode": "00700.HK", "beginDate": "2026-01-02", "endDate": "2026-01-09", "pageNum": 1, "pageSize": 20}


def _param(name, *, required, typ, description, example, default="—"):
    return {
        "name": name,
        "location": "query",
        "required": required,
        "type": typ,
        "description": description,
        "enum": "—",
        "default": default,
        "example": example,
    }


def _field(path, typ, description, example="—", required="未标注"):
    return {
        "path": path,
        "type": typ,
        "required": required,
        "description": description,
        "constraints": "—",
        "example": example,
    }


def _envelope_fields(row_fields):
    return [
        _field("$", "object", "响应根对象"),
        _field("code", "integer<int32>", "响应状态码", "0"),
        _field("message", "string", "响应消息", "ok"),
        _field("data", "object[]", "数据列表"),
        _field("data[]", "object", "单条记录"),
        *row_fields,
        _field("pageNum", "integer<int32>", "page number", "1"),
        _field("pageSize", "integer<int32>", "page size", "20"),
        _field("totalCount", "integer<int32>", "total count", "1"),
    ]


def _response_schema(row_fields=()):
    props = {}
    for field in row_fields:
        path = field.get("path", "")
        if path.startswith("data[]."):
            name = path[7:]
            raw_type = field.get("type", "string")
            typ = "integer" if raw_type.startswith("integer") else "number" if raw_type.startswith("number") else "string"
            props[name] = {"type": typ, "description": field.get("description", "")}
    return {
        "type": "object",
        "properties": {
            "code": {"type": "integer", "format": "int32", "description": "响应状态码"},
            "message": {"type": "string", "description": "响应消息"},
            "data": {"type": "array", "items": {"type": "object", "properties": props}, "description": "数据列表"},
            "pageNum": {"type": "integer", "format": "int32", "description": "page number"},
            "pageSize": {"type": "integer", "format": "int32", "description": "page size"},
            "totalCount": {"type": "integer", "format": "int32", "description": "total count"},
        },
    }


def _base_seed(*, number, op_id, title, path, category_path, description, parameters, request_schema, response_fields, request_example, response_example):
    return {
        "id": f"api-{number}",
        "number": number,
        "title": title,
        "category": "港股",
        "categoryPath": category_path,
        "method": "GET",
        "path": path,
        "operationId": op_id,
        "level": "L2(x2)",
        "entitlement": "资源包",
        "description": description,
        "requestBodyRequired": False,
        "sourceWarnings": ["compat 直连 fin-data tushare/hk 与本地权威表"],
        "parameters": parameters,
        "requestFields": [],
        "responseFields": response_fields,
        "requestSchema": request_schema,
        "responseSchema": _response_schema(response_fields),
        "requestExamples": [request_example],
        "responseExamples": [response_example],
    }


def _page_params(*, page_size_default="100", page_size_example="20"):
    return [
        _param("pageNum", required="否", typ="integer<int32>", description="页码。\n最小值:1;", example="1", default="1"),
        _param("pageSize", required="否", typ="integer<int32>", description=f"页长。\n最小值:1;\n默认:{page_size_default};", example=page_size_example, default=page_size_default),
    ]


REFERENCE_SEEDS = [
    _base_seed(
        number=310,
        op_id="list_hk_trade_cal",
        title="港股交易日历",
        path="/hk-stock/trade-cal",
        category_path=["港股", "基础数据"],
        description=NOTE + " 透传 hk_tradecal。按日期区间查询港股交易日历。",
        parameters=[
            _param("beginDate", required="是", typ="string", description="开始日期（yyyy-MM-dd）", example="2026-01-02"),
            _param("endDate", required="是", typ="string", description="结束日期（yyyy-MM-dd）", example="2026-01-10"),
            _param("isOpen", required="否", typ="string", description="是否交易日：1=开市，0=休市", example="1"),
            *_page_params(page_size_default="2000"),
        ],
        request_schema={
            "type": "object",
            "required": ["beginDate", "endDate"],
            "properties": {
                "beginDate": {"type": "string", "format": "date", "description": "开始日期"},
                "endDate": {"type": "string", "format": "date", "description": "结束日期"},
                "isOpen": {"type": "string", "description": "是否交易日"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 2000},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].calDate", "string", "日历日期（yyyy-MM-dd）", "2026-01-05"),
            _field("data[].isOpen", "integer<int32>", "是否开市：1=是，0=否", "1"),
            _field("data[].pretradeDate", "string", "上一交易日（yyyy-MM-dd）", "2026-01-02"),
        ]),
        request_example={"beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"calDate": "2026-01-05", "isOpen": 1}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=311,
        op_id="list_hk_unadjusted_quotes",
        title="港股未复权日行情",
        path="/hk-stock/unadjusted-quotes",
        category_path=["港股", "港股行情"],
        description=NOTE + " 透传 hk_daily。按代码与日期区间查询港股未复权日行情。",
        parameters=[
            _param("tsCode", required="是", typ="string", description="港股代码（如 00700.HK 或 00700）", example="00700.HK"),
            _param("beginDate", required="是", typ="string", description="开始日期（yyyy-MM-dd）", example="2026-01-02"),
            _param("endDate", required="是", typ="string", description="结束日期（yyyy-MM-dd）", example="2026-01-10"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "required": ["tsCode", "beginDate", "endDate"],
            "properties": {
                "tsCode": {"type": "string", "description": "港股代码"},
                "beginDate": {"type": "string", "format": "date"},
                "endDate": {"type": "string", "format": "date"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tsCode", "string", "港股代码", "00700.HK"),
            _field("data[].tradeDate", "string", "交易日期", "2026-01-05"),
            _field("data[].open", "number", "开盘价", "400"),
            _field("data[].high", "number", "最高价", "410"),
            _field("data[].low", "number", "最低价", "395"),
            _field("data[].close", "number", "收盘价", "405"),
            _field("data[].preClose", "number", "昨收价", "398"),
            _field("data[].change", "number", "涨跌额", "7"),
            _field("data[].pctChg", "number", "涨跌幅（%）", "1.76"),
            _field("data[].vol", "number", "成交量", "500000"),
            _field("data[].amount", "number", "成交额", "202500"),
        ]),
        request_example={"tsCode": "00700.HK", "beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tsCode": "00700.HK", "tradeDate": "2026-01-05", "close": 405}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=312,
        op_id="list_hk_adjustment_factors",
        title="港股复权因子",
        path="/hk-stock/adjustment-factors",
        category_path=["港股", "港股行情"],
        description=NOTE + " 透传 hk_adjfactor。按代码与日期区间查询港股复权因子。",
        parameters=[
            _param("tsCode", required="是", typ="string", description="港股代码（如 00700.HK 或 00700）", example="00700.HK"),
            _param("beginDate", required="是", typ="string", description="开始日期（yyyy-MM-dd）", example="2026-01-02"),
            _param("endDate", required="是", typ="string", description="结束日期（yyyy-MM-dd）", example="2026-01-10"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "required": ["tsCode", "beginDate", "endDate"],
            "properties": {
                "tsCode": {"type": "string", "description": "港股代码"},
                "beginDate": {"type": "string", "format": "date"},
                "endDate": {"type": "string", "format": "date"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tsCode", "string", "港股代码", "00700.HK"),
            _field("data[].tradeDate", "string", "交易日期", "2026-01-05"),
            _field("data[].adjFactor", "number", "复权因子", "1.0"),
        ]),
        request_example={"tsCode": "00700.HK", "beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tsCode": "00700.HK", "tradeDate": "2026-01-05", "adjFactor": 1.0}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=313,
        op_id="list_hk_minute_quotes",
        title="港股分钟行情",
        path="/hk-stock/minute-quotes",
        category_path=["港股", "港股行情"],
        description=NOTE + " 透传 hk_mins。查询港股分钟 K 线行情。",
        parameters=[
            _param("tsCode", required="是", typ="string", description="港股代码（如 00700.HK）", example="00700.HK"),
            _param("freq", required="否", typ="string", description="分钟频度：1min/5min/15min/30min/60min", example="5min", default="5min"),
            _param("beginTime", required="否", typ="string", description="开始时间（yyyy-MM-dd HH:mm:ss）", example="2026-01-05 09:30:00"),
            _param("endTime", required="否", typ="string", description="结束时间（yyyy-MM-dd HH:mm:ss）", example="2026-01-05 16:00:00"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "required": ["tsCode"],
            "properties": {
                "tsCode": {"type": "string", "description": "港股代码"},
                "freq": {"type": "string", "default": "5min"},
                "beginTime": {"type": "string"},
                "endTime": {"type": "string"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tsCode", "string", "港股代码", "00700.HK"),
            _field("data[].tradeTime", "string", "交易时间", "2026-01-05 16:00:00"),
            _field("data[].freq", "string", "频度", "5min"),
            _field("data[].open", "number", "开盘价", "400"),
            _field("data[].high", "number", "最高价", "410"),
            _field("data[].low", "number", "最低价", "395"),
            _field("data[].close", "number", "收盘价", "405"),
            _field("data[].vol", "number", "成交量", "500000"),
            _field("data[].amount", "number", "成交额", "202500"),
        ]),
        request_example={"tsCode": "00700.HK", "freq": "5min", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tsCode": "00700.HK", "tradeTime": "2026-01-05 16:00:00", "freq": "5min", "close": 405}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=314,
        op_id="list_hk_realtime_quotes",
        title="港股实时日K",
        path="/hk-stock/realtime-quotes",
        category_path=["港股", "港股行情"],
        description=NOTE + " 透传 rt_hk_k。按港股代码查询最新实时日 K 行情。",
        parameters=[
            _param("tsCode", required="是", typ="string", description="港股代码（如 00700.HK）", example="00700.HK"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "required": ["tsCode"],
            "properties": {
                "tsCode": {"type": "string", "description": "港股代码"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tsCode", "string", "港股代码", "00700.HK"),
            _field("data[].name", "string", "证券简称", "腾讯控股"),
            _field("data[].tradeDate", "string", "交易日期", "2026-01-06"),
            _field("data[].tradeTime", "string", "交易时间", "16:00:00"),
            _field("data[].open", "number", "开盘价", "405"),
            _field("data[].high", "number", "最高价", "415"),
            _field("data[].low", "number", "最低价", "402"),
            _field("data[].close", "number", "当前/收盘价", "412"),
            _field("data[].preClose", "number", "昨收价", "405"),
            _field("data[].vol", "number", "成交量", "600000"),
            _field("data[].amount", "number", "成交额", "247200"),
        ]),
        request_example={"tsCode": "00700.HK", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tsCode": "00700.HK", "name": "腾讯控股", "tradeDate": "2026-01-06", "close": 412}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=315,
        op_id="list_hk_financial_indicators",
        title="港股财务指标",
        path="/hk-stock/financial-indicators",
        category_path=["港股", "财务数据"],
        description=NOTE + " 透传 hk_fina_indicator。按港股代码查询财务指标。",
        parameters=[
            _param("tsCode", required="是", typ="string", description="港股代码（如 00700.HK）", example="00700.HK"),
            _param("period", required="否", typ="string", description="报告期（如 20251231）", example="20251231"),
            _param("reportType", required="否", typ="string", description="报告期类型：Q1/Q2/Q3/Q4", example="Q4"),
            _param("beginDate", required="否", typ="string", description="开始日期（yyyy-MM-dd）", example="2025-01-01"),
            _param("endDate", required="否", typ="string", description="结束日期（yyyy-MM-dd）", example="2025-12-31"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "required": ["tsCode"],
            "properties": {
                "tsCode": {"type": "string", "description": "港股代码"},
                "period": {"type": "string"},
                "reportType": {"type": "string"},
                "beginDate": {"type": "string", "format": "date"},
                "endDate": {"type": "string", "format": "date"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tsCode", "string", "港股代码", "00700.HK"),
            _field("data[].endDate", "string", "报告期", "2025-12-31"),
            _field("data[].name", "string", "证券名称", "腾讯控股"),
            _field("data[].reportType", "string", "报告类型", "Q4"),
            _field("data[].stdReportDate", "string", "标准报告期"),
            _field("data[].operateIncome", "number", "营业收入"),
            _field("data[].operateIncomeYoy", "number", "营业收入同比"),
            _field("data[].operateIncomeQoq", "number", "营业收入环比"),
            _field("data[].grossProfit", "number", "毛利"),
            _field("data[].grossProfitYoy", "number", "毛利同比"),
            _field("data[].grossProfitRatio", "number", "毛利率"),
            _field("data[].holderProfit", "number", "股东应占溢利"),
            _field("data[].holderProfitYoy", "number", "股东应占溢利同比"),
            _field("data[].basicEps", "number", "基本每股盈利"),
            _field("data[].dilutedEps", "number", "摊薄每股盈利"),
            _field("data[].epsTtm", "number", "滚动每股盈利"),
            _field("data[].bps", "number", "每股净资产"),
            _field("data[].perOi", "number", "每股营业收入"),
            _field("data[].perNetcashOperate", "number", "每股经营现金流净额"),
            _field("data[].roe", "number", "净资产收益率"),
            _field("data[].roa", "number", "总资产收益率"),
        ]),
        request_example={"tsCode": "00700.HK", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tsCode": "00700.HK", "endDate": "2025-12-31", "basicEps": 19.5}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=316,
        op_id="list_hk_ggt_top10",
        title="港股通十大成交股",
        path="/hk-stock/ggt-top10",
        category_path=["港股", "港股通"],
        description=NOTE + " 透传 ggt_top10。查询港股通每日十大成交股（tsCode 与 tradeDate 至少传一个）。",
        parameters=[
            _param("tsCode", required="否", typ="string", description="港股代码（如 00700.HK，与 tradeDate 至少传一个）", example="00700.HK"),
            _param("tradeDate", required="否", typ="string", description="交易日期（yyyy-MM-dd，与 tsCode 至少传一个）", example="2026-01-05"),
            _param("beginDate", required="否", typ="string", description="开始日期（yyyy-MM-dd）", example="2026-01-01"),
            _param("endDate", required="否", typ="string", description="结束日期（yyyy-MM-dd）", example="2026-01-10"),
            _param("marketType", required="否", typ="string", description="市场类型：2=港股通(沪)，4=港股通(深)", example="2"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "properties": {
                "tsCode": {"type": "string"},
                "tradeDate": {"type": "string", "format": "date"},
                "beginDate": {"type": "string", "format": "date"},
                "endDate": {"type": "string", "format": "date"},
                "marketType": {"type": "string"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tsCode", "string", "港股代码", "00700.HK"),
            _field("data[].tradeDate", "string", "交易日期", "2026-01-05"),
            _field("data[].name", "string", "证券简称", "腾讯控股"),
            _field("data[].close", "number", "收盘价", "405"),
            _field("data[].pChange", "number", "涨跌幅"),
            _field("data[].rank", "integer<int32>", "排名", "1"),
            _field("data[].marketType", "string", "市场类型", "2"),
            _field("data[].amount", "number", "成交金额"),
            _field("data[].netAmount", "number", "净买入金额"),
            _field("data[].shAmount", "number", "沪市港股通成交额"),
            _field("data[].shNetAmount", "number", "沪市港股通净买入"),
            _field("data[].shBuy", "number", "沪市港股通买入"),
            _field("data[].shSell", "number", "沪市港股通卖出"),
            _field("data[].szAmount", "number", "深市港股通成交额"),
            _field("data[].szNetAmount", "number", "深市港股通净买入"),
            _field("data[].szBuy", "number", "深市港股通买入"),
            _field("data[].szSell", "number", "深市港股通卖出"),
        ]),
        request_example={"tsCode": "00700.HK", "tradeDate": "2026-01-05", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tsCode": "00700.HK", "tradeDate": "2026-01-05", "rank": 1, "amount": 500000000}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=317,
        op_id="list_hk_ggt_daily",
        title="港股通每日成交统计",
        path="/hk-stock/ggt-daily",
        category_path=["港股", "港股通"],
        description=NOTE + " 透传 ggt_daily。查询港股通每日成交汇总统计。",
        parameters=[
            _param("tradeDate", required="否", typ="string", description="单日交易日期（yyyy-MM-dd）", example="2026-01-05"),
            _param("beginDate", required="否", typ="string", description="开始日期（yyyy-MM-dd）", example="2026-01-02"),
            _param("endDate", required="否", typ="string", description="结束日期（yyyy-MM-dd）", example="2026-01-10"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "properties": {
                "tradeDate": {"type": "string", "format": "date"},
                "beginDate": {"type": "string", "format": "date"},
                "endDate": {"type": "string", "format": "date"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].tradeDate", "string", "交易日期", "2026-01-05"),
            _field("data[].buyAmount", "number", "买入成交金额"),
            _field("data[].buyVolume", "number", "买入成交笔数/量"),
            _field("data[].sellAmount", "number", "卖出成交金额"),
            _field("data[].sellVolume", "number", "卖出成交笔数/量"),
            _field("data[].netAmount", "number", "净买入金额"),
            _field("data[].netVolume", "number", "净买入笔数/量"),
            _field("data[].totalAmount", "number", "总成交金额"),
            _field("data[].totalVolume", "number", "总成交笔数/量"),
        ]),
        request_example={"beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"tradeDate": "2026-01-05", "buyAmount": 250.0, "sellAmount": 200.0}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
    _base_seed(
        number=318,
        op_id="list_hk_ggt_monthly",
        title="港股通每月成交统计",
        path="/hk-stock/ggt-monthly",
        category_path=["港股", "港股通"],
        description=NOTE + " 透传 ggt_monthly。按月份查询港股通月度成交统计。",
        parameters=[
            _param("month", required="否", typ="string", description="月度（YYYYMM）", example="202601"),
            _param("startMonth", required="否", typ="string", description="开始月度（YYYYMM）", example="202501"),
            _param("endMonth", required="否", typ="string", description="结束月度（YYYYMM）", example="202601"),
            *_page_params(),
        ],
        request_schema={
            "type": "object",
            "properties": {
                "month": {"type": "string"},
                "startMonth": {"type": "string"},
                "endMonth": {"type": "string"},
                "pageNum": {"type": "integer", "format": "int32", "default": 1},
                "pageSize": {"type": "integer", "format": "int32", "default": 100},
            },
        },
        response_fields=_envelope_fields([
            _field("data[].month", "string", "月度（YYYYMM）", "202601"),
            _field("data[].dayBuyAmt", "number", "日均买入成交额"),
            _field("data[].dayBuyVol", "number", "日均买入成交笔数"),
            _field("data[].daySellAmt", "number", "日均卖出成交额"),
            _field("data[].daySellVol", "number", "日均卖出成交笔数"),
            _field("data[].totalBuyAmt", "number", "总买入成交额"),
            _field("data[].totalBuyVol", "number", "总买入成交笔数"),
            _field("data[].totalSellAmt", "number", "总卖出成交额"),
            _field("data[].totalSellVol", "number", "总卖出成交笔数"),
            _field("data[].totalAmount", "number", "总成交额"),
            _field("data[].buyAmount", "number", "买入成交额"),
            _field("data[].sellAmount", "number", "卖出成交额"),
            _field("data[].netAmount", "number", "净买入成交额"),
        ]),
        request_example={"month": "202601", "pageNum": 1, "pageSize": 20},
        response_example={"code": 0, "message": "ok", "data": [{"month": "202601", "totalBuyAmt": 450.0, "totalSellAmt": 350.0}], "pageNum": 1, "pageSize": 20, "totalCount": 1},
    ),
]
