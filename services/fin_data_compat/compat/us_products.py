"""US equity surface: thin compat pass-through to fin-data /api/v1/tushare/us/*."""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import APIError


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UsCodeRequest(BaseModel):
    """Single US ticker (no exchange suffix), e.g. AAPL."""
    model_config = ConfigDict(extra="forbid")
    tsCode: str = Field(min_length=1, max_length=32)
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @field_validator("tsCode")
    @classmethod
    def _code(cls, value: str) -> str:
        code = value.strip().upper()
        if not code or "." in code or " " in code:
            raise ValueError("tsCode must be a bare US ticker such as AAPL")
        return code


class UsWindowRequest(UsCodeRequest):
    beginDate: date
    endDate: date

    @model_validator(mode="after")
    def _order(self):
        if self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class UsBasicRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tsCode: str | None = Field(default=None, max_length=32)
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @field_validator("tsCode")
    @classmethod
    def _code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        code = value.strip().upper()
        if not code or "." in code or " " in code:
            raise ValueError("tsCode must be a bare US ticker such as AAPL")
        return code


class UsTradeCalRequest(BaseModel):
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


class UsBasicRow(Row):
    tsCode: str
    name: str | None = None
    enName: str | None = None
    classify: str | None = None
    listDate: str | None = None
    delistDate: str | None = None


class UsTradeCalRow(Row):
    calDate: str
    isOpen: int | None = None
    pretradeDate: str | None = None


class UsDailyRow(Row):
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


class UsAdjFactorRow(Row):
    tsCode: str
    tradeDate: str
    adjFactor: float | None = None


class UsFinaRow(Row):
    model_config = ConfigDict(extra="allow")
    tsCode: str
    endDate: str | None = None
    indName: str | None = None
    indValue: float | str | None = None


NOTE = "直连 fin-data /api/v1/tushare/us；无 open 快照采集。美股代码无交易所后缀。"

OPERATIONS = [
    dict(id="list_us_stock_basic_info", name="美股基本信息", path="/us-stock/basic-info",
         upstream="findata", source_path="/api/v1/tushare/us/basic", mapper="us_basic",
         request=UsBasicRequest, row=UsBasicRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_basic。"),
    dict(id="list_us_trade_cal", name="美股交易日历", path="/us-stock/trade-cal",
         upstream="findata", source_path="/api/v1/tushare/us/trade-cal", mapper="us_trade_cal",
         request=UsTradeCalRequest, row=UsTradeCalRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_tradecal。"),
    dict(id="list_us_unadjusted_quotes", name="美股未复权日行情", path="/us-stock/unadjusted-quotes",
         upstream="findata", source_path="/api/v1/tushare/us/quote/daily", mapper="us_daily",
         request=UsWindowRequest, row=UsDailyRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_daily。"),
    dict(id="list_us_adjusted_quotes", name="美股复权日行情", path="/us-stock/adjusted-quotes",
         upstream="findata", source_path="/api/v1/tushare/us/quote/daily-adj", mapper="us_daily_adj",
         request=UsWindowRequest, row=UsDailyRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_daily_adj。"),
    dict(id="list_us_adjustment_factors", name="美股复权因子", path="/us-stock/adjustment-factors",
         upstream="findata", source_path="/api/v1/tushare/us/quote/adj-factor", mapper="us_adj_factor",
         request=UsWindowRequest, row=UsAdjFactorRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_adjfactor。"),
    dict(id="list_us_income", name="美股利润表", path="/us-stock/income",
         upstream="findata", source_path="/api/v1/tushare/us/fina/income", mapper="us_income",
         request=UsCodeRequest, row=UsFinaRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_income（长表）。"),
]

_MAPPERS = {item["mapper"] for item in OPERATIONS}
OVERRIDES = {}


def _ymd(value: date) -> str:
    return value.strftime("%Y%m%d")


def source_params(op, request):
    if op.mapper not in _MAPPERS:
        return None
    values = request.model_dump(mode="json", exclude_none=True)
    params: dict[str, Any] = {"limit": values.get("pageSize", 100)}
    if "tsCode" in values:
        params["ts_code"] = values["tsCode"]
    if "beginDate" in values:
        params["start_date"] = _ymd(date.fromisoformat(values["beginDate"]))
        params["end_date"] = _ymd(date.fromisoformat(values["endDate"]))
    if "isOpen" in values:
        params["is_open"] = values["isOpen"]
    return params


def _day(value: Any) -> str | None:
    if value is None:
        return None
    raw = str(value)
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return raw[:10]


def project(mapper, row):
    if mapper not in _MAPPERS:
        return None
    code = str(row.get("ts_code") or row.get("symbol") or "")
    if mapper == "us_basic":
        return {
            "tsCode": code,
            "name": row.get("name"),
            "enName": row.get("enname") or row.get("en_name"),
            "classify": row.get("classify"),
            "listDate": _day(row.get("list_date")),
            "delistDate": _day(row.get("delist_date")),
        }
    if mapper == "us_trade_cal":
        return {
            "calDate": _day(row.get("cal_date") or row.get("trade_date")),
            "isOpen": int(row["is_open"]) if row.get("is_open") is not None else None,
            "pretradeDate": _day(row.get("pretrade_date")),
        }
    if mapper in {"us_daily", "us_daily_adj"}:
        return {
            "tsCode": code,
            "tradeDate": _day(row.get("trade_date")),
            "open": row.get("open"),
            "high": row.get("high"),
            "low": row.get("low"),
            "close": row.get("close"),
            "preClose": row.get("pre_close"),
            "change": row.get("change"),
            "pctChg": row.get("pct_chg"),
            "vol": row.get("vol"),
            "amount": row.get("amount"),
        }
    if mapper == "us_adj_factor":
        return {
            "tsCode": code,
            "tradeDate": _day(row.get("trade_date")),
            "adjFactor": row.get("adj_factor"),
        }
    if mapper == "us_income":
        return {
            "tsCode": code,
            "endDate": _day(row.get("end_date") or row.get("period")),
            "indName": row.get("ind_name"),
            "indValue": row.get("ind_value"),
            **{k: v for k, v in row.items() if k not in {"ts_code", "end_date", "period", "ind_name", "ind_value"}},
        }
    return None


def map_response(op, request, body):
    if op.mapper not in _MAPPERS:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise APIError(503, 50302, "数据服务返回不符合合同")
    items = body["items"]
    total = body.get("count")
    if type(total) is not int:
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
    if op.mapper == "us_trade_cal":
        return {"beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20}
    if op.mapper == "us_basic":
        return {"tsCode": "AAPL", "pageNum": 1, "pageSize": 20}
    if op.mapper == "us_income":
        return {"tsCode": "AAPL", "pageNum": 1, "pageSize": 50}
    return {"tsCode": "AAPL", "beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20}


# Synthetic reference seeds (compat catalog originally has 0 US ops).
REFERENCE_SEEDS = [
    {
        "id": f"api-{number}",
        "number": number,
        "title": title,
        "category": "美股",
        "categoryPath": ["美股", "基础数据" if "日历" not in title and "行情" not in title and "利润" not in title else ("市场数据" if "行情" in title or "日历" in title else "财务")],
        "method": "GET",
        "path": path,
        "operationId": op_id,
        "level": "L2(x2)",
        "entitlement": "资源包",
        "description": NOTE,
        "requestBodyRequired": False,
        "sourceWarnings": ["compat 直连 fin-data tushare/us，非 open 快照"],
        "parameters": [],
        "requestFields": [],
        "responseFields": [],
        "requestSchema": {"type": "object"},
        "responseSchema": {"type": "object", "properties": {"code": {"type": "integer"}, "data": {"type": "array"}}},
        "requestExamples": [],
        "responseExamples": [],
    }
    for number, op_id, title, path in [
        (301, "list_us_stock_basic_info", "美股基本信息", "/us-stock/basic-info"),
        (302, "list_us_trade_cal", "美股交易日历", "/us-stock/trade-cal"),
        (303, "list_us_unadjusted_quotes", "美股未复权日行情", "/us-stock/unadjusted-quotes"),
        (304, "list_us_adjusted_quotes", "美股复权日行情", "/us-stock/adjusted-quotes"),
        (305, "list_us_adjustment_factors", "美股复权因子", "/us-stock/adjustment-factors"),
        (306, "list_us_income", "美股利润表", "/us-stock/income"),
    ]
]
