"""Verified second-batch fund subsets and richer existing fund contracts.

OPERATIONS contains constructor arguments for registry.Operation, deliberately
avoiding an import back into the registry. OVERRIDES contains replacements for
existing bindings. These are partial contracts; absent source facts remain
absent rather than being inferred from an unrelated snapshot.
"""
from datetime import date
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Literal

from pydantic import Field

from . import contracts as c
from .errors import APIError


class ManagerRequest(c.FundSelector):
    managerName: str | None = Field(default=None, min_length=1, max_length=80)
    employmentStatus: int | None = Field(default=None, strict=True, ge=0, le=1)


class ManagerBasicRequest(c.FundSelector):
    isIncumbent: int | None = Field(default=None, strict=True, ge=0, le=1)


class FundRow(c.FundRow):
    fundType: Literal[0, 1, 2, 3, 4, 5, 6, 7, 8, 9] | None = None
    isQdii: Literal[0, 1] | None = None
    isFof: Literal[0, 1] | None = None
    exchangeCode: Literal["SH", "SZ", "BJ"] | None = None
    listStatus: Literal["0", "1", "5"] | None = None
    delistDate: str | None = None
    expireDate: str | None = None
    custodianName: str | None = None
    investmentObjective: str | None = None
    managementCompanyName: str | None = None
    fundNameFull: str | None = None
    investmentStrategy: str | None = None


class AllFundRow(FundRow):
    # The complete reference uses one-letter exchange codes for this API only.
    exchangeCode: Literal["S", "Z", "B"] | None = None


class NavRow(c.NavRow):
    fundName: str | None = None


class AdjustedNavRow(c.AdjustedNavRow):
    fundName: str | None = None


class ReturnRow(c.ReturnRow):
    fundName: str | None = None


class ManagerRow(c.ManagerRow):
    fundName: str | None = None


class CurrentManagerRow(c.CurrentManagerRow):
    fundName: str | None = None


class CategoryRow(c.Row):
    fundCode: str
    fundName: str | None = None
    fundTypeL1Code: Literal[1, 2, 3, 4, 5, 6, 8]
    fundTypeL1Name: str


class FeeRow(c.Row):
    fundCode: str
    fundName: str | None = None
    dataSource: str | None = None
    chargeCategoryDesc: str
    chargeRateMin: float
    chargeRateMax: float
    chargeUnit: Literal[6] = Field(default=6, description="费率单位为百分数，1.2 表示1.2%")


class ListingRow(c.Row):
    fundCode: str
    fundName: str | None = None
    issueStartDate: str | None = None
    parValue: float | None = None
    subscribeOpenDate: str | None = None
    redeemOpenDate: str | None = None
    managementFee: float | None = Field(default=None, description="固定管理费率，百分数")
    custodyFee: float | None = Field(default=None, description="固定托管费率，百分数")


class ManagerBasicRow(c.Row):
    fundCode: str
    fundName: str | None = None
    fundManagerName: str = Field(min_length=1, description="原始任职段姓名；共管段保留完整组名，不拆成个人履历")
    isIncumbent: Literal[0, 1]
    startDate: str | None = None
    endDate: str | None = None


class ShareRow(c.Row):
    fundCode: str
    fundName: str | None = None
    endDate: str
    dataSource: Literal[7] = Field(default=7, description="截止时点")
    dataSourceDesc: str = "截止时点"
    endShare: float = Field(ge=0, description="该主代码角色的时点基金份额，份；源万份乘10000")


class PerformanceRow(c.Row):
    fundCode: str
    fundName: str | None = None
    returnSinceInception: float | None = None
    returnYtd: float | None = None
    return1m: float | None = None
    return3m: float | None = None
    return6m: float | None = None
    return1y: float | None = None
    return3y: float | None = None
    return5y: float | None = None
    volatilityAnn1y: float | None = Field(default=None, description="年化波动率，百分数")
    volatilityAnn3y: float | None = None
    volatilityAnn5y: float | None = None
    sharpeRatio1y: float | None = Field(default=None, description="年化夏普比率，无量纲")
    sharpeRatio3y: float | None = None
    sharpeRatio5y: float | None = None
    maxDrawdown1y: float | None = Field(default=None, description="最大回撤，百分数")
    maxDrawdown3y: float | None = None
    maxDrawdown5y: float | None = None


def _spec(operation, name, path, source_path, mapper, request, row, description, *, paginated=True):
    return dict(id=operation, name=name, path=path, upstream="ifund", source_path=source_path,
                mapper=mapper, request=request, row=row, description=description, paginated=paginated,
                coverage="partial")


OPERATIONS = [
    _spec("get_fund_categories", "基金分类", "/fund/categories", "/fund/reference-categories",
          "fundx_category", c.FundSelector, CategoryRow,
          "依据主档实际基金类型映射参照一级分类；不推断二三级分类、投资类型或历史分类。", paginated=False),
    _spec("list_fund_fee_structures", "基金费率", "/fund/fee-structures", "/fund/reference-fees",
          "fundx_fee", c.FundRequest, FeeRow,
          "当前已存管理、托管、销售服务固定费率，每种费用一行，min=max、单位为%。不提供历史发布日期筛选、阶梯费率、币种或执行状态。"),
    _spec("get_fund_listings_record", "基金发行上市", "/fund/listings-record", "/fund/reference-listings",
          "fundx_listing", c.FundSelector, ListingRow,
          "支持已存发行起始日、面值、日常申赎开放日和固定管理/托管费。发行实际份额不冒充募集目标；不提供公告日、募集结果或历史查询。", paginated=False),
    _spec("get_fund_manager_basic_info", "基金经理基本信息", "/fund-manager/basic-info", "/fund/manager-tenure",
          "fundx_manager_basic", ManagerBasicRequest, ManagerBasicRow,
          "支持基金任职段原始姓名、起止日期和在任筛选；共管段保留组名。个人编号、学历、生日、性别、履历和公告日期尚未开放。", paginated=False),
    _spec("list_fund_shares", "基金份额变动", "/fund/shares-changes", "/fund/reference-shares",
          "fundx_shares", c.WindowRequest, ShareRow,
          "仅支持主档唯一ts_code角色的真实时点期末份额（份）及日期；不推断期初、申赎、转换、分红或合并披露分量。"),
    _spec("get_fund_performance_attribution", "归因分析", "/fund/performance-attribution", "/fund/reference-performance",
          "fundx_performance", c.FundSelector, PerformanceRow,
          "提供已有区间收益、1/3/5年年化波动、夏普和最大回撤当前快照，不能用于PIT时点回测；收益/波动/回撤为百分数。未推断alpha、择时、选股归因及缺乏原始测量日期的统计截止日。", paginated=False),
]


OVERRIDES = {
    "list_fund_portfolio_stock_holdings": dict(request=c.FundRequest,
        description="单只或批量基金逐只取实际最新披露期，保持原始万股/万元至股/元转换，全局排序、计数和分页。任一基金无持仓披露则拒绝。不同基金最新报告期可不同，内部源元信息明确逐基金季度，不冒充共同报告期。"),
    "list_fund_portfolio_bond_holdings": dict(request=c.FundRequest,
        description="单只或批量基金逐只取实际最新债券披露期，金额元；全局计数和分页，不拿股票持仓代替债券披露。任一基金无披露则拒绝。"),
    "get_fund_basic_info": dict(row=FundRow, mapper="fundx_fund"),
    "list_fund_all": dict(row=AllFundRow, mapper="fundx_fund_all"),
    "list_fund_nav_history": dict(row=NavRow, mapper="fundx_nav"),
    "list_fund_adj_navs": dict(row=AdjustedNavRow, mapper="fundx_adjusted_nav"),
    "list_fund_return_rate": dict(row=ReturnRow, mapper="fundx_returns"),
    "list_fund_mgr_perf": dict(request=ManagerRequest, row=ManagerRow, mapper="fundx_manager",
                               description="真实基金任职段收益；managerName精确匹配原始姓名字段（共管时为组名），employmentStatus筛选在分页前执行。"),
    "list_fund_current_manager_returns": dict(row=CurrentManagerRow, mapper="fundx_current_manager"),
}


def _date(value):
    if value is None or value == "":
        return None
    text = str(value)
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError as exc:
        raise APIError(503, 50302, "基金数据日期不符合合同") from exc


def _category(value):
    exact = {"股票型": (1, "股票型"), "指数型-股票": (1, "股票型"), "指数型-固收": (2, "债券型"),
             "商品型": (4, "商品型"), "商品型-其他": (4, "商品型")}
    if value in exact:
        return exact[value]
    for prefix, label, code in (("债券型", "债券型", 2), ("QDII", "QDII", 3),
                                ("混合型", "混合型", 5), ("货币型", "货币型", 6), ("FOF", "FOF", 8)):
        if value == prefix or (isinstance(value, str) and value.startswith(prefix + "-")):
            return code, label
    raise APIError(503, 50301, "基金分类尚未通过当前分类口径核验")


def _number(value):
    if isinstance(value, bool):
        raise APIError(503, 50301, "基金数值尚未通过当前数据口径核验")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise APIError(503, 50301, "基金数值尚未通过当前数据口径核验") from exc
    if not isfinite(number):
        raise APIError(503, 50301, "基金数值尚未通过当前数据口径核验")
    return number


def _scaled(value, multiplier):
    _number(value)
    try:
        return _number(Decimal(str(value))*multiplier)
    except InvalidOperation as exc:
        raise APIError(503, 50301, "基金数值单位换算未通过核验") from exc


def _facts(values, fields):
    if not any(values.get(field) is not None for field in fields):
        raise APIError(503, 50301, "当前基金记录尚无可提供的对应指标")
    for field in fields:
        if values.get(field) is not None:
            values[field] = _number(values[field])
    return values


def _status(value):
    if type(value) is int and value in (0, 1):
        return value
    if type(value) is str and value in ("0", "1"):
        return int(value)
    raise APIError(503, 50301, "基金经理任职状态尚未核验")


def source_params(op, request):
    if not op.mapper.startswith("fundx_"):
        return None
    values = request.model_dump(mode="json", exclude_none=True)
    params = {"page": values.get("pageNum", 1), "page_size": values.get("pageSize", 100)}
    for outer, inner in (("fundCode", "fund_code"), ("beginDate", "start_date"), ("endDate", "end_date"),
                         ("managerName", "manager_name"), ("employmentStatus", "is_current"),
                         ("isIncumbent", "is_current")):
        if outer in values:
            params[inner] = values[outer]
    if "fundCodes" in values:
        params["fund_codes"] = ",".join(values["fundCodes"])
    if op.mapper == "fundx_current_manager":
        params["is_current"] = 1
    return params


def project(mapper, row):
    if not mapper.startswith("fundx_"):
        return None
    base = {"fundCode": row.get("fund_code") or row.get("code"), "fundName": row.get("fund_name") or row.get("name")}
    if mapper in {"fundx_fund", "fundx_fund_all"}:
        classification = row.get("type")
        try:
            level, _ = _category(classification)
        except APIError:
            level = None
        suffix = str(row.get("ts_code") or "").split(".")[-1]
        exchange = suffix if row.get("market") == "E" and suffix in {"SH", "SZ", "BJ"} else None
        if mapper == "fundx_fund_all" and exchange:
            exchange = {"SH": "S", "SZ": "Z", "BJ": "B"}[exchange]
        return {**base, "fundName": row.get("name") or row.get("fund_name"),
                "establishDate": _date(row.get("establish_date") or row.get("found_date")),
                "listDate": _date(row.get("list_date")), "delistDate": _date(row.get("delist_date")),
                "expireDate": _date(row.get("due_date")), "exchangeCode": exchange,
                "listStatus": {"I": "0", "L": "1", "D": "5"}.get(row.get("status")),
                "fundType": {"公司型封闭式": 0, "契约型封闭式": 1, "契约型开放式": 2,
                             "ETF": 4, "LOF": 5, "ETF联接基金": 9}.get(row.get("fund_category")),
                "isQdii": int(level == 3) if level is not None else None,
                "isFof": int(level == 8 or classification == "QDII-FOF") if level is not None else None,
                "custodianName": row.get("custodian") or row.get("custodian_bank"),
                "managementCompanyName": row.get("management") or row.get("fund_company"),
                "fundNameFull": row.get("fund_full_name"), "investmentObjective": row.get("invest_target"),
                "investmentStrategy": row.get("invest_strategy")}
    if mapper in {"fundx_nav", "fundx_adjusted_nav"}:
        values = {"date": _date(row.get("trade_date"))}
        values.update({"nav": row.get("nav"), "navAcc": row.get("acc_nav")} if mapper == "fundx_nav"
                      else {"navAdj": row.get("adj_nav")})
        _facts(values, ("nav", "navAcc") if mapper == "fundx_nav" else ("navAdj",))
        return {**base, **values}
    if mapper in {"fundx_returns", "fundx_performance"}:
        periods = ("1m", "3m", "6m", "1y", "3y", "ytd")
        if mapper == "fundx_performance":
            periods = (*periods, "5y", "since_inception")
        names = {"ytd": "Ytd", "since_inception": "SinceInception"}
        values = {"return" + names.get(period, period): row.get("return_" + period) for period in periods}
        if mapper == "fundx_performance":
            for private, public in (("volatility", "volatilityAnn"), ("sharpe", "sharpeRatio"),
                                    ("max_drawdown", "maxDrawdown")):
                values.update({public + period: row.get(private + "_" + period) for period in ("1y", "3y", "5y")})
        _facts(values, tuple(values))
        return {**base, **values}
    if mapper == "fundx_category":
        code, name = _category(row.get("type"))
        return {**base, "fundTypeL1Code": code, "fundTypeL1Name": name}
    if mapper == "fundx_fee":
        fee = row.get("fee_percent")
        if fee is None or _number(fee) < 0:
            raise APIError(503, 50301, "基金费率尚未通过当前数据口径核验")
        return {**base, "dataSource": row.get("source"), "chargeCategoryDesc": row.get("fee_kind"),
                "chargeRateMin": fee, "chargeRateMax": fee, "chargeUnit": 6}
    if mapper == "fundx_listing":
        values = {"issueStartDate": _date(row.get("issue_date")), "parValue": row.get("par_value"),
                  "subscribeOpenDate": _date(row.get("purchase_start_date")),
                  "redeemOpenDate": _date(row.get("redemption_start_date")),
                  "managementFee": row.get("management_fee"), "custodyFee": row.get("custodian_fee")}
        if not any(value is not None for value in values.values()):
            raise APIError(503, 50301, "当前基金记录尚无可提供的发行事实")
        for name in ("parValue", "managementFee", "custodyFee"):
            if values[name] is not None:
                values[name] = _number(values[name])
        return {**base, **values}
    if mapper == "fundx_shares":
        if row.get("share_unit") != "10k_shares" or row.get("share_type") != "fund_total" or row.get("source_field") != "fd_share":
            raise APIError(503, 50301, "基金份额尚未通过当前数据口径核验")
        return {**base, "endDate": _date(row.get("trade_date")), "endShare": _scaled(row.get("share_value"), 10000),
                "dataSource": 7, "dataSourceDesc": "截止时点"}
    if mapper in {"fundx_manager", "fundx_current_manager", "fundx_manager_basic"}:
        current = _status(row.get("is_current"))
        values = {"fundManagerName": row.get("managers")}
        if not values["fundManagerName"] or not str(values["fundManagerName"]).strip():
            raise APIError(503, 50301, "基金经理任职记录尚无可提供的姓名")
        performance = row.get("tenure_return")
        if performance is not None:
            performance = _number(performance)
        if mapper == "fundx_manager_basic":
            values.update(isIncumbent=int(current), startDate=_date(row.get("start_date")), endDate=_date(row.get("end_date")))
        elif mapper == "fundx_manager":
            days = row.get("tenure_days")
            if days is not None and (isinstance(days, bool) or not str(days).isdigit()):
                raise APIError(503, 50301, "基金经理任职天数尚未核验")
            values.update(returnAnn=performance, endDate=_date(row.get("end_date")),
                          workingDays=str(days) if days is not None else None,
                          employmentStatus=int(current))
        else:
            values.update(employmentBeginDate=_date(row.get("start_date")), tenureReturn=performance)
        return {**base, **values}
    return None
