"""US equity surface: thin compat pass-through to fin-data /api/v1/tushare/us/*."""
from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .errors import APIError


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _normalize_us_code(value: str) -> str:
    import re
    code = value.strip().upper()
    if code.endswith(".US"):
        code = code[:-3]
    if not code or " " in code:
        raise ValueError("tsCode must be a valid US ticker such as AAPL or BRK.B")
    if code.endswith((".SH", ".SZ", ".BJ", ".HK")):
        raise ValueError("tsCode must be a US ticker without non-US exchange suffix")
    if not re.fullmatch(r"[A-Z0-9]+(?:[.-][A-Z0-9]+)?", code):
        raise ValueError("tsCode must be a valid US ticker such as AAPL or BRK.B")
    return code


class UsCodeRequest(BaseModel):
    """Single US ticker (no exchange suffix), e.g. AAPL or BRK.B."""
    model_config = ConfigDict(extra="forbid")
    tsCode: str = Field(min_length=1, max_length=32)
    pageNum: int = Field(default=1, ge=1)
    pageSize: int = Field(default=100, ge=1, le=5000)

    @field_validator("tsCode")
    @classmethod
    def _code(cls, value: str) -> str:
        return _normalize_us_code(value)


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
        return _normalize_us_code(value)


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


class UsFinaStatementRequest(UsCodeRequest):
    """US financial statement (long table): income / balancesheet / cashflow."""
    period: str | None = Field(default=None, max_length=16)
    reportType: str | None = Field(default=None, max_length=16)
    beginDate: date | None = None
    endDate: date | None = None
    indName: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _order(self):
        if self.beginDate is not None and self.endDate is not None and self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class UsFinaIndicatorRequest(UsCodeRequest):
    """US financial indicators (wide table)."""
    period: str | None = Field(default=None, max_length=16)
    reportType: str | None = Field(default=None, max_length=16)
    beginDate: date | None = None
    endDate: date | None = None

    @model_validator(mode="after")
    def _order(self):
        if self.beginDate is not None and self.endDate is not None and self.beginDate > self.endDate:
            raise ValueError("beginDate must not exceed endDate")
        return self


class UsFinaIndicatorRow(Row):
    model_config = ConfigDict(extra="allow")
    tsCode: str
    endDate: str | None = None
    securityNameAbbr: str | None = None
    reportType: str | None = None
    indType: str | None = None
    dateType: str | None = None
    currency: str | None = None
    noticeDate: str | None = None
    operateIncome: float | None = None
    grossProfit: float | None = None
    parentHolderNetprofit: float | None = None
    basicEps: float | None = None
    dilutedEps: float | None = None
    grossProfitRatio: float | None = None
    netProfitRatio: float | None = None
    roeAvg: float | None = None
    roa: float | None = None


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
         request=UsFinaStatementRequest, row=UsFinaRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_income（长表）。"),
    dict(id="list_us_financial_indicators", name="美股财务指标", path="/us-stock/financial-indicators",
         upstream="findata", source_path="/api/v1/tushare/us/fina/indicator", mapper="us_fina_indicator",
         request=UsFinaIndicatorRequest, row=UsFinaIndicatorRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_fina_indicator（宽表子集）。"),
    dict(id="list_us_balance_sheet", name="美股资产负债表", path="/us-stock/balance-sheet",
         upstream="findata", source_path="/api/v1/tushare/us/fina/balancesheet", mapper="us_balancesheet",
         request=UsFinaStatementRequest, row=UsFinaRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_balancesheet（长表）。"),
    dict(id="list_us_cash_flow", name="美股现金流量表", path="/us-stock/cash-flow",
         upstream="findata", source_path="/api/v1/tushare/us/fina/cashflow", mapper="us_cashflow",
         request=UsFinaStatementRequest, row=UsFinaRow, method="GET", paginated=True, coverage="partial",
         description=NOTE + " 透传 us_cashflow（长表）。"),
]

_MAPPERS = {item["mapper"] for item in OPERATIONS}
OVERRIDES = {}


def _ymd(value: date) -> str:
    return value.strftime("%Y%m%d")


def source_params(op, request):
    if op.mapper not in _MAPPERS:
        return None
    values = request.model_dump(mode="json", exclude_none=True)
    page = int(values.get("pageNum", 1))
    size = int(values.get("pageSize", 100))
    max_limit = 20000 if op.mapper == "us_trade_cal" else 15000 if op.mapper == "us_basic" else 5000 if op.mapper in {"us_income", "us_balancesheet", "us_cashflow", "us_fina_indicator"} else 6000
    params: dict[str, Any] = {"limit": min(max_limit, max(size, page * size))}
    if "tsCode" in values:
        params["ts_code"] = values["tsCode"]
    if "beginDate" in values:
        params["start_date"] = _ymd(date.fromisoformat(values["beginDate"]))
    if "endDate" in values:
        params["end_date"] = _ymd(date.fromisoformat(values["endDate"]))
    if "isOpen" in values:
        params["is_open"] = values["isOpen"]
    if "period" in values:
        params["period"] = values["period"]
    if "reportType" in values:
        params["report_type"] = values["reportType"]
    if "indName" in values:
        params["ind_name"] = values["indName"]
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
    if mapper == "us_adj_factor":
        factor = row.get("adj_factor")
        if factor is None:
            factor = row.get("cum_adjfactor")
        return {
            "tsCode": code,
            "tradeDate": _day(row.get("trade_date")),
            "adjFactor": factor,
        }
    if mapper in {"us_income", "us_balancesheet", "us_cashflow"}:
        val = row.get("ind_value")
        if val is None and "value" in row:
            val = row.get("value")
        return {
            "tsCode": code,
            "endDate": _day(row.get("end_date") or row.get("period")),
            "indName": row.get("ind_name"),
            "indValue": val,
            **{k: v for k, v in row.items() if k not in {"ts_code", "end_date", "period", "ind_name", "ind_value", "value"}},
        }
    if mapper == "us_fina_indicator":
        return {
            "tsCode": code,
            "endDate": _day(row.get("end_date") or row.get("period")),
            "securityNameAbbr": row.get("security_name_abbr") or row.get("name"),
            "reportType": row.get("report_type"),
            "indType": row.get("ind_type"),
            "dateType": row.get("date_type"),
            "currency": row.get("currency"),
            "noticeDate": _day(row.get("notice_date") or row.get("ann_date")),
            "operateIncome": row.get("operate_income"),
            "grossProfit": row.get("gross_profit"),
            "parentHolderNetprofit": row.get("parent_holder_netprofit"),
            "basicEps": row.get("basic_eps"),
            "dilutedEps": row.get("diluted_eps"),
            "grossProfitRatio": row.get("gross_profit_ratio") if row.get("gross_profit_ratio") is not None else row.get("grossprofit_margin"),
            "netProfitRatio": row.get("net_profit_ratio") if row.get("net_profit_ratio") is not None else row.get("netprofit_margin"),
            "roeAvg": row.get("roe_avg") if row.get("roe_avg") is not None else row.get("roe"),
            "roa": row.get("roa"),
        }
    return None


_WIDE_STATEMENT_LABELS = {
    "us_income": (
        ("operate_income", "营业总收入"),
        ("total_revenue", "营业总收入"),
        ("revenue", "营业收入"),
        ("gross_profit", "毛利"),
        ("parent_holder_netprofit", "归母净利润"),
        ("n_income", "净利润"),
        ("basic_eps", "基本每股收益"),
        ("diluted_eps", "稀释每股收益"),
    ),
    "us_balancesheet": (
        ("total_assets", "总资产"),
        ("total_liab", "总负债"),
        ("money_cap", "现金及现金等价物"),
    ),
    "us_cashflow": (
        ("n_cashflow_act", "经营活动产生的现金流量净额"),
        ("c_pay_acq_const_fiolta", "资本性支出"),
    ),
}


def _expand_wide_statement_rows(mapper: str, items: list[Any], ind_name_filter: str | None = None) -> list[dict[str, Any]]:
    labels = _WIDE_STATEMENT_LABELS.get(mapper)
    if not labels:
        return items
    expanded: list[dict[str, Any]] = []
    for row in items:
        if not isinstance(row, dict):
            expanded.append(row)
            continue
        if row.get("ind_name") is not None or row.get("ind_value") is not None or row.get("value") is not None:
            expanded.append(row)
            continue
        seen_labels: set[str] = set()
        matched_any = False
        for col, label in labels:
            if label in seen_labels or row.get(col) is None:
                continue
            if ind_name_filter and ind_name_filter not in label and ind_name_filter != col:
                continue
            seen_labels.add(label)
            matched_any = True
            expanded.append({
                "ts_code": row.get("ts_code") or row.get("symbol"),
                "end_date": row.get("end_date") or row.get("period"),
                "ind_name": label,
                "ind_value": row[col],
                **({"report_type": row["report_type"]} if row.get("report_type") else {}),
                **({"currency": row["currency"]} if row.get("currency") else {}),
            })
        if not matched_any and not any(row.get(col) is not None for col, _ in labels):
            expanded.append(row)
    return expanded


def map_response(op, request, body):
    if op.mapper not in _MAPPERS:
        return None
    if not isinstance(body, dict) or not isinstance(body.get("items"), list):
        raise APIError(503, 50302, "数据服务返回不符合合同")
    items = body["items"]
    if op.mapper in {"us_income", "us_balancesheet", "us_cashflow"}:
        items = _expand_wide_statement_rows(op.mapper, items, getattr(request, "indName", None))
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
    if op.mapper == "us_trade_cal":
        return {"beginDate": "2026-01-02", "endDate": "2026-01-09", "pageNum": 1, "pageSize": 20}
    if op.mapper == "us_basic":
        return {"tsCode": "AAPL", "pageNum": 1, "pageSize": 20}
    if op.mapper in {"us_income", "us_balancesheet", "us_cashflow", "us_fina_indicator"}:
        return {"tsCode": "AAPL", "beginDate": "2024-01-01", "endDate": "2024-12-31", "pageNum": 1, "pageSize": 50}
    return {"tsCode": "AAPL", "beginDate": "2026-01-02", "endDate": "2026-01-09", "pageNum": 1, "pageSize": 20}


# Synthetic reference seeds (compat catalog originally has 0 US ops).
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
        "category": "美股",
        "categoryPath": category_path,
        "method": "GET",
        "path": path,
        "operationId": op_id,
        "level": "L2(x2)",
        "entitlement": "资源包",
        "description": description,
        "requestBodyRequired": False,
        "sourceWarnings": ["compat 直连 fin-data tushare/us，非 open 快照"],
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
        _param(
            "pageSize",
            required="否",
            typ="integer<int32>",
            description=f"页长。\n最小值:1;\n默认:{page_size_default};",
            example=page_size_example,
            default=page_size_default,
        ),
    ]


def _seed_basic():
    parameters = [
        _param(
            "tsCode",
            required="否",
            typ="string",
            description="美股代码（裸 ticker，无交易所后缀），例如 AAPL。省略则按上游分页返回。",
            example="AAPL",
        ),
        *_page_params(),
    ]
    request_schema = {
        "type": "object",
        "properties": {
            "tsCode": {"type": "string", "description": "美股代码（裸 ticker，无交易所后缀）"},
            "pageNum": {"type": "integer", "format": "int32", "description": "页码", "default": 1},
            "pageSize": {"type": "integer", "format": "int32", "description": "页长", "default": 100},
        },
    }
    response_fields = _envelope_fields([
        _field("data[].tsCode", "string", "美股代码", "AAPL"),
        _field("data[].name", "string", "证券名称", "苹果"),
        _field("data[].enName", "string", "英文名称", "Apple"),
        _field("data[].classify", "string", "市场分类（如 NAS/NYS）", "NAS"),
        _field("data[].listDate", "string", "上市日期（yyyy-MM-dd）", "1980-12-12"),
        _field("data[].delistDate", "string", "摘牌日期（yyyy-MM-dd）"),
    ])
    return _base_seed(
        number=301,
        op_id="list_us_stock_basic_info",
        title="美股基本信息",
        path="/us-stock/basic-info",
        category_path=["美股", "基础数据"],
        description=NOTE + " 透传 us_basic。通过 tsCode（裸 ticker）查询美股基本信息。",
        parameters=parameters,
        request_schema=request_schema,
        response_fields=response_fields,
        request_example={"tsCode": "AAPL", "pageNum": 1, "pageSize": 20},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [
                {
                    "tsCode": "AAPL",
                    "name": "苹果",
                    "enName": "Apple",
                    "classify": "NAS",
                    "listDate": "1980-12-12",
                }
            ],
            "pageNum": 1,
            "pageSize": 20,
            "totalCount": 1,
        },
    )


def _seed_trade_cal():
    parameters = [
        _param("beginDate", required="是", typ="string", description="开始日期（格式 yyyy-MM-dd）", example="2026-01-02"),
        _param("endDate", required="是", typ="string", description="结束日期（格式 yyyy-MM-dd）", example="2026-01-10"),
        _param(
            "isOpen",
            required="否",
            typ="string",
            description="是否交易日。1=开市；0=休市。",
            example="1",
        ),
        *_page_params(page_size_default="2000", page_size_example="20"),
    ]
    request_schema = {
        "type": "object",
        "required": ["beginDate", "endDate"],
        "properties": {
            "beginDate": {"type": "string", "format": "date", "description": "开始日期（yyyy-MM-dd）"},
            "endDate": {"type": "string", "format": "date", "description": "结束日期（yyyy-MM-dd）"},
            "isOpen": {"type": "string", "description": "是否交易日：1 开市，0 休市", "pattern": "^[01]$"},
            "pageNum": {"type": "integer", "format": "int32", "description": "页码", "default": 1},
            "pageSize": {"type": "integer", "format": "int32", "description": "页长", "default": 2000},
        },
    }
    response_fields = _envelope_fields([
        _field("data[].calDate", "string", "日历日期（yyyy-MM-dd）", "2026-01-02"),
        _field("data[].isOpen", "integer<int32>", "是否开市：1=是，0=否", "1"),
        _field("data[].pretradeDate", "string", "上一交易日（yyyy-MM-dd）", "2025-12-31"),
    ])
    return _base_seed(
        number=302,
        op_id="list_us_trade_cal",
        title="美股交易日历",
        path="/us-stock/trade-cal",
        category_path=["美股", "市场数据"],
        description=NOTE + " 透传 us_tradecal。按日期区间查询美股交易日历。",
        parameters=parameters,
        request_schema=request_schema,
        response_fields=response_fields,
        request_example={"beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [{"calDate": "2026-01-02", "isOpen": 1, "pretradeDate": "2025-12-31"}],
            "pageNum": 1,
            "pageSize": 20,
            "totalCount": 1,
        },
    )


def _quote_params():
    return [
        _param(
            "tsCode",
            required="是",
            typ="string",
            description="美股代码（裸 ticker，无交易所后缀），例如 AAPL",
            example="AAPL",
        ),
        _param("beginDate", required="是", typ="string", description="开始日期（格式 yyyy-MM-dd）", example="2026-01-02"),
        _param("endDate", required="是", typ="string", description="结束日期（格式 yyyy-MM-dd）", example="2026-01-10"),
        *_page_params(),
    ]


def _quote_request_schema():
    return {
        "type": "object",
        "required": ["tsCode", "beginDate", "endDate"],
        "properties": {
            "tsCode": {"type": "string", "description": "美股代码（裸 ticker，无交易所后缀）"},
            "beginDate": {"type": "string", "format": "date", "description": "开始日期（yyyy-MM-dd）"},
            "endDate": {"type": "string", "format": "date", "description": "结束日期（yyyy-MM-dd）"},
            "pageNum": {"type": "integer", "format": "int32", "description": "页码", "default": 1},
            "pageSize": {"type": "integer", "format": "int32", "description": "页长", "default": 100},
        },
    }


def _daily_row_fields():
    return [
        _field("data[].tsCode", "string", "美股代码", "AAPL"),
        _field("data[].tradeDate", "string", "交易日期（yyyy-MM-dd）", "2026-01-05"),
        _field("data[].open", "number", "开盘价", "1"),
        _field("data[].high", "number", "最高价", "2"),
        _field("data[].low", "number", "最低价", "0.5"),
        _field("data[].close", "number", "收盘价", "1.5"),
        _field("data[].preClose", "number", "前收盘价", "1.2"),
        _field("data[].change", "number", "涨跌额"),
        _field("data[].pctChg", "number", "涨跌幅（%）"),
        _field("data[].vol", "number", "成交量", "10"),
        _field("data[].amount", "number", "成交额", "100"),
    ]


def _daily_response_example():
    return {
        "code": 0,
        "message": "ok",
        "data": [
            {
                "tsCode": "AAPL",
                "tradeDate": "2026-01-05",
                "open": 1,
                "high": 2,
                "low": 0.5,
                "close": 1.5,
                "preClose": 1.2,
                "vol": 10,
                "amount": 100,
            }
        ],
        "pageNum": 1,
        "pageSize": 20,
        "totalCount": 1,
    }


def _seed_unadjusted_quotes():
    return _base_seed(
        number=303,
        op_id="list_us_unadjusted_quotes",
        title="美股未复权日行情",
        path="/us-stock/unadjusted-quotes",
        category_path=["美股", "美股行情"],
        description=NOTE + " 透传 us_daily。按代码与日期区间查询未复权日行情。",
        parameters=_quote_params(),
        request_schema=_quote_request_schema(),
        response_fields=_envelope_fields(_daily_row_fields()),
        request_example={"tsCode": "AAPL", "beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example=_daily_response_example(),
    )


def _seed_adjusted_quotes():
    return _base_seed(
        number=304,
        op_id="list_us_adjusted_quotes",
        title="美股复权日行情",
        path="/us-stock/adjusted-quotes",
        category_path=["美股", "美股行情"],
        description=NOTE + " 透传 us_daily_adj。按代码与日期区间查询复权日行情。",
        parameters=_quote_params(),
        request_schema=_quote_request_schema(),
        response_fields=_envelope_fields(_daily_row_fields()),
        request_example={"tsCode": "AAPL", "beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example=_daily_response_example(),
    )


def _seed_adjustment_factors():
    response_fields = _envelope_fields([
        _field("data[].tsCode", "string", "美股代码", "AAPL"),
        _field("data[].tradeDate", "string", "交易日期（yyyy-MM-dd）", "2026-01-05"),
        _field("data[].adjFactor", "number", "复权因子", "1.1"),
    ])
    return _base_seed(
        number=305,
        op_id="list_us_adjustment_factors",
        title="美股复权因子",
        path="/us-stock/adjustment-factors",
        category_path=["美股", "美股行情"],
        description=NOTE + " 透传 us_adjfactor。按代码与日期区间查询复权因子。",
        parameters=_quote_params(),
        request_schema=_quote_request_schema(),
        response_fields=response_fields,
        request_example={"tsCode": "AAPL", "beginDate": "2026-01-02", "endDate": "2026-01-10", "pageNum": 1, "pageSize": 20},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [{"tsCode": "AAPL", "tradeDate": "2026-01-05", "adjFactor": 1.1}],
            "pageNum": 1,
            "pageSize": 20,
            "totalCount": 1,
        },
    )



def _statement_params(*, with_ind_name: bool):
    parameters = [
        _param(
            "tsCode",
            required="是",
            typ="string",
            description="美股代码（裸 ticker，无交易所后缀），例如 AAPL",
            example="AAPL",
        ),
        _param("period", required="否", typ="string", description="报告期（与上游 period 一致，如 20241231）", example="20241231"),
        _param("reportType", required="否", typ="string", description="报告类型：Q1/Q2/Q3/Q4 等", example="Q4"),
        _param("beginDate", required="否", typ="string", description="开始日期（格式 yyyy-MM-dd）", example="2024-01-01"),
        _param("endDate", required="否", typ="string", description="结束日期（格式 yyyy-MM-dd）", example="2024-12-31"),
    ]
    if with_ind_name:
        parameters.append(
            _param("indName", required="否", typ="string", description="科目/指标名称筛选（长表 ind_name）", example="存货")
        )
    parameters.extend(_page_params(page_size_example="50"))
    return parameters


def _statement_request_schema(*, with_ind_name: bool):
    props = {
        "tsCode": {"type": "string", "description": "美股代码（裸 ticker，无交易所后缀）"},
        "period": {"type": "string", "description": "报告期"},
        "reportType": {"type": "string", "description": "报告类型 Q1/Q2/Q3/Q4"},
        "beginDate": {"type": "string", "format": "date", "description": "开始日期（yyyy-MM-dd）"},
        "endDate": {"type": "string", "format": "date", "description": "结束日期（yyyy-MM-dd）"},
        "pageNum": {"type": "integer", "format": "int32", "description": "页码", "default": 1},
        "pageSize": {"type": "integer", "format": "int32", "description": "页长", "default": 100},
    }
    if with_ind_name:
        props["indName"] = {"type": "string", "description": "科目/指标名称筛选"}
    return {"type": "object", "required": ["tsCode"], "properties": props}


def _statement_row_fields():
    return [
        _field("data[].tsCode", "string", "美股代码", "AAPL"),
        _field("data[].endDate", "string", "报告期（yyyy-MM-dd）", "2024-12-31"),
        _field("data[].indName", "string", "指标名称（长表）", "营业总收入"),
        _field("data[].indValue", "number", "指标值", "100"),
    ]


def _seed_income():
    return _base_seed(
        number=306,
        op_id="list_us_income",
        title="美股利润表",
        path="/us-stock/income",
        category_path=["美股", "财务"],
        description=NOTE + " 透传 us_income（长表）。按 tsCode 查询利润表指标；可选 period/reportType/日期/indName。",
        parameters=_statement_params(with_ind_name=True),
        request_schema=_statement_request_schema(with_ind_name=True),
        response_fields=_envelope_fields(_statement_row_fields()),
        request_example={"tsCode": "AAPL", "pageNum": 1, "pageSize": 50},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [{"tsCode": "AAPL", "endDate": "2024-12-31", "indName": "营业总收入", "indValue": 100}],
            "pageNum": 1,
            "pageSize": 50,
            "totalCount": 1,
        },
    )


def _seed_financial_indicators():
    parameters = [
        _param(
            "tsCode",
            required="是",
            typ="string",
            description="美股代码（裸 ticker，无交易所后缀），例如 AAPL",
            example="AAPL",
        ),
        _param("period", required="否", typ="string", description="报告期（与上游 period 一致）", example="20241231"),
        _param("reportType", required="否", typ="string", description="报告类型：Q1/Q2/Q3/Q4 等", example="Q4"),
        _param("beginDate", required="否", typ="string", description="开始日期（格式 yyyy-MM-dd）", example="2024-01-01"),
        _param("endDate", required="否", typ="string", description="结束日期（格式 yyyy-MM-dd）", example="2024-12-31"),
        *_page_params(page_size_example="50"),
    ]
    request_schema = {
        "type": "object",
        "required": ["tsCode"],
        "properties": {
            "tsCode": {"type": "string", "description": "美股代码（裸 ticker，无交易所后缀）"},
            "period": {"type": "string", "description": "报告期"},
            "reportType": {"type": "string", "description": "报告类型 Q1/Q2/Q3/Q4"},
            "beginDate": {"type": "string", "format": "date", "description": "开始日期（yyyy-MM-dd）"},
            "endDate": {"type": "string", "format": "date", "description": "结束日期（yyyy-MM-dd）"},
            "pageNum": {"type": "integer", "format": "int32", "description": "页码", "default": 1},
            "pageSize": {"type": "integer", "format": "int32", "description": "页长", "default": 100},
        },
    }
    response_fields = _envelope_fields([
        _field("data[].tsCode", "string", "美股代码", "AAPL"),
        _field("data[].endDate", "string", "报告期（yyyy-MM-dd）", "2024-12-31"),
        _field("data[].securityNameAbbr", "string", "证券简称", "苹果"),
        _field("data[].reportType", "string", "报告类型", "2024/FY"),
        _field("data[].indType", "string", "指标期类型", "Q4"),
        _field("data[].dateType", "string", "日期类型", "年报"),
        _field("data[].currency", "string", "币种", "美元"),
        _field("data[].noticeDate", "string", "公告日期（yyyy-MM-dd）", "2024-11-01"),
        _field("data[].operateIncome", "number", "营业收入"),
        _field("data[].grossProfit", "number", "毛利"),
        _field("data[].parentHolderNetprofit", "number", "归母净利润"),
        _field("data[].basicEps", "number", "基本每股收益"),
        _field("data[].dilutedEps", "number", "稀释每股收益"),
        _field("data[].grossProfitRatio", "number", "毛利率"),
        _field("data[].netProfitRatio", "number", "净利率"),
        _field("data[].roeAvg", "number", "平均净资产收益率"),
        _field("data[].roa", "number", "总资产收益率"),
    ])
    return _base_seed(
        number=307,
        op_id="list_us_financial_indicators",
        title="美股财务指标",
        path="/us-stock/financial-indicators",
        category_path=["美股", "财务"],
        description=NOTE + " 透传 us_fina_indicator（宽表子集）。按 tsCode 查询财务指标；可选 period/reportType/日期。",
        parameters=parameters,
        request_schema=request_schema,
        response_fields=response_fields,
        request_example={"tsCode": "AAPL", "pageNum": 1, "pageSize": 50},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [
                {
                    "tsCode": "AAPL",
                    "endDate": "2024-12-31",
                    "securityNameAbbr": "苹果",
                    "reportType": "2024/FY",
                    "indType": "Q4",
                    "dateType": "年报",
                    "currency": "美元",
                    "roeAvg": 1.5,
                    "roa": 0.25,
                }
            ],
            "pageNum": 1,
            "pageSize": 50,
            "totalCount": 1,
        },
    )


def _seed_balance_sheet():
    return _base_seed(
        number=308,
        op_id="list_us_balance_sheet",
        title="美股资产负债表",
        path="/us-stock/balance-sheet",
        category_path=["美股", "财务"],
        description=NOTE + " 透传 us_balancesheet（长表）。按 tsCode 查询资产负债科目；可选 period/reportType/日期/indName。",
        parameters=_statement_params(with_ind_name=True),
        request_schema=_statement_request_schema(with_ind_name=True),
        response_fields=_envelope_fields(_statement_row_fields()),
        request_example={"tsCode": "AAPL", "pageNum": 1, "pageSize": 50},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [{"tsCode": "AAPL", "endDate": "2024-12-31", "indName": "存货", "indValue": 100}],
            "pageNum": 1,
            "pageSize": 50,
            "totalCount": 1,
        },
    )


def _seed_cash_flow():
    return _base_seed(
        number=309,
        op_id="list_us_cash_flow",
        title="美股现金流量表",
        path="/us-stock/cash-flow",
        category_path=["美股", "财务"],
        description=NOTE + " 透传 us_cashflow（长表）。按 tsCode 查询现金流量科目；可选 period/reportType/日期/indName。",
        parameters=_statement_params(with_ind_name=True),
        request_schema=_statement_request_schema(with_ind_name=True),
        response_fields=_envelope_fields(_statement_row_fields()),
        request_example={"tsCode": "AAPL", "pageNum": 1, "pageSize": 50},
        response_example={
            "code": 0,
            "message": "ok",
            "data": [{"tsCode": "AAPL", "endDate": "2024-12-31", "indName": "经营现金流", "indValue": 100}],
            "pageNum": 1,
            "pageSize": 50,
            "totalCount": 1,
        },
    )


REFERENCE_SEEDS = [
    _seed_basic(),
    _seed_trade_cal(),
    _seed_unadjusted_quotes(),
    _seed_adjusted_quotes(),
    _seed_adjustment_factors(),
    _seed_income(),
    _seed_financial_indicators(),
    _seed_balance_sheet(),
    _seed_cash_flow(),
]
