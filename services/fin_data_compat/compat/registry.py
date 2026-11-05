"""Reviewed runtime bindings and the complete reference directory share identities."""
from dataclasses import dataclass, replace
from functools import lru_cache
import json
from pathlib import Path

from pydantic import BaseModel
from . import contracts as c

PREFIX = "/api/compat/v1"
MAPPING_VERSION = "3"


@dataclass(frozen=True)
class Operation:
    id: str
    name: str
    path: str
    upstream: str
    source_path: str
    mapper: str
    request: type[BaseModel]
    row: type[BaseModel] | None
    method: str = "POST"
    paginated: bool = True
    response_model: type[BaseModel] | None = None
    coverage: str = "partial"
    description: str = "仅支持本页已实现 schema 中列出的字段及筛选条件，其余参照字段尚未开放。"

    @property
    def reference_entry(self):
        return next(row for row in reference()["operations"]
                    if (row["method"], row["path"]) == (self.method, self.path))

    @property
    def category(self):
        return self.reference_entry["categoryPath"][0]

    @property
    def response(self):
        if self.response_model is not None:
            return self.response_model
        if self.mapper == "calendar":
            return c.BooleanResponse
        return c.PageResponse[self.row] if self.paginated else c.ListResponse[self.row]


OPERATIONS = [
    Operation("get_stock_basic_info", "股票基本信息", "/stock/basic-info", "findata", "/stock/basic-info", "stock", c.StockRequest, c.StockRow),
    Operation("is_trade_date", "是否为交易日", "/trade-calender/cn/is-trade-date", "findata", "/calendar", "calendar", c.CalendarRequest, None, "GET", False,
              coverage="full", description="使用实际上海市场交易日历返回布尔值，日期覆盖缺失返回50301。"),
    Operation("list_stock_unadjusted_quotes", "股票未复权日行情", "/stock/unadjusted-quotes", "findata", "/stock/daily", "price", c.StockWindowRequest, c.PriceRow),
    Operation("list_fund_nav_history", "基金历史净值", "/fund/nav/history", "ifund", "/fund/nav", "nav", c.WindowRequest, c.NavRow,
              description="支持已确认类型的非货币基金单位与累计净值。货币基金万份收益不作为单位净值，未核验类型返回 50301。"),
    Operation("list_fund_adj_navs", "基金历史复权净值", "/fund/adjusted-navs", "ifund", "/fund/nav", "adjusted_nav", c.WindowRequest, c.AdjustedNavRow,
              description="支持已确认类型的非货币基金复权净值，未核验类型返回 50301。"),
    Operation("get_fund_basic_info", "基金基本信息", "/fund/basic-info", "ifund", "/fund/basic-info", "fund", c.FundRequest, c.FundRow),
    Operation("list_fund_all", "全市场基金列表", "/fund/all", "ifund", "/fund/list", "fund", c.PageRequest, c.FundRow),
    Operation("list_fund_dividend_distributions", "基金分红", "/fund/dividend", "ifund", "/fund/events", "dividend", c.WindowRequest, c.DividendRow,
              description="支持已存分红事件的基金代码和除息日；税前税后金额及公告日期尚未验证，不返回推断值。"),
    Operation("list_fund_share_splits", "基金拆分折算", "/funds/share-splits", "ifund", "/fund/events", "split", c.WindowRequest, c.SplitRow),
    Operation("list_fund_return_rate", "基金回报率", "/fund/return-rate", "ifund", "/fund/returns", "returns", c.FundSelector, c.ReturnRow, paginated=False),
    Operation("list_fund_portfolio_stock_holdings", "基金的持仓股票", "/fund/portfolio-stock-holdings", "ifund", "/fund/holdings", "stock_holding", c.SingleFundRequest, c.StockHoldingRow,
              description="支持最新已披露持仓的代码、名称、数量、市值和占净值比例，数量与市值从万股、万元换算。"),
    Operation("list_fund_portfolio_bond_holdings", "基金的持仓债券", "/fund/portfolio-bond-holdings", "ifund", "/fund/holdings", "bond_holding", c.SingleFundRequest, c.BondHoldingRow),
    Operation("list_fund_current_manager_returns", "基金的现任基金经理及回报", "/fund/current-manager-returns", "ifund", "/fund/manager-tenure", "current_manager", c.FundSelector, c.CurrentManagerRow, paginated=False),
    Operation("list_fund_mgr_perf", "基金经理任职收益", "/fund-manager/performance", "ifund", "/fund/manager-tenure", "manager", c.FundSelector, c.ManagerRow, paginated=False),
]

# Domain modules own their verified schemas and mappings, while this registry
# remains the one place that publishes method/path bindings.
from . import calendar_expansion, market_expansion, fund_expansion, financial_expansion, search_expansion

EXPANSIONS = [calendar_expansion, market_expansion, fund_expansion, financial_expansion, search_expansion]
for expansion in EXPANSIONS:
    overrides = getattr(expansion, "OVERRIDES", {})
    OPERATIONS = [replace(op, **overrides.get(op.id, {})) for op in OPERATIONS]
    OPERATIONS.extend(Operation(**spec) for spec in expansion.OPERATIONS)


@lru_cache(maxsize=1)
def reference():
    source = Path(__file__).resolve().parents[1] / "contracts" / "reference_catalog.json"
    return json.loads(source.read_text())


def example_for(op):
    fields = op.request.model_fields
    example = {}
    if "pageNum" in fields:
        example.update(pageNum=1, pageSize=100)
    if "fundCode" in fields:
        example["fundCode"] = "110011"
    if "stockCode" in fields:
        example["stockCode"] = "000001.SZ"
    if "beginDate" in fields and "stockCode" in fields:
        example.update(beginDate="2026-01-05", endDate="2026-01-09")
        if op.mapper.startswith("financial_"):
            example.update(beginDate="2025-01-01", endDate="2025-12-31")
    if "stockCodes" in fields and "stockCode" not in fields:
        example["stockCodes"] = ["00700.HK"]
    if "indexCode" in fields:
        example["indexCode"] = "000300.SH"
    if op.request is c.CalendarRequest:
        example = {"tDate": "2026-01-05"}
    if "cycle" in fields:
        example["cycle"] = "Y1"
    if "tradeDate" in fields:
        example["tradeDate"] = "2026-01-05"
    if "type" in fields and "key" in fields:
        example.update(type="11", key="茅台")
    return example


def operation_info(seed, *, detail=False):
    op = next((op for op in OPERATIONS if (op.method, op.path) == (seed["method"], seed["path"])), None)
    info = {"id": seed["id"], "number": seed["number"], "operationId": seed["operationId"],
            "name": seed["title"] or seed["operationId"], "category": seed["categoryPath"][0],
            "categoryPath": seed["categoryPath"], "method": seed["method"], "path": PREFIX + seed["path"],
            "status": "available" if op else "unavailable", "coverage": ("完整" if op.coverage == "full" else "部分") if op else "未实现",
            "source": op.upstream if op else None, "level": seed["level"], "mappingVersion": MAPPING_VERSION,
            "description": seed["description"], "implementationNote": op.description if op else "尚未发布，调用返回 40401。",
            "has_detail": True, "example": example_for(op) if op else None}
    if detail:
        info.update(requestSchema=op.request.model_json_schema() if op else seed["requestSchema"],
                    responseSchema=op.response.model_json_schema() if op else seed["responseSchema"],
                    referenceRequestSchema=seed["requestSchema"], referenceResponseSchema=seed["responseSchema"],
                    parameters=seed["parameters"], requestFields=seed["requestFields"], responseFields=seed["responseFields"],
                    requestExamples=seed["requestExamples"], responseExamples=seed["responseExamples"], sourceWarnings=seed["sourceWarnings"])
    return info


def catalog():
    ref = reference()
    return {"version": MAPPING_VERSION, "operations": [operation_info(seed) for seed in ref["operations"]],
            "reference_total": len(ref["operations"]), "imported_reference_operations": len(ref["operations"]),
            "categoryCounts": ref["categoryCounts"], "available_operations": len(OPERATIONS),
            "sourceSha256": ref["sourceSha256"], "coverage_note": "完整参照目录已导入；已实现接口当前提供明确标注的字段和筛选子集。"}


def catalog_detail(operation_id):
    entries = reference()["operations"]
    for item in entries:
        if item["id"] == operation_id:
            return operation_info(item, detail=True)
    # The supplied reference reuses some operation IDs for different APIs.
    # Those pages remain individually addressable by their stable api-NNN ID.
    matches = [item for item in entries if item["operationId"] == operation_id]
    if len(matches) != 1:
        return None
    return operation_info(matches[0], detail=True)
