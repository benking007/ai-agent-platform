"""Remaining frozen fund contracts backed by versioned, verified products.

Historical/issuer/licensed datasets have an offline ingest gate. A missing
verified source window produces 50301, never a made-up successful empty page.
The comparison vendor is not consulted by this module or its source workers.
"""
from datetime import date
import json
import hashlib
import math
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, create_model, model_validator

from .catalog_source import reference_catalog
from .errors import APIError

_REFERENCE = reference_catalog()
REFERENCE = {item["number"]: item for item in _REFERENCE["operations"] if 223 <= item["number"] <= 274}
EXISTING = {232, 233, 235, 236, 237, 239, 243, 245, 246, 249, 250, 253, 256, 257, 258, 261, 266}
MARKET = {224, 225, 226, 227, 228, 229, 230}
NATIVE_COLLECTION = {223, 231, 240, 247, 252, 254, 255, 259, 271, 272, 273,
                     238, 241, 244, 248, 251, 262, 264, 265, 268, 269, 270, 274}
_IDENTITY = {"fundCode", "fundId", "fundName", "fundManagerName", "fundManagerCode", "date", "publishDate",
             "reportDate", "reportPeriodEnd", "endDate", "startDate", "dataTime", "sysTime",
             "benchmarkIndexCode", "benchmarkIndexName", "industryCode", "industryName", "conceptCode", "conceptName"}


REQUIRED_MEASURES = {
    226: {"currentPrice"}, 240: {"benchmarkWeightPct"}, 247: {"avgDailyProfitPer10k", "avg7dYieldAnn"},
    251: {"returnMtd", "return1m", "return3m", "return6m", "returnYtd", "return1y", "return3y", "return5y"},
    252: {"returnTenure"}, 254: {"closePrice", "chg", "changePct"},
    255: {"corr6m", "corr1y", "corr3y", "corr5y"}, 272: {"premiumRate"},
    273: {"navChangePctCurrent", "navReturnWeightedAvg", "distributableIncome", "distributableIncomePerShare",
          "navPerShareEnd", "navReturnCurrent", "profitExclFairValueChange", "navEnd", "navReturnCumulative",
          "profitCurrent", "fairValueChangeIncome", "profitPerShareWeightedAvg", "profitMarginPerShareWeightedAvg",
          "navAccAdjEnd", "totalNavEnd"},
}
REQUIRED_MEASURES[274] = REQUIRED_MEASURES[273]
REQUIRED_MEASURES.update({
    238: {"subscribeLimit", "remark"}, 241: {"description"}, 244: {"establishDate"},
    248: {"return1m", "return3m", "return6m", "return1mPeerAvg", "return3mPeerAvg", "return6mPeerAvg"},
    262: {"holdingRatioLatest"}, 264: {"holdingRatioLatest"}, 268: {"holdingRatioLatest"},
    265: {"instHoldingRatio", "retailHoldingRatio"},
    269: {"returnYtd", "marketCap"},
    270: {"nav", "navPerCreationUnit", "cashBalance", "estimatedCashComponent", "creationUnit"},
})


def _type(schema):
    kind = schema.get("type")
    if kind == "integer" and schema.get("enum") and all(isinstance(value, str) for value in schema["enum"]):
        return StrictStr
    if kind == "array":
        return list[_type(schema.get("items", {}))]
    if kind == "object":
        properties = schema.get("properties", {})
        if not properties:
            return dict[str, Any]
        required = set(schema.get("required", []))
        fields = {}
        for field, definition in properties.items():
            annotation = _type(definition)
            fields[field] = (annotation, ...) if field in required else (annotation | None, None)
        label = hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()[:12]
        return create_model("FundNested"+label, __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False),
                            **fields)
    return {"string": StrictStr, "integer": StrictInt, "number": StrictFloat | StrictInt,
            "boolean": StrictBool}.get(kind, Any)


class ProductRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @model_validator(mode="after")
    def review(self):
        values = self.model_dump(exclude_none=True)
        for single, multiple in (("fundCode", "fundCodes"), ("benchmarkIndexCode", "benchmarkIndexCodes"),
                                 ("industryCode", "industryCodes"), ("conceptCode", "conceptCodes")):
            fields = type(self).model_fields
            if single in fields and multiple in fields and (values.get(single) is None) == (values.get(multiple) is None):
                raise ValueError(f"Provide exactly one of {single}/{multiple}")
            selected = values.get(multiple) or ([values[single]] if values.get(single) else [])
            if (multiple in values and not selected) or len(selected) > 20 or len(set(selected)) != len(selected) or any(not value or len(value) > 64 for value in selected):
                raise ValueError("Invalid selector")
            if multiple == "fundCodes" and any(len(value) != 6 or not value.isascii() or not value.isdigit() for value in selected):
                raise ValueError("Fund codes must be six digits")
        for field in ("beginDate", "endDate"):
            if values.get(field) and date.fromisoformat(values[field]).isoformat() != values[field]:
                raise ValueError("Date must be YYYY-MM-DD")
        if values.get("beginDate") and values.get("endDate") and values["beginDate"] > values["endDate"]:
            raise ValueError("Date window is reversed")
        if not 1 <= values.get("pageNum", 1) <= 100000 or not 1 <= values.get("pageSize", 100) <= 500:
            raise ValueError("Invalid page bounds")
        schema = type(self).__fund_schema__
        for field, value in values.items():
            allowed = schema["properties"].get(field, {}).get("enum")
            if allowed and value not in allowed:
                raise ValueError("Invalid enum")
        return self


class ProductRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    @model_validator(mode="after")
    def material(self):
        values = self.model_dump(exclude_none=True)
        required = REQUIRED_MEASURES.get(type(self).__fund_product__, set())
        if required and not any(values.get(field) is not None for field in required):
            raise ValueError("No actual business measure")
        if not any(key not in _IDENTITY for key in values):
            raise ValueError("Identifier-only product placeholder")
        return self


def _model(name, schema, base, *, request=False):
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    fields = {}
    for field, definition in properties.items():
        annotation = _type(definition)
        if request and field in {"pageNum", "pageSize"}:
            default = 1 if field == "pageNum" else 100
        else:
            default = ... if field in required else None
        nullable = annotation | None if default is None else annotation
        fields[field] = (nullable, Field(default=default, description=definition.get("description")))
    model = create_model(name, __base__=base, **fields)
    if request:
        model.__fund_schema__ = schema
    return model


ADDITIONAL_FIELDS = {
    238: {"fundCode", "fundName", "subscribeLimit", "remark"},
    241: {"fundCode", "description"},
    244: {"fundCode", "fundName", "companyName", "companyNameFull", "establishDate"},
    248: {"fundCode", "date", "return1m", "return3m", "return6m", "return1mPeerAvg", "return3mPeerAvg", "return6mPeerAvg"},
    251: {"fundManagerName", "return1m", "return3m", "return6m", "return1y", "return3y", "return5y"},
    262: {"fundCode", "industryCode", "industryName", "holdingRatioLatest"},
    264: {"fundCode", "industryCode", "industryName", "holdingRatioLatest"},
    265: {"fundCode", "instHoldingRatio", "retailHoldingRatio"},
    268: {"fundCode", "industryCode", "industryName", "holdingRatioLatest"},
    269: {"fundCode", "stockCode", "endDate", "returnYtd", "marketCap"},
    270: {"fundCode", "fundName", "prevTradeDate", "nav", "navPerCreationUnit", "cashBalance", "estimatedCashComponent",
          "creationUnit", "subscribeShareLimit", "redeemShareLimit", "dailySubscribeLimitPerAccount",
          "dailyRedeemLimitPerAccount", "netSubscribeShareLimit", "netRedeemShareLimit", "iopvPublishDesc",
          "isIopvPublished", "isSubscribeAllowed", "isRedeemAllowed"},
    274: {"fundCode", "reportPeriodEnd", "reportType", "navPerShareEnd"},
}


MODELS, OPERATIONS = {}, []
for _number, _operation in REFERENCE.items():
    _request_schema = _operation["requestSchema"]
    if not _request_schema:
        _request_schema = {"type": "object", "properties": {item["name"]: {"type": item["type"]}
                                                            for item in _operation["parameters"]},
                           "required": [item["name"] for item in _operation["parameters"] if item["required"] == "是"]}
    _data = _operation["responseSchema"]["properties"]["data"]
    _row_schema = _data.get("items", _data) if _data.get("type") == "array" else _data
    if _number in ADDITIONAL_FIELDS:
        _row_schema = {**_row_schema, "properties": {key: value for key, value in _row_schema.get("properties", {}).items()
                                                   if key in ADDITIONAL_FIELDS[_number]},
                       "required": [key for key in _row_schema.get("required", []) if key in ADDITIONAL_FIELDS[_number]]}
    _request = _model(f"FundProduct{_number}Request", _request_schema, ProductRequest, request=True)
    _row = _model(f"FundProduct{_number}Row", _row_schema, ProductRow)
    _row.__fund_product__ = _number
    _paginated = "totalCount" in _operation["responseSchema"]["properties"]
    MODELS[_number] = (_request, _row)
    if _number in EXISTING:
        continue
    _description = ("独立采集的事实产品；未通过来源、窗口、披露期、角色与单位校验时返回50301。" if _number not in MARKET else
                    "本地受治理ETF/LOF/REIT行情；成交量股、金额元；复权锚点为查询结束日前末交易日。技术指标使用fund-ta-v1，参数与算法见基金产品方法说明，不冒充第三方算法。")
    _notes = {
        238: "仅当前申购上限(CNY元)和原始申赎状态remark；不把抓取日/状态冒充变更日期/类型。历史日期筛选未实现。",
        241: "仅当前投资范围原文description，不猜投资标的编码/比例上下限/合同生效或公告日。",
        244: "仅真实canonical基金公司外键、公司名称及成立日，不制造公司评价得分、经验阈值或规模排名。",
        248: "源定义东方财富同类平均曲线，按共同观测日计算可覆盖的1/3/6月区间收益；自然月向前取不超过7天的最近观测。无分类编码、分母人数、alpha/风险分或未知全期指标。",
        251: "独立em-current-fund-cohort-equalweight方法：唯一公开经理ID+精确姓名+当前全部在管基金同一曲线全集，计算各基金区间收益后等权，不是个人实绩；不丢缺值基金，不假造发布日期，日期筛选不支持。",
        262: "必须当前平台全部active治理基金均有新鲜行业披露快照才离线构建反查；源行业编码原样，不冒充申万。只支持最新披露NAV占比，不宣称未披露持仓或全市场基金完整。",
        264: "最新实际披露行业NAV百分比，行业码/名保持源原值（QDII可为GICS），不猜申万/中信/内部分类代码，也不把NAV分母冒充总资产分母，不伪造公告日。",
        265: "仅机构/个人持有比例当前快照；源日期角色混淆不映射公告/报告日。内部持有包含ETF联接，不能冒充员工；总份额取整不推算机构份额或户数。",
        268: "仅matchType=4最新披露NAV比；须完整平台active基金目录全部具备新鲜源快照才离线反查。其他分母/穿透/isETF未有证据的筛选返回50301。",
        269: "独立disclosed-stock-unadjusted-price-ytd-v1：最近实际已披露持仓的原始symbol确认A/HK角色，再按本年初前最近10日内收盘至最新7日内收盘计算未复权价格涨幅；不推断交易所，不含现金分红总收益，endDate为价格截止日。年内IPO无年初基准则省略YTD，改仅返回同日daily_basic原值总市值（万元×10000转元）；不猜上市首日涨幅或行业涨幅。",
        270: "SSE官方PCF头；昨净值/现金差额对应prevTradeDate，当前预估现金独立；有效交易日不冒充publishDate，历史公告日期筛选未实现。份额为份、金额元。",
        274: "精确季末NAV观测子集navPerShareEnd，来源fund_nav且nav_date必须是实际自然季度末；不把半年/全年累计利润冒充季度利润，不伪造季度财报披露日。",
    }
    if _number in _notes:
        _description += " " + _notes[_number]
    _response = (create_model(f"FundProduct{_number}Response", code=(int, 0), message=(str, "ok"), data=(_row, ...))
                 if _data.get("type") == "object" else None)
    OPERATIONS.append(dict(id=_operation["operationId"], name=_operation["title"], method=_operation["method"],
                           path=_operation["path"], upstream="findata" if _number in MARKET else "ifund",
                           source_path=f"/fund-market/{_number}" if _number in MARKET else f"/fund-products/{_number}",
                           mapper=f"fundp_{_number}", request=_request, row=_row, paginated=_paginated,
                           response_model=_response,
                           coverage="partial" if _number in MARKET | NATIVE_COLLECTION else "source_pending",
                           description=_description))

# Existing native products continue to work while their independently ingested
# richer fields are being accepted. This does not silently replace their source.
OVERRIDES = {}


def example_for(op):
    """Valid minimal selector examples; original examples sometimes violate XOR."""
    if not op.mapper.startswith("fundp_"):
        return None
    number = int(op.mapper[6:])
    fields, result = op.request.model_fields, {}
    for single, multiple, value in (("fundCode", "fundCodes", "510300" if number in MARKET | {226, 231, 270, 271, 272} else "110011"),
                                     ("benchmarkIndexCode", "benchmarkIndexCodes", "000300"),
                                     ("industryCode", "industryCodes", "370000"),
                                     ("conceptCode", "conceptCodes", "CLS82591")):
        if single in fields:
            result[single] = value
        elif multiple in fields:
            result[multiple] = [value]
    for name, value in (("fundManagerName", "张三"), ("matchType", 1), ("threshold", 40)):
        if name in fields:
            result[name] = value
    if "pageNum" in fields:
        result.update(pageNum=1, pageSize=100)
    if number in {262, 268}:
        result.pop("industryCodes", None)
        result.pop("industryCode", None)
        result["industryCode" if "industryCode" in fields else "industryCodes"] = "25" if "industryCode" in fields else ["25"]
        if number == 268:
            result.update(matchType=4, threshold=20)
    if number == 251:
        result["fundManagerName"] = "张坤"
    if number in MARKET and "beginDate" in fields:
        result.update(beginDate="2026-10-29", endDate="2026-10-30")
    return result


def source_params(op, request):
    if not op.mapper.startswith("fundp_"):
        return None
    number = int(op.mapper[6:])
    values = request.model_dump(mode="json", exclude_none=True)
    if number not in MARKET:
        return {"query_json": json.dumps(values, ensure_ascii=False, separators=(",", ":"))}
    params = {"page": values.get("pageNum", 1), "page_size": values.get("pageSize", 100)}
    for outer, inner in (("fundCode", "fund_code"), ("beginDate", "start_date"), ("endDate", "end_date")):
        if outer in values:
            params[inner] = values[outer]
    if values.get("fundCodes"):
        params["fund_codes"] = ",".join(values["fundCodes"])
    return params


def map_response(op, request, body):
    if not op.mapper.startswith("fundp_"):
        return None
    number = int(op.mapper[6:])
    expected_source = "market" if number in MARKET else "ifund_products"
    version = body.get("method_version") if isinstance(body, dict) else None
    versions = [version] if isinstance(version, str) else version
    valid_version = (isinstance(versions, list) and 1 <= len(versions) <= 20 and
                     all(isinstance(item, str) and 0 < len(item.strip()) <= 200 for item in versions))
    if not isinstance(body, dict) or body.get("source") != expected_source or not valid_version:
        raise APIError(503, 50302, "基金产品来源或计算版本不符合合同")
    items, total = body.get("items"), body.get("total")
    page, size = getattr(request, "pageNum", 1), getattr(request, "pageSize", 100)
    if not isinstance(items, list) or type(total) is not int or total < len(items) or type(body.get("page")) is not int or type(body.get("page_size")) is not int or body.get("page") != page or body.get("page_size") != size:
        raise APIError(503, 50302, "基金产品分页不符合合同")
    if len(items) > size:
        raise APIError(503, 50302, "基金产品超出页长")
    selections = {}
    for single, multiple in (("fundCode", "fundCodes"), ("benchmarkIndexCode", "benchmarkIndexCodes"),
                             ("industryCode", "industryCodes"), ("conceptCode", "conceptCodes")):
        selected = getattr(request, multiple, None) or ([getattr(request, single)] if getattr(request, single, None) else [])
        if selected:
            selections[single] = set(selected)
    try:
        rows = [op.row.model_validate(row).model_dump(mode="json", exclude_none=True) for row in items]
    except (ValueError, TypeError) as exc:
        raise APIError(503, 50301, "基金产品事实或类型未通过核验") from exc
    for row in rows:
        if any(row.get(field) not in selected for field, selected in selections.items()):
            raise APIError(503, 50301, "基金产品身份与请求不符")
        if any(type(value) in (float, int) and not math.isfinite(value) for value in row.values()):
            raise APIError(503, 50301, "基金产品含无效数值")
    data_schema = REFERENCE[number]["responseSchema"]["properties"]["data"]
    if data_schema.get("type") == "object":
        if not rows:
            raise APIError(404, 40402, "未找到基金产品")
        if total != 1 or len(rows) != 1:
            raise APIError(503, 50301, "基金产品单值身份不唯一")
        return {"code": 0, "message": "ok", "data": rows[0]}
    if not op.paginated and total != len(rows):
        raise APIError(503, 50301, "基金产品查询超出完整返回范围")
    result = {"code": 0, "message": "ok", "data": rows}
    if op.paginated:
        result.update(pageNum=page, pageSize=size, totalCount=total)
    return result
