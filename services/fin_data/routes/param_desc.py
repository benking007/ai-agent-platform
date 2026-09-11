"""Central OpenAPI Query description templates.

Only used to fill *blank* Query/Path descriptions. Existing wording is never
replaced. Mechanical date templates are YYYYMMDD day-frequency; minute-bar
datetime params must not use them.

Official sources:
- Tushare Pro common input fields (document/2) for dates / fields / limit
- Tushare per-API input tables under the tushare-finance skill reference
"""

from __future__ import annotations

# --- mechanical (Tushare day-frequency / pagination) ---
DESC_START_DATE = "起始日期（含），格式 YYYYMMDD"
DESC_END_DATE = "结束日期（含），格式 YYYYMMDD"
DESC_TRADE_DATE = "交易日，格式 YYYYMMDD"
DESC_LIMIT = "返回条数上限"
DESC_FIELDS = "返回字段列表，逗号分隔"

# --- confirmed official extras (Tushare input tables) ---
DESC_ANN_DATE = "公告日期，格式 YYYYMMDD"
DESC_F_ANN_DATE = "实际公告日期，格式 YYYYMMDD"
DESC_PERIOD = "报告期（每个季度最后一天，格式 YYYYMMDD，如 20171231 年报）"
DESC_COMP_TYPE = "公司类型：1一般工商业 2银行 3保险 4证券"
DESC_REPORT_TYPE = (
    "报告类型：1合并报表（默认）2单季合并 3调整单季合并 "
    "4调整合并 5调整前合并 6母公司报表等"
)
DESC_DATE = "日期，格式 YYYYMMDD"
DESC_OFFSET = "开始行数"
DESC_EXCHANGE = "交易所代码"
DESC_EXCHANGE_OPT = "交易所（SSE/SZSE/CFFEX/DCE/SHFE/CZCE）"
DESC_SYMBOL_FUT = "合约或产品代码"
DESC_START_M = "开始月份，格式 YYYYMM"
DESC_END_M = "结束月份，格式 YYYYMM"
DESC_START_Q = "开始季度（如 2019Q1）"
DESC_END_Q = "结束季度（如 2019Q4）"
DESC_IND_NAME = "指标名"
DESC_HK_CODE = "港交所代码（如 95009）"
DESC_YEAR = "年度"
DESC_START_WEEK = "开始周期（如 202001 表示 2020 年第 1 周）"
DESC_END_WEEK = "结束周期（如 202001 表示 2020 年第 1 周）"
DESC_L1_CODE = "一级行业代码"
DESC_L2_CODE = "二级行业代码"
DESC_L3_CODE = "三级行业代码"
DESC_IS_NEW = "是否最新（默认 Y）"

MECHANICAL = {
    "limit": DESC_LIMIT,
    "start_date": DESC_START_DATE,
    "end_date": DESC_END_DATE,
    "trade_date": DESC_TRADE_DATE,
    "fields": DESC_FIELDS,
}

NAME_TO_TEXT = {
    name: value
    for name, value in globals().items()
    if name.startswith("DESC_") and isinstance(value, str)
}
