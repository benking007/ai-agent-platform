"""Verified field subsets preserve reference names, units and response outer shape."""
from datetime import date
from decimal import Decimal
from pydantic import ValidationError
from .errors import APIError
from .registry import EXPANSIONS


def date_text(value):
    if value is None:
        return None
    raw = str(value)
    if len(raw) == 8 and raw.isdigit():
        raw = raw[:4] + "-" + raw[4:6] + "-" + raw[6:]
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError as exc:
        raise APIError(503, 50302, "数据服务日期格式不符合合同") from exc


def scaled(value,factor):
    if value is None:return None
    if isinstance(value,bool):raise APIError(503,50302,"数据单位不符合合同")
    number=Decimal(str(value))*Decimal(factor)
    if not number.is_finite():raise APIError(503,50302,"数据单位不符合合同")
    return float(number)


def source_params(op, request):
    for expansion in EXPANSIONS:
        handler = getattr(expansion, "source_params", None)
        result = handler(op, request) if handler else None
        if result is not None:
            return result
    values = request.model_dump(mode="json", exclude_none=True)
    params = {"page": values.get("pageNum", 1), "page_size": values.get("pageSize", 100)}
    for external, internal in (("fundCode", "fund_code"), ("stockCode", "stock_code"),
                               ("beginDate", "start_date"), ("endDate", "end_date")):
        if external in values:
            params[internal] = values[external]
    for external, internal in (("fundCodes", "fund_codes"), ("stockCodes", "stock_codes")):
        if external in values:
            params[internal] = ",".join(values[external])
    if "tDate" in values:
        params.update(start_date=values["tDate"], end_date=values["tDate"], market="SH")
    if op.mapper in {"dividend", "split"}:
        params["event_type"] = "div" if op.mapper == "dividend" else "split"
    if op.mapper in {"stock_holding", "bond_holding"}:
        params["holding_type"] = "stock" if op.mapper == "stock_holding" else "bond"
    if op.mapper == "current_manager":
        params["is_current"] = 1
    return params


def project(mapper, row):
    for expansion in EXPANSIONS:
        handler = getattr(expansion, "project", None)
        result = handler(mapper, row) if handler else None
        if result is not None:
            return result
    code = row.get("fund_code") or row.get("code")
    stock = row.get("ts_code") or row.get("symbol") or row.get("stock_code") or row.get("code") or ""
    if mapper == "stock":
        exch = row.get("market") or (str(stock).rsplit(".", 1)[1].upper() if "." in str(stock) else None)
        if not exch:
            raise ValueError("Missing market/exchangeCode on stock master row")
        return {"stockCode": stock.split(".")[0], "stockName": row.get("name"), "exchangeCode": exch,
                "boardName": row.get("list_board"), "listDate": date_text(row.get("list_date")),
                "delistDate": date_text(row.get("delist_date")), "stockType": "A股"}
    if mapper == "nav":
        return {"fundCode": code, "date": date_text(row.get("trade_date")), "nav": row.get("nav"), "navAcc": row.get("acc_nav")}
    if mapper == "adjusted_nav":
        return {"fundCode": code, "date": date_text(row.get("trade_date")), "navAdj": row.get("adj_nav")}
    if mapper == "fund":
        return {"fundCode": code, "fundName": row.get("name") or row.get("fund_name"),
                "establishDate": date_text(row.get("establish_date") or row.get("found_date")), "listDate": date_text(row.get("list_date"))}
    if mapper == "dividend":
        return {"fundCode": code, "exDividendDate": date_text(row.get("ex_date"))}
    if mapper == "split":
        return {"fundCode": code, "splitExDate": date_text(row.get("ex_date")), "splitRatio": row.get("split_ratio")}
    if mapper == "returns":
        return {"fundCode": code, **{public: row.get(private) for public, private in (
            ("return1m", "return_1m"), ("return3m", "return_3m"), ("return6m", "return_6m"),
            ("return1y", "return_1y"), ("return3y", "return_3y"), ("returnYtd", "return_ytd"))}}
    if mapper == "stock_holding":
        return {"fundCode": code, "stockCode": row.get("asset_code"), "stockName": row.get("asset_name"), "navRatio": row.get("hold_ratio"),
                "holdingShares": scaled(row.get("hold_amount"),10000),
                "marketValue": scaled(row.get("hold_market_value"),10000)}
    if mapper == "bond_holding":
        return {"fundCode": code, "bondName": row.get("asset_name"), "weightNavPct": row.get("hold_ratio"),
                "marketValue": scaled(row.get("hold_market_value"),10000)}
    if mapper == "current_manager":
        return {"fundCode": code, "fundManagerName": row.get("managers"), "employmentBeginDate": date_text(row.get("start_date")), "tenureReturn": row.get("tenure_return")}
    if mapper == "manager":
        return {"fundCode": code, "fundManagerName": row.get("managers"), "returnAnn": row.get("tenure_return"),
                "endDate": date_text(row.get("end_date")), "workingDays": str(row["tenure_days"]) if row.get("tenure_days") is not None else None,
                "employmentStatus": int(row.get("is_current") in (1, True, "1"))}
    if mapper == "price":
        return {"stockCode": stock.split(".")[0], "date": date_text(row.get("trade_date")),
                "prevClosePrice": row.get("pre_close"), "openPrice": row.get("open"), "highPrice": row.get("high"),
                "lowPrice": row.get("low"), "closePrice": row.get("close"),
                "volume": scaled(row.get("vol"),100),
                "amount": scaled(row.get("amount"),1000)}
    raise APIError(503, 50302, "接口映射尚未就绪")


def map_page(op, request, body):
    for expansion in EXPANSIONS:
        handler = getattr(expansion, "map_response", None)
        result = handler(op, request, body) if handler else None
        if result is not None:
            return result
    if (not isinstance(body, dict) or not isinstance(body.get("items"), list)
            or type(body.get("total")) is not int or body["total"] < 0):
        raise APIError(503, 50302, "数据服务分页格式不符合合同")
    expected_source = "ifund" if op.upstream == "ifund" else {"stock": "core_instruments", "calendar": "core_trade_calendar"}.get(op.mapper, "market")
    if (body.get("source") != expected_source or body.get("page") != getattr(request, "pageNum", 1)
            or body.get("page_size") != getattr(request, "pageSize", 100)
            or body["total"] < len(body["items"])):
        raise APIError(503, 50302, "数据服务来源或分页不符合合同")
    if len(body["items"]) > getattr(request, "pageSize", 100):
        raise APIError(503, 50302, "数据服务返回超出分页限制")
    if op.mapper == "calendar":
        if body["total"] != 1 or len(body["items"]) != 1:
            raise APIError(503, 50301, "当前交易日历尚未覆盖该日期")
        row = body["items"][0]
        value = row.get("is_trade_day")
        if (date_text(row.get("trade_date")) != request.tDate.isoformat()
                or type(value) not in {int, str, bool} or value not in (0, 1, "0", "1", True, False)):
            raise APIError(503, 50302, "交易日历数据不符合合同")
        return {"code": 0, "message": "ok", "data": str(value) in {"True", "1"}}
    if not op.paginated and body["total"] != len(body["items"]):
        raise APIError(503, 50302, "本次查询超出接口返回范围，请缩小标的范围")
    if body["items"] and op.mapper in {"stock_holding", "bond_holding"}:
        units = body.get("units") or {}
        if units.get("hold_market_value") != "10k_CNY" or units.get("hold_amount") != "10k_shares":
            raise APIError(503, 50302, "持仓数据单位不符合合同")
    rows = []
    fund_codes = set(getattr(request, "fundCodes", None) or [getattr(request, "fundCode", None)])
    raw_stock_req = [c for c in (getattr(request, "stockCodes", None) or [getattr(request, "stockCode", "")]) if c]
    stock_codes = {code.split(".")[0] for code in raw_stock_req}
    suffixed_pairs = {(code.split(".")[0], code.split(".")[1].upper()) for code in raw_stock_req if "." in code}
    bare_requested = {code for code in raw_stock_req if "." not in code}
    seen_bare_markets: dict[str, set[str]] = {}
    try:
        for row in body["items"]:
            if not isinstance(row, dict):
                raise APIError(503, 50302, "数据服务返回不符合合同")
            item = op.row.model_validate(project(op.mapper, row))
            if getattr(item, "fundCode", None) and None not in fund_codes and item.fundCode not in fund_codes:
                raise APIError(503, 50302, "返回的基金与请求不一致")
            if getattr(item, "stockCode", None) and raw_stock_req and op.mapper in {"stock", "price"}:
                if item.stockCode not in stock_codes:
                    raise APIError(503, 50302, "返回的股票与请求不一致")
                row_sym = str(row.get("symbol") or row.get("ts_code") or "")
                row_mkt = str(row.get("market") or (row_sym.rsplit(".", 1)[1] if "." in row_sym else "")).upper()
                if item.stockCode in {p[0] for p in suffixed_pairs} and item.stockCode not in bare_requested:
                    if not row_mkt or (item.stockCode, row_mkt) not in suffixed_pairs:
                        raise APIError(503, 50302, "返回的股票市场与请求不一致")
                if item.stockCode in bare_requested and row_mkt and op.mapper == "stock":
                    mkts = seen_bare_markets.setdefault(item.stockCode, set())
                    mkts.add(row_mkt)
                    if len(mkts) > 1:
                        raise APIError(400, 40001, f"股票代码 {item.stockCode} 在多市场同时存在，请带交易所后缀查询")
            rows.append(item.model_dump(mode="json", exclude_none=True))
    except (ValidationError, ValueError, TypeError) as exc:
        raise APIError(503, 50302, "数据服务字段不符合合同") from exc
    result = {"code": 0, "message": "ok", "data": rows}
    if op.paginated:
        result.update(pageNum=getattr(request, "pageNum", 1), pageSize=getattr(request, "pageSize", 100), totalCount=body["total"])
    return result
