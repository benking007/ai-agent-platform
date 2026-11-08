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
REFERENCE = {item["number"]: item for item in _REFERENCE["operations"] if 223 <= item["number"] <= 274 or item["number"] in {142, 143}}
EXISTING = {232, 233, 235, 236, 237, 239, 243, 245, 246, 249, 250, 253, 256, 257, 258, 261, 266}
MARKET = {224, 225, 226, 227, 228, 229, 230}
NATIVE_COLLECTION = {142, 143, 223, 231, 240, 247, 252, 254, 255, 259, 271, 272, 273,
                     234, 238, 241, 242, 244, 248, 251, 260, 262, 263, 264, 265, 267, 268, 269, 270, 274}
_IDENTITY = {"fundCode", "fundId", "fundName", "fundManagerName", "fundManagerCode", "date", "publishDate",
             "reportDate", "reportPeriodEnd", "endDate", "startDate", "dataTime", "sysTime",
             "benchmarkIndexCode", "benchmarkIndexName", "industryCode", "industryName", "conceptCode", "conceptName"}


REQUIRED_MEASURES = {142: {"holdingAssetAnnual", "holdingNavAnnual"}, 143: {"holdingWeightAnnual"},
    226: {"currentPrice"}, 240: {"benchmarkWeightPct"}, 247: {"avgDailyProfitPer10k", "avg7dYieldAnn"},
    251: {"returnMtd", "return1m", "return3m", "return6m", "returnYtd", "return1y", "return3y", "return5y"},
    252: {"returnTenure", "isIncumbent"}, 254: {"closePrice", "chg", "changePct"},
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
        association = 'industryCodes' if 'industryCodes' in type(self).model_fields else 'conceptCodes'
        if set(type(self).model_fields) >= {'fundCodes', association}:
            if bool(values.get('fundCodes')) == bool(values.get(association)):
                raise ValueError('Provide exactly one fundCodes or association selector')
            if 'minAnnualWeight' in values and not 0 <= values['minAnnualWeight'] <= 100:
                raise ValueError('Annual weight out of range')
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
    143: {"publishDate", "endDate", "fundCode", "fundName", "conceptCode", "conceptCategory", "conceptName",
          "holdingWeightAnnual"},
    142: {"publishDate", "endDate", "fundCode", "fundName", "industryCode", "industryName", "industryLevel",
          "holdingAssetAnnual", "holdingNavAnnual"},
    234: {"fundCode", "relatedFundCode", "relationType", "endDate"},
    238: {"fundCode", "fundName", "subscribeLimit", "remark"},
    243: {"fundCode", "publishDate", "executeDate", "isExecuted", "dataSource", "chargeCategoryDesc", "chargeRateMin", "chargeRateMax", "chargeUnit",
          "chargeRangeDesc", "chargeDesc", "chargeDivisionDesc", "chargeCriteria1Desc", "chargeCriteria1Unit",
          "chargeCriteriaRangeStart1", "chargeCriteriaRangeEnd1", "isIncludeRangeStart1",
          "chargeCriteria2Desc", "chargeCriteria2Unit", "chargeCriteriaRangeStart2", "chargeCriteriaRangeEnd2",
          "isIncludeRangeStart2"},
    241: {"fundCode", "description"},
    242: {"fundCode", "fundName", "awardName", "awardOrgName", "awardObjectTypeCode", "publishDate"},
    244: {"fundCode", "fundName", "companyName", "companyNameFull", "establishDate"},
    248: {"fundCode", "date"} | {"return"+suffix+peer for suffix in
          ("1w", "1m", "3m", "6m", "1y", "3y", "5y", "Ytd") for peer in ("", "PeerAvg")},
    251: {"fundManagerName", "returnMtd", "returnYtd", "return1m", "return3m", "return6m", "return1y", "return3y", "return5y"},
    252: {"fundCode", "fundManagerName", "tenureStartDate", "tenureEndDate", "isIncumbent", "returnTenure"},
    262: {"fundCode", "industryCode", "industryName", "holdingRatioLatest"},
    263: {"fundCode", "conceptCode", "conceptName", "holdingWeightLatest", "holdingWeightAnnual"},
    264: {"fundCode", "industryCode", "industryName", "holdingRatioLatest"},
    265: {"fundCode", "publishDate", "reportDate", "infoSource", "infoSourceCode", "holderCount", "avgHoldingShare",
          "instHoldingShare", "instHoldingRatio", "retailHoldingShare", "retailHoldingRatio",
          "staffHoldingShare", "staffHoldingRatio"},
    266: {"fundCode", "endDate", "beginShare", "subscribeShare", "redeemShare", "endShare"},
    267: {"fundCode", "conceptCode", "conceptName", "endDate", "holdingWeightLatest", "holdingWeightAnnual"},
    260: {"fundCode", "date", "holdingFundCode", "holdingShares", "holdingValue", "holdingRatio"},
    268: {"fundCode", "industryCode", "industryName", "holdingRatioLatest"},
    269: {"fundCode", "stockCode", "endDate", "returnYtd", "marketCap"},
    270: {"fundCode", "fundName", "prevTradeDate", "nav", "navPerCreationUnit", "cashBalance", "estimatedCashComponent",
          "creationUnit", "subscribeShareLimit", "redeemShareLimit", "dailySubscribeLimitPerAccount",
          "dailyRedeemLimitPerAccount", "netSubscribeShareLimit", "netRedeemShareLimit", "iopvPublishDesc",
          "isIopvPublished", "isSubscribeAllowed", "isRedeemAllowed"},
    274: {"fundCode", "reportPeriodEnd", "reportType", "publishDate", "navPerShareEnd", "navEnd",
          "profitExclFairValueChange", "profitCurrent", "profitPerShareWeightedAvg", "fairValueChangeIncome"},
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
        143: "独立full-domestic-etf-portfolio-current-cls-nav-association-v1：真实治理ETF身份及完整年/中报所有股票明细，匹配官网CLS完整所属板块快照聚合披露NAV比例，C01仅原生CLS代码；当前所属板块观察非历史PIT、持仓关联不等于专门跟踪该主题。完整官方ETF目录逐成员解释后原子发布，同一代支持基金正向/概念反向、年/中报权重下限和索引分页；未披露/不适用留真实ledger，missing阻塞发布不假空。",
        142: "独立annual-full-domestic-portfolio-current-sw1-gross-assets-v1：完整官方目录治理ETF，真实完整年度股票明细公允价值/报告总资产计算行业占比；同时保留披露NAV比，当前申万一级分类非历史PIT。严格年报下限过滤；不把NAV作总资产、不推定主题跟踪，基金正向和行业反向共用完整分母原子版本；missing/陈旧阻塞发布不假空。",
        238: "仅当前申购上限(CNY元)和原始申赎状态remark；不把抓取日/状态冒充变更日期/类型。历史日期筛选未实现。",
        241: "仅当前投资范围原文description，不猜投资标的编码/比例上下限/合同生效或公告日。",
        242: "中国证券报颁奖机构第22届基金业金牛奖完整28产品获奖名单，发行人档案真实代码/产品名称精确匹配；实际发布日期2025-12-31，不编不存在的奖项/机构内部编号，不把星级评级当奖项。不承诺未接入届次的全部获奖历史。",
        244: "仅真实canonical基金公司外键、公司名称及成立日，不制造公司评价得分、经验阈值或规模排名。",
        248: "源定义东方财富同类平均曲线，按共同观测日计算可覆盖的1周/1月/3月/6月/1年/3年/5年/今年以来区间收益；自然月向前取不超过7天的最近观测。无分类编码、分母人数、alpha/风险分或未知全期指标。",
        252: "原始F10完整管理团队任职列表，保留联合管理团队，不拆分个人业绩；明确任免日期、至今状态及实际披露任期百分比回报。全平台active基金缓存齐全后才物化全局姓名筛选；无原始发布日期不提供date，不能当个人PIT业绩历史。",
        251: "独立em-current-fund-cohort-equalweight方法：唯一公开经理ID+精确姓名+当前全部在管基金同一曲线全集，计算各基金区间收益后等权，不是个人实绩；不丢缺值基金，不假造发布日期，日期筛选不支持。",
        262: "对完整active基金逐只核验：有实际披露者进入适格子集；完整官方索引尚未披露/实际成立日晚于已完成报告期者独立eligibility ledger留证据和分母，不能当零暴露。抓取失败仍阻塞。原始行业码/NAV占比，不冒充申万或全市场数据完整。",
        263: "独立verified-disclosed-portfolio-current-ths-nav-weight-v2：真实年报/中报明确全部股票明细，按当前THS完整成员快照聚合披露NAV占比，非CLS编码，不回灌历史PIT；完整active基金逐只核验后，仅有实际披露的适格子集原子发布，尚未披露/不适用独立留证据及分母，抓取失败阻塞。主题重叠不重复计单只股票，跨主题占比可重叠。",
        264: "最新实际披露行业NAV百分比，行业码/名保持源原值（QDII可为GICS），不猜申万/中信/内部分类代码，也不把NAV分母冒充总资产分母，不伪造公告日。",
        265: "发行人年报/中报的明确份额单位表：户数、户均份额、机构/个人精确份额及占比、明确从业人员份额及占比；实际公告日与报告期，严格份额类别。旧F10含ETF联接的内部持有不冒充员工；无真实日期的旧快照不接受历史条件。",
        267: "真实完整发行人组合×当前THS成员，独立NAV权重；matchType1/3为最新年报/中报披露，季度只有前十不能冒充全量故matchType2未就绪。支持来源证明的ETF/LOF/REIT角色筛选，不由名字猜ETF；最多完整返回5000条，超出拒绝。",
        268: "仅matchType=4最新披露NAV比；完整active目录逐只核验适格/尚未披露/不适用并留证据，反查仅实际已披露子集，分母明示且抓取失败阻塞。其他分母/穿透/isETF未有证据的筛选返回50301。",
        269: "独立disclosed-stock-unadjusted-price-ytd-v1：最近实际已披露持仓的原始symbol确认A/HK角色，再按本年初前最近10日内收盘至最新7日内收盘计算未复权价格涨幅；不推断交易所，不含现金分红总收益，endDate为价格截止日。年内IPO无年初基准则省略YTD，改仅返回同日daily_basic原值总市值（万元×10000转元）；不猜上市首日涨幅或行业涨幅。",
        270: "SSE官方PCF头；昨净值/现金差额对应prevTradeDate，当前预估现金独立；有效交易日不冒充publishDate，历史公告日期筛选未实现。份额为份、金额元。",
        274: "发行人真实季度PDF报告3.1财务表，严格主代码/份额类别列、人民币元、公告日和报告期；已实现收益/当期利润/加权每份利润/净资产/单位NAV及由利润差额算实际公允价值变动。支持旧精确季末NAV子集缓存，但完整季度财务须quarter-report采集；不把半年/全年累计利润冒充季度利润。",
        234: "实际发行人报告产品概况明确列出的同级份额代码关联(relationType=10)，截止日为实际报告期；不靠名称猜ETF联接，不伪造新增份额生效/变更日。",
        260: "实际发行人定期报告中基金投资表，份额份/公允价值人民币元/NAV占比百分数；保留明确披露的前十名边界，不声称完整穿透持仓。联合份额共用报告组合，不按各份额净资产擅自拆分。",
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
_fee_entry = REFERENCE[243]
_fee_row_schema = _fee_entry["responseSchema"]["properties"]["data"]["items"]
_fee_row_schema = {**_fee_row_schema, "properties": {key: value for key, value in _fee_row_schema["properties"].items()
                                                   if key in ADDITIONAL_FIELDS[243]}}
_fee_request = _model("FundTierFeeRequest", _fee_entry["requestSchema"], ProductRequest, request=True)
_fee_row = _model("FundTierFeeRow", _fee_row_schema, ProductRow)
_fee_row.__fund_product__ = 243
OVERRIDES["list_fund_fee_structures"] = dict(request=_fee_request, row=_fee_row, mapper="fundp_243",
    source_path="/fund-products/243", description="实际披露原始认购/申购/赎回阶梯费率，明确金额或持有期区间、端点包含性、%或元；不混用渠道优惠。独立原始费率调整公告提供实际发布日期、执行日期与调整后管理/托管年费率，历史日期过滤按公告日。无真实日期的当前阶梯快照拒绝历史条件，未知公告格式不猜。")
_performance_fields = {"fundCode", "endDate"} | {
    prefix+suffix for prefix in ("return", "returnAnn", "returnSimpleAnn", "volatilityAnn",
        "volatilityDownsideAnn", "maxDrawdown", "beta", "sharpeRatio", "sortinoRatio", "calmarRatio",
        "omegaRatio", "informationRatio", "treynorRatio", "m2Ratio", "trackingError")
    for suffix in ("1w", "1m", "3m", "6m", "1y", "3y", "5y", "Ytd")}
_performance_schema = REFERENCE[253]["responseSchema"]["properties"]["data"]["items"]
_performance_schema = {**_performance_schema, "properties": {
    key: value for key, value in _performance_schema["properties"].items() if key in _performance_fields}}
_performance_row = _model("FundCalculatedPerformanceRow", _performance_schema, ProductRow)
_performance_row.__fund_product__ = 253
OVERRIDES["get_fund_performance_attribution"] = dict(row=_performance_row, mapper="fundp_253",
    source_path="/fund-products/253", description="独立aligned-adjusted-nav-benchmark-calendar-risk-v3-rf0-252：真实复权NAV与明确指数角色共同日期，日历区间收益/几何及简单年化，样本日波动年化252、无风险0，最大回撤、下行波动、beta、夏普/索提诺/卡玛/欧米伽、跟踪误差/信息/特雷诺/M2。少于20日不提供风险比率；起止覆盖、有限数及分母核验。不冒充未知选股择时归因或供应商模型。")
_share_schema = REFERENCE[266]["responseSchema"]["properties"]["data"]["items"]
_share_schema = {**_share_schema, "properties": {k: v for k, v in _share_schema["properties"].items()
                                               if k in ADDITIONAL_FIELDS[266]}}
_share_row = _model("FundReportedShareFlowRow", _share_schema, ProductRow)
_share_row.__fund_product__ = 266
OVERRIDES["list_fund_shares"] = dict(row=_share_row, request=MODELS[266][0], mapper="fundp_266",
    source_path="/fund-products/266", description="发行人实际季度报告开放式基金份额变动表，按明确A/Y等份额类别列取期初、实际申购、实际赎回、期末，单位份；不以总份额差额推测申赎。拆分、转换、红利再投等未单列则不猜。")


def example_for(op):
    """Valid minimal selector examples; original examples sometimes violate XOR."""
    if not op.mapper.startswith("fundp_"):
        return None
    number = int(op.mapper[6:])
    fields, result = op.request.model_fields, {}
    for single, multiple, value in (("fundCode", "fundCodes", "159919" if number == 226 else "510300" if number in MARKET | {231, 270, 271, 272} else "110011"),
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
    if number in {142, 143}:
        result.pop('industryCodes', None)
        result.pop('conceptCodes', None)
        result['fundCodes'] = ['510300']
    if number in {263, 267}:
        if 'conceptCode' in fields:
            result['conceptCode'] = '885338.TI'
        elif 'conceptCodes' in fields:
            result['conceptCodes'] = ['885338.TI']
        if number == 267:
            result['threshold'] = 10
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
    page, size = getattr(request, "pageNum", 1), (5000 if number == 267 else getattr(request, "pageSize", 100))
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
