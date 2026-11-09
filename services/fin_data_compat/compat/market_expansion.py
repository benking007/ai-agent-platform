"""Reviewed market subsets of the complete reference, backed by local products.

No provider fetching or registry import belongs in this module. Request fields
that cannot be implemented faithfully are rejected, rather than ignored.
"""
from datetime import date
from decimal import Decimal, InvalidOperation
import re
from typing import Annotated

from pydantic import BaseModel, Field, ValidationError, model_validator

from .contracts import PageRequest, PriceRow, RequestModel, Row, StockCode, StockRow
from .errors import APIError

HKCode = Annotated[str, Field(pattern=r"^[0-9]{5}(?:\.HK)?$")]
IndexCode = Annotated[str, Field(pattern=r"^[0-9]{6}(?:\.(?:SH|SZ|BJ))?$")]


class MarketWindow(PageRequest):
    stockCode: StockCode
    beginDate: date = Field(ge=date(2020, 1, 1))
    endDate: date

    @model_validator(mode="after")
    def ordered_window(self):
        if self.beginDate > self.endDate or (self.endDate - self.beginDate).days > 3660:
            raise ValueError("Window must be ordered and at most 3660 days")
        return self


class ValuationRequest(RequestModel):
    stockCode: StockCode


class HKMasterRequest(PageRequest):
    stockCodes: list[HKCode] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_codes(self):
        codes = [code.split(".")[0] for code in self.stockCodes]
        if len(set(codes)) != len(codes):
            raise ValueError("stockCodes must be unique")
        return self


class IndexMasterRequest(RequestModel):
    indexCode: IndexCode | None = None
    indexCodes: list[IndexCode] | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def selector(self):
        if (self.indexCode is None) == (self.indexCodes is None):
            raise ValueError("Provide exactly one of indexCode or indexCodes")
        if self.indexCodes and len(set(self.indexCodes)) != len(self.indexCodes):
            raise ValueError("indexCodes must be unique")
        return self


class HKMasterRow(Row):
    stockCode: str
    stockName: str | None = None
    stockNameEn: str | None = None
    exchangeCode: str
    boardName: str | None = None
    currencyCode: str | None = None
    listDate: str | None = None
    delistDate: str | None = None


class IndexMasterRow(Row):
    indexCode: str
    indexName: str | None = None
    exchangeCode: str
    currencyCode: str | None = None


class AdjustedPriceRow(PriceRow):
    openPrice: float = Field(gt=0)
    highPrice: float = Field(gt=0)
    lowPrice: float = Field(gt=0)
    closePrice: float = Field(gt=0)
    volume: float | None = Field(default=None, ge=0, description="成交量，股；不随价格复权")
    amount: float | None = Field(default=None, ge=0, description="成交额，元；不随价格复权")


class ValuationIndicatorRow(Row):
    stockCode: str
    date: str
    marketCap: float | None = Field(default=None, ge=0, description="总市值，元；源万元乘10000")
    marketCapFloat: float | None = Field(default=None, ge=0, description="流通市值，元；源万元乘10000")
    turnoverFree: float | None = Field(default=None, ge=0, description="自由流通换手率，百分数")
    pe: float | None = Field(default=None, description="滚动市盈率TTM；对应源pe_ttm，不用静态pe替代")
    pb: float | None = None
    ps: float | None = Field(default=None, description="滚动市销率TTM；对应源ps_ttm，不用静态ps替代")


class TurnoverRow(Row):
    stockCode: str
    date: str
    turnover: float = Field(ge=0, description="单日换手率，百分数；不除以100")


class CurrentValuationRow(Row):
    stockCode: str
    f2250: str | None = Field(default=None, description="最近已存交易日市盈率TTM，按参照要求返回字符串")
    f2280: str | None = Field(default=None, description="最近已存交易日市销率TTM")
    f2290: str | None = Field(default=None, description="最近已存交易日市净率")


class CurrentValuationResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: CurrentValuationRow


OPERATIONS = [
    dict(id="list_stock_all", name="全市场股票列表", path="/stock/all", upstream="findata",
         source_path="/stock/basic-info", mapper="market_stock_all", request=PageRequest, row=StockRow, method="GET",
         description="本期提供治理通过、人民币交易的沪深京A股主档，真实总数分页；不包含B股、指数和隔离产品。上市状态事件、公司全称和成长阶段尚未开放。"),
    dict(id="list_stock_adjusted_quotes", name="股票前复权日行情", path="/stock/adjusted-quotes", upstream="findata",
         source_path="/stock/adjusted-daily", mapper="market_adjusted", request=MarketWindow, row=AdjustedPriceRow,
         description="单股票、必填日期区间；前复权以查询endDate之前最后一条交易日的因子为统一锚，跨页锚不变。先核验全窗口行情和因子，再分页。成交量/额保持原始股/元；昨收和估值字段尚未开放，不将累计因子当除权事件。"),
    dict(id="get_stock_val_indicators", name="股票估值指标", path="/stock/val-indicators", upstream="findata",
         source_path="/stock/daily-basic", mapper="market_valuation_series", request=MarketWindow, row=ValuationIndicatorRow,
         description="单股票、必填日期区间；pe/ps采用本地market_daily_basic的pe_ttm/ps_ttm，pb保持原口径，市值元及自由流通换手率百分数。TTM以估值观测日已披露信息为准，不把之后披露财报用于当日口径；静态pe/ps不作替代。市值由万元乘10000。扣非PE、自由现金流估值、股息率口径和批量尚未开放。"),
    dict(id="list_stock_turnover_rates", name="股票换手率", path="/stock/turnover-rates", upstream="findata",
         source_path="/stock/daily-basic", mapper="market_turnover", request=MarketWindow, row=TurnoverRow,
         description="单股票、必填日期区间；仅返回已存单日换手率（百分数），未补齐区间外历史，不伪造10日或周均值。"),
    dict(id="get_stock_finance_valuation", name="股票估值的最新指标", path="/stock/finance/valuation", upstream="findata",
         source_path="/stock/valuation", mapper="market_valuation_current", request=ValuationRequest, row=CurrentValuationRow,
         method="GET", paginated=False, response_model=CurrentValuationResponse,
         description="最新已存交易日快照，非盘中实时估值；f2250=PE_TTM、f2280=PS_TTM、f2290=PB，数值按参照合同转字符串。缺少全部已核验指标返回50301，不生成行业排名或预测值。"),
    dict(id="get_index_basic_info", name="指数基本信息", path="/index/basic-info", upstream="findata",
         source_path="/index/basic-info", mapper="market_index_master", request=IndexMasterRequest, row=IndexMasterRow,
         paginated=False, description="治理通过的沪深京指数身份、简称、市场和币种；单代码或最多20个指数代码。裸代码必须唯一解析，不按股票代码猜市场。指数编制、基期、成份市场等未核验字段尚未开放。"),
    dict(id="get_hk_stock_basic_info", name="港股基本信息", path="/hk-stock/basic-info", upstream="findata",
         source_path="/hk-stock/basic-info", mapper="market_hk_master", request=HKMasterRequest, row=HKMasterRow,
         description="治理通过的港股股票主档（最多20个代码），排除ETF/指数；返回已存简称、英文简称、板块、币种及上市/摘牌日。买卖单位、全称、港股通和上市事件状态未核验，不作推断。"),
]

_MAPPERS = {item["mapper"] for item in OPERATIONS}
OVERRIDES = {}


def source_params(op, request):
    if op.mapper not in _MAPPERS:
        return None
    values = request.model_dump(mode="json", exclude_none=True)
    params = {"page": values.get("pageNum", 1), "page_size": values.get("pageSize", 100)}
    if op.mapper == "market_index_master":
        params["index_codes"] = ",".join(values.get("indexCodes") or [values["indexCode"]])
    elif op.mapper == "market_hk_master":
        params["stock_codes"] = ",".join(values["stockCodes"])
    elif op.mapper != "market_stock_all":
        params["stock_code"] = values["stockCode"]
    if "beginDate" in values:
        params.update(start_date=values["beginDate"], end_date=values["endDate"])
    return params


def _day(value):
    raw = str(value)
    if len(raw) == 8 and raw.isdigit():
        raw = raw[:4] + "-" + raw[4:6] + "-" + raw[6:]
    return date.fromisoformat(raw[:10]).isoformat()


def _number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a market number")
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("Market number must be finite")
    return number


def _scaled(value, scale):
    return float(_number(value) * scale) if value is not None else None


def project(mapper, row):
    if mapper not in _MAPPERS:
        return None
    raw_sym = str(row.get("symbol") or row.get("ts_code") or "")
    code = str(row.get("code") or raw_sym or "").split(".")[0]
    exch = row.get("market") or (raw_sym.rsplit(".", 1)[1].upper() if "." in raw_sym else None)
    if mapper in {"market_stock_all", "market_index_master", "market_hk_master"} and not exch:
        raise ValueError("Missing exchangeCode/market on master row")
    if mapper == "market_stock_all":
        return {"stockCode": code, "stockName": row.get("name"), "exchangeCode": exch,
                "boardName": row.get("list_board"), "listDate": _day(row["list_date"]) if row.get("list_date") else None,
                "delistDate": _day(row["delist_date"]) if row.get("delist_date") else None, "stockType": "A股"}
    if mapper == "market_index_master":
        return {"indexCode": code, "indexName": row.get("name"), "exchangeCode": exch,
                "currencyCode": row.get("currency")}
    if mapper == "market_hk_master":
        return {"stockCode": code, "stockName": row.get("name"), "stockNameEn": row.get("name_en"),
                "exchangeCode": exch, "boardName": row.get("list_board"), "currencyCode": row.get("currency"),
                "listDate": _day(row["list_date"]) if row.get("list_date") else None,
                "delistDate": _day(row["delist_date"]) if row.get("delist_date") else None}
    if mapper == "market_adjusted":
        return {"stockCode": code, "date": _day(row["trade_date"]),
                **{public: _scaled(row.get(private), 1) for public, private in (("openPrice", "open"), ("highPrice", "high"),
                                                                  ("lowPrice", "low"), ("closePrice", "close"))},
                "volume": _scaled(row.get("vol"), 100), "amount": _scaled(row.get("amount"), 1000)}
    if mapper == "market_valuation_series":
        return {"stockCode": code, "date": _day(row["trade_date"]),
                "marketCap": _scaled(row.get("total_mv"), 10000), "marketCapFloat": _scaled(row.get("circ_mv"), 10000),
                "turnoverFree": _scaled(row.get("turnover_rate_f"), 1), "pe": _scaled(row.get("pe_ttm"), 1),
                "pb": _scaled(row.get("pb"), 1), "ps": _scaled(row.get("ps_ttm"), 1)}
    if mapper == "market_turnover":
        return {"stockCode": code, "date": _day(row["trade_date"]), "turnover": _scaled(row.get("turnover_rate"), 1)}
    if mapper == "market_valuation_current":
        return {"stockCode": code,
                **{public: format(_number(row[private]), "f") if row.get(private) is not None else None
                   for public, private in (("f2250", "pe_ttm"), ("f2280", "ps_ttm"), ("f2290", "pb"))}}


def _envelope(op, request, body):
    expected = "core_instruments" if op.mapper in {"market_stock_all", "market_index_master", "market_hk_master"} else "market"
    page, size = getattr(request, "pageNum", 1), getattr(request, "pageSize", 100)
    if (not isinstance(body, dict) or not isinstance(body.get("items"), list)
            or type(body.get("total")) is not int or body["total"] < 0
            or body.get("source") != expected or type(body.get("page")) is not int or body["page"] != page
            or type(body.get("page_size")) is not int or body["page_size"] != size
            or len(body["items"]) > size or body["total"] < len(body["items"])):
        raise APIError(503, 50302, "数据服务来源或分页不符合合同")
    if not op.paginated and body["total"] != len(body["items"]):
        raise APIError(503, 50302, "数据服务返回范围不符合合同")
    if op.mapper == "market_adjusted":
        units = body.get("units") or {}
        if (body.get("adjustment") != "qfq_end_date" or units.get("prices") != "CNY_qfq_end_date"
                or units.get("vol") != "100_shares" or units.get("amount") != "1000_CNY"):
            raise APIError(503, 50302, "复权行情口径或单位不符合合同")
        if body["total"] and (not body.get("anchor_date") or not request.beginDate <= date.fromisoformat(_day(body["anchor_date"])) <= request.endDate):
            raise APIError(503, 50302, "复权锚不符合合同")
    if op.mapper in {"market_valuation_series", "market_turnover"}:
        units = body.get("units") or {}
        if units.get("ratios") != "percent" or (op.mapper == "market_valuation_series" and units.get("market_value") != "10k_CNY"):
            raise APIError(503, 50302, "估值或换手率单位不符合合同")
    if op.mapper == "market_valuation_current":
        if (body.get("units") or {}).get("valuation") != "ratio":
            raise APIError(503, 50302, "估值快照单位不符合合同")
        if body["total"] != 1:
            raise APIError(503, 50301, "当前估值指标尚未覆盖该产品")


def _identity(mapper, request, row):
    master = mapper in {"market_stock_all", "market_index_master", "market_hk_master"}
    symbol = row.get("symbol") if master else row.get("ts_code")
    pattern = r"^[0-9]{5}\.HK$" if mapper == "market_hk_master" else r"^[0-9]{6}\.(?:SH|SZ|BJ)$"
    if not isinstance(symbol, str) or not re.fullmatch(pattern, symbol):
        raise ValueError("Invalid governed product identity")
    if master:
        if row.get("code") != symbol.split(".")[0] or row.get("market") != symbol.split(".")[1]:
            raise ValueError("Inconsistent master identity")
    if mapper == "market_stock_all":
        if row.get("currency") != "CNY":
            raise ValueError("Not a verified RMB A-share equity")
        return symbol
    if mapper == "market_index_master":
        selected = request.indexCodes or [request.indexCode]
    elif mapper == "market_hk_master":
        selected = request.stockCodes
    else:
        selected = [request.stockCode]
    from .contracts import matches_requested_symbol
    if not matches_requested_symbol(symbol, selected):
        raise ValueError("Returned product differs from the requested identity")
    return symbol


def map_response(op, request, body):
    if op.mapper not in _MAPPERS:
        return None
    try:
        _envelope(op, request, body)
        rows, identities = [], set()
        for row in body["items"]:
            if not isinstance(row, dict):
                raise ValueError("Expected a source row")
            symbol = _identity(op.mapper, request, row)
            day = _day(row["trade_date"]) if row.get("trade_date") is not None else None
            identity = (symbol, day)
            if identity in identities:
                raise ValueError("Duplicate source row")
            identities.add(identity)
            if isinstance(request, MarketWindow):
                if day is None or not request.beginDate <= date.fromisoformat(day) <= request.endDate:
                    raise ValueError("Source date outside the requested window")
                if op.mapper == "market_adjusted" and day > _day(body["anchor_date"]):
                    raise ValueError("Source date beyond the adjustment anchor")
            if op.mapper in {"market_valuation_current","market_valuation_series","market_turnover"}:
                # Malformed available facts are format errors even when the
                # particular public subset does not project that numeric column.
                for key in ("total_mv","circ_mv","turnover_rate_f","turnover_rate","pe","pe_ttm","pb","ps","ps_ttm"):
                    if row.get(key) is not None:_number(row[key])
            if op.mapper == "market_valuation_current":
                if day is None or _day(body.get("as_of")) != day:
                    raise ValueError("Missing or inconsistent valuation observation date")
                if not any(row.get(key) is not None for key in ("pe_ttm", "ps_ttm", "pb")):
                    raise APIError(503, 50301, "当前估值指标尚未覆盖该产品")
            if op.mapper == "market_valuation_series" and not any(row.get(key) is not None for key in ("total_mv", "circ_mv", "turnover_rate_f", "pe_ttm", "pb", "ps_ttm")):
                raise APIError(503, 50301, "当前估值日序列尚未覆盖该产品")
            if op.mapper == "market_turnover" and row.get("turnover_rate") is None:
                raise APIError(503, 50301, "当前换手率尚未覆盖该产品")
            item = op.row.model_validate(project(op.mapper, row))
            rows.append(item.model_dump(mode="json", exclude_none=True))
    except (ValueError, TypeError, KeyError, InvalidOperation, ValidationError) as exc:
        raise APIError(503, 50302, "数据服务字段或标的不符合合同") from exc
    result = {"code": 0, "message": "ok", "data": rows[0] if op.mapper == "market_valuation_current" else rows}
    if op.paginated:
        result.update(pageNum=request.pageNum, pageSize=request.pageSize, totalCount=body["total"])
    return result
