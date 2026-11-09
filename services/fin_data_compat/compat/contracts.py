"""Reviewed supported subsets of the supplied public reference contracts."""
from datetime import date
from typing import Annotated, Generic, TypeVar
from pydantic import BaseModel, ConfigDict, Field, model_validator

FundCode = Annotated[str, Field(pattern=r"^\d{6}$")]
StockCode = Annotated[str, Field(pattern=r"^\d{6}(?:\.(?:SH|SZ|BJ))?$")]


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PageRequest(RequestModel):
    pageNum: int = Field(default=1, ge=1, le=100000)
    pageSize: int = Field(default=100, ge=1, le=500)


class FundSelector(RequestModel):
    fundCode: FundCode | None = None
    fundCodes: list[FundCode] | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def selector(self):
        if (self.fundCode is None) == (self.fundCodes is None):
            raise ValueError("Provide exactly one of fundCode or fundCodes")
        if self.fundCodes and len(set(self.fundCodes)) != len(self.fundCodes):
            raise ValueError("Fund codes must be unique")
        return self


class FundRequest(FundSelector, PageRequest):
    pass


class SingleFundRequest(PageRequest):
    fundCode: FundCode


class WindowRequest(FundRequest):
    beginDate: date | None = None
    endDate: date | None = None

    @model_validator(mode="after")
    def window(self):
        if self.beginDate and self.endDate and self.beginDate > self.endDate:
            raise ValueError("beginDate must not be later than endDate")
        return self


def distinct_market_qualified_codes(codes):
    normalized = [str(c).strip().upper() for c in codes if c]
    if len(set(normalized)) != len(normalized):
        return False
    bare_set = {c for c in normalized if "." not in c}
    for c in normalized:
        if "." in c and c.split(".")[0] in bare_set:
            return False
    return True


def matches_requested_symbol(symbol, requested):
    if not isinstance(symbol, str) or "." not in symbol:
        return False
    sym = symbol.upper()
    code, mkt = sym.split(".", 1)
    for req in requested:
        r = str(req or "").upper()
        if "." in r:
            if sym == r:
                return True
        elif code == r:
            return True
    return False


class StockRequest(PageRequest):
    stockCode: StockCode | None = None
    stockCodes: list[StockCode] | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def selector(self):
        if (self.stockCode is None) == (self.stockCodes is None):
            raise ValueError("Provide exactly one of stockCode or stockCodes; listStatus is not yet supported")
        if self.stockCodes and not distinct_market_qualified_codes(self.stockCodes):
            raise ValueError("Stock codes must be unique")
        return self


class StockWindowRequest(PageRequest):
    stockCode: StockCode
    beginDate: date
    endDate: date

    @model_validator(mode="after")
    def window(self):
        if self.beginDate > self.endDate:
            raise ValueError("beginDate must not be later than endDate")
        return self


class CalendarRequest(RequestModel):
    tDate: date


class Row(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)


class StockRow(Row):
    stockCode: str
    stockName: str | None = None
    exchangeCode: str | None = None
    boardName: str | None = None
    listDate: str | None = None
    delistDate: str | None = None
    stockType: str = "A股"


class NavRow(Row):
    fundCode: str
    date: str
    nav: float | None = Field(default=None, description="单位净值，元")
    navAcc: float | None = Field(default=None, description="累计净值，元")


class AdjustedNavRow(Row):
    fundCode: str
    date: str
    navAdj: float | None = None


class FundRow(Row):
    fundCode: str
    fundName: str | None = None
    establishDate: str | None = None
    listDate: str | None = None


class DividendRow(Row):
    fundCode: str
    exDividendDate: str


class SplitRow(Row):
    fundCode: str
    splitExDate: str
    splitRatio: float | None = None


class ReturnRow(Row):
    fundCode: str
    return1m: float | None = Field(default=None, description="区间收益，百分数")
    return3m: float | None = None
    return6m: float | None = None
    return1y: float | None = None
    return3y: float | None = None
    returnYtd: float | None = None


class StockHoldingRow(Row):
    fundCode: str
    stockCode: str | None = None
    stockName: str | None = None
    holdingShares: float | None = Field(default=None, description="股，由源数据万股乘10000")
    marketValue: float | None = Field(default=None, description="元，由源数据万元乘10000")
    navRatio: float | None = Field(default=None, description="披露持仓占净值比例，百分数")


class BondHoldingRow(Row):
    fundCode: str
    bondName: str | None = None
    marketValue: float | None = Field(default=None, description="元，由源数据万元乘10000")
    weightNavPct: float | None = Field(default=None, description="披露债券持仓占净值比例，百分数")


class CurrentManagerRow(Row):
    fundCode: str
    fundManagerName: str | None = None
    employmentBeginDate: str | None = None
    tenureReturn: float | None = Field(default=None, description="任职段回报，百分数")


class ManagerRow(Row):
    fundCode: str
    fundManagerName: str | None = None
    returnAnn: float | None = Field(default=None, description="按完整参照文档定义为任职收益，百分数，不因字段名 Ann 而年化")
    endDate: str | None = None
    workingDays: str | None = None
    employmentStatus: int


class PriceRow(Row):
    stockCode: str
    date: str
    prevClosePrice: float | None = None
    openPrice: float | None = None
    highPrice: float | None = None
    lowPrice: float | None = None
    closePrice: float | None = None
    volume: float | None = Field(default=None, description="成交量，股，由源数据手数乘100")
    amount: float | None = Field(default=None, description="成交额，元，由源数据千元乘1000")


T = TypeVar("T", bound=Row)


class ListResponse(BaseModel, Generic[T]):
    code: int = 0
    message: str = "ok"
    data: list[T]


class PageResponse(ListResponse[T], Generic[T]):
    pageNum: int
    pageSize: int
    totalCount: int


class BooleanResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: bool


class KeyCreate(RequestModel):
    name: str = Field(min_length=1, max_length=80)


class KeyRotate(RequestModel):
    grace_hours: int = Field(default=24, ge=0, le=168)
