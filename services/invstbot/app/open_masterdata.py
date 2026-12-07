# -*- coding: utf-8 -*-
"""已经核对过字段的同名数据集读取。

查询参数是 ``code``、``start``、``end``。没有 ``code`` 的表可以不传代码。
行内小数、整数字符串和 null 保持上游 JSON 类型，不转成 float。
指数、港股、美股、周线月线、ETF、贵金属不经过这里。
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from .open_financedb import DatasetRows, OpenFinanceDbClient, OpenFinanceDbError

POINT_PAGE_CAP = 5
FULL_PAGE_CAP = 50
_PAGE_LIMIT = 1000

DATE_FIELD = {
    "stock_basic": "list_date",
    "stock_company": "setup_date",
    "daily_basic": "trade_date",
    "fina_indicator": "end_date",
    "income": "end_date",
    "balancesheet": "end_date",
    "cashflow": "end_date",
    "dividend": "ann_date",
    "share_float": "ann_date",
    "repurchase": "ann_date",
    "fund_basic": "list_date",
    "fund_nav": "nav_date",
    "fund_portfolio": "end_date",
    "fund_div": "ann_date",
    "block_trade": "trade_date",
    "top_list": "trade_date",
    "shibor": "date",
    "shibor_lpr": "date",
    "yc_cb": "trade_date",
    "cn_pmi": "month",
    "margin": "trade_date",
    "margin_detail": "trade_date",
    "margin_secs": "trade_date",
    "stk_limit": "trade_date",
    "limit_list_d": "trade_date",
    "limit_step": "trade_date",
    "limit_cpt_list": "trade_date",
    "limit_list_ths": "trade_date",
    "cyq_chips": "trade_date",
    "cyq_perf": "trade_date",
    "cb_basic": "list_date",
    "cb_issue": "ann_date",
    "cb_call": "ann_date",
    "cb_price_chg": "change_date",
    "cb_daily": "trade_date",
    "cb_factor_pro": "trade_date",
    "fut_basic": "list_date",
    "fut_daily": "trade_date",
    "ft_limit": "trade_date",
    "fut_mapping": "trade_date",
    "fut_wsr": "trade_date",
    "fut_holding": "trade_date",
    "fut_settle": "trade_date",
    "opt_basic": "list_date",
    "fx_obasic": "ts_code",
    "fx_daily": "trade_date",
    "cn_gdp": "quarter",
    "cn_m": "month",
    "sf_month": "month",
    "cn_cpi": "month",
    "cn_ppi": "month",
}

# 这些表可以不带 code。date、month、trade_date、curve_term 都不是查询参数。
OPTIONAL_CODE = frozenset(
    {
        "block_trade",
        "top_list",
        "shibor",
        "shibor_lpr",
        "cn_pmi",
        "margin",
        "margin_detail",
        "margin_secs",
        "stk_limit",
        "limit_list_d",
        "limit_step",
        "limit_cpt_list",
        "limit_list_ths",
        "cb_basic",
        "cb_issue",
        "cb_call",
        "cb_daily",
        "cb_factor_pro",
        "fut_basic",
        "fut_daily",
        "ft_limit",
        "fut_mapping",
        "fut_wsr",
        "fut_holding",
        "fut_settle",
        "opt_basic",
        "fx_obasic",
        "fx_daily",
        "cn_gdp",
        "cn_m",
        "sf_month",
        "cn_cpi",
        "cn_ppi",
    }
)

# 在线样本里对不上、或不能当成查询参数的点。值保持原样，不用 0 填。
NOT_ALIGNED = {
    "stock_basic": (
        "没有 name、list_status、exchange、market、is_hs 查询参数。"
        "名称搜索仍走 fin-data。全量同步在本地丢掉 list_status 为 D 或 P 的行。"
    ),
    "stock_company": "日期列是 setup_date。reg_capital 是小数字符串。",
    "daily_basic": (
        "没有 ts_code、trade_date、period 查询参数。单日用 start=end。"
        "close、pe、pe_ttm、total_mv、turnover_rate 是字符串，不转 float，也不改市值单位。"
    ),
    "fina_indicator": (
        "没有 period 查询参数。日期列是 end_date。"
        "eps、roe、netprofit_margin、debt_to_assets、netprofit_yoy 是字符串。"
        "roa、grossprofit_margin 字段在，样本可为 null，不用 0。"
    ),
    "income": "没有 period 查询参数。日期列是 end_date。金额多为整数字符串或 null，不转 float。",
    "balancesheet": "没有 period 查询参数。日期列是 end_date。金额多为整数字符串或 null。",
    "cashflow": "没有 period 查询参数。日期列是 end_date。金额多为整数字符串或 null。",
    "dividend": "日期列是 ann_date。样本里 cash_div、stk_div 是整数字符串。",
    "share_float": "日期列是 ann_date。按代码查询可能没有行，这不是字段缺失。",
    "repurchase": "日期列是 ann_date。按代码查询可能没有行，这不是字段缺失。",
    "fund_basic": (
        "没有 market、source、ts_code 查询参数。"
        "market、status 是行字段。场内基金在全量结果里本地保留 market=E。"
    ),
    "fund_nav": (
        "日期列是 nav_date，不是 trade_date。"
        "unit_nav、accum_nav 是字符串。没有名为 nav 的字段。"
    ),
    "fund_portfolio": "日期列是 end_date。amount 是整数字符串，持仓市值和占比是小数字符串。",
    "fund_div": "日期列是 ann_date。div_cash 是小数字符串。div_proc 样本值为「实施」。",
    "block_trade": "没有 trade_date 查询参数，单日用 start=end。price、vol、amount 是小数字符串。",
    "top_list": (
        "没有 trade_date 查询参数，单日用 start=end。"
        "close、pct_change 等是小数字符串。某个代码没有行只表示没有上榜。"
    ),
    "shibor": "没有 date 查询参数。窗口用 start/end。on、1w 等期限是小数字符串。",
    "shibor_lpr": "没有 date 查询参数。1y 在样本里是整数字符串，5y 是小数字符串。",
    "yc_cb": "没有 curve_term 查询参数。读出后按 curve_term 原值过滤。yield 保持字符串。",
    "cn_pmi": "没有 month 查询参数。窗口用 start/end，月份格式 YYYYMM。部分 PMI 分项可以为 null。",
    "margin": "余额是整数字符串。没有 trade_date、exchange_id 查询参数。",
    "margin_detail": "余额是整数字符串。没有 trade_date 查询参数。",
    "margin_secs": "没有 trade_date、exchange 查询参数。exchange 是行字段。",
    "stk_limit": "pre_close、up_limit、down_limit 是小数字符串。",
    "limit_list_d": "没有 limit_type 查询参数。涨跌停状态在行字段 limit，样本值为 U。没有 exchange 列。",
    "limit_step": "nums 是整数字符串。没有 nums 查询参数。",
    "limit_cpt_list": "days、up_nums 在样本里是 JSON 整数。pct_chg 是小数字符串。",
    "limit_list_ths": "没有 limit_type、market 查询参数。市场在 market_type。price、pct_chg 是小数字符串。",
    "cyq_chips": "price、percent 是小数字符串。必须带代码。",
    "cyq_perf": "成本分位和 winner_rate 是字符串。必须带代码。",
    "cb_basic": "样本里 exchange 是 SH，不是 SSE。cb_code 可以为 null。conv_price 是小数字符串。",
    "cb_issue": "发行规模是整数字符串。中签率、担保列在，样本行可以为 null。",
    "cb_call": "call_price 是小数字符串。样本里 call_type 是「强赎」。",
    "cb_price_chg": "转股价三列是小数字符串。日期列是 change_date。必须带代码。",
    "cb_daily": "价格是小数字符串。没有 trade_date 查询参数。",
    "cb_factor_pro": "MACD、KDJ、RSI、BOLL 列名带 _bfq 后缀，是小数字符串。",
    "fut_basic": "没有 exchange、fut_code 查询参数。没有 fut_type 列。",
    "fut_daily": "没有名为 change 的列，样本是 change1、change2。价格多为整数字符串，amount 是小数字符串。",
    "ft_limit": "没有 cont、exchange 查询参数。涨跌停价在样本里是整数字符串。",
    "fut_mapping": "只有 ts_code、trade_date、mapping_ts_code。",
    "fut_wsr": "没有 symbol 查询参数，按行字段 symbol 过滤。code=品种简码会空。",
    "fut_holding": "代码参数对得上 symbol，例如 IF2612。持仓量在样本里是 JSON 整数。",
    "fut_settle": "settle 和保证金率是小数字符串。部分费率可以为 null。",
    "opt_basic": "没有 exchange、call_put 查询参数。exercise_price 在样本里是整数字符串。",
    "fx_obasic": "价位差列名是 traget_spread。贵金属代码不走这张表的切换。",
    "fx_daily": "bid、ask 是小数字符串。贵金属代码不走这张表的切换。",
    "cn_gdp": "没有 quarter 查询参数。窗口用 start/end，格式 YYYYQn。金额是字符串。",
    "cn_m": "没有 month 查询参数。M0、M1、M2 是小数字符串。",
    "sf_month": "只有 month、inc_month、inc_cumval、stk_endval。没有贷款、债券等分项列。",
    "cn_cpi": "没有 month 查询参数。指数和同比是字符串。",
    "cn_ppi": "没有 month 查询参数。同比、环比是字符串。",
}


def _client(client: OpenFinanceDbClient | None) -> OpenFinanceDbClient:
    return client or OpenFinanceDbClient()


def _require_dataset(dataset_id: str) -> str:
    if dataset_id not in DATE_FIELD:
        raise OpenFinanceDbError("dataset is outside this batch")
    return dataset_id


def _sort_key(dataset_id: str, row: dict[str, Any]) -> str:
    return str(row.get(DATE_FIELD[dataset_id]) or "")


def same_decimal_text(left: Any, right: Any) -> bool:
    """比较两个原值是否是同一个数。不改写调用方手里的字符串。"""
    text_left = str(left).strip() if left is not None else ""
    text_right = str(right).strip() if right is not None else ""
    if not text_left or not text_right:
        return False
    if text_left == text_right:
        return True
    try:
        return Decimal(text_left) == Decimal(text_right)
    except InvalidOperation:
        return False


def fetch_point(
    dataset_id: str,
    *,
    code: str | None = None,
    start: str | None = None,
    end: str | None = None,
    fields: str | None = None,
    limit: int = 20,
    client: OpenFinanceDbClient | None = None,
    ignored: dict[str, str] | None = None,
    match: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """读若干行。凑满 ``limit`` 即停，小数保持原类型。"""
    dataset_id = _require_dataset(dataset_id)
    cleaned = (code or "").strip()
    if not cleaned and dataset_id not in OPTIONAL_CODE:
        raise OpenFinanceDbError("code required")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise OpenFinanceDbError("limit out of range")
    http = _client(client)
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    partial = False
    for _ in range(POINT_PAGE_CAP):
        page_limit = _PAGE_LIMIT if match is not None else min(_PAGE_LIMIT, limit - len(collected))
        if page_limit < 1:
            break
        page: DatasetRows = http.get_rows(
            dataset_id,
            code=cleaned or None,
            start=start,
            end=end,
            fields=fields,
            cursor=cursor,
            limit=page_limit,
        )
        rows = page.rows
        if match is not None:
            rows = [row for row in rows if match(row)]
        collected.extend(rows)
        if len(collected) >= limit or not page.next_cursor or not page.rows:
            break
        cursor = page.next_cursor
    else:
        partial = True
    collected.sort(key=lambda row: _sort_key(dataset_id, row))
    payload: dict[str, Any] = {
        "dataset_id": dataset_id,
        "items": collected[-limit:],
        "source": f"/v1/datasets/{dataset_id}/rows",
        "query": {
            "code": cleaned or None,
            "start": start,
            "end": end,
            "fields": fields,
            "limit": limit,
        },
        "decimal_json": "passthrough",
        "date_field": DATE_FIELD[dataset_id],
        "not_aligned": NOT_ALIGNED[dataset_id],
    }
    if ignored:
        payload["ignored_params"] = dict(ignored)
    if partial:
        payload["partial"] = True
        payload["error_code"] = "page_cap"
    return payload


def fetch_all_rows(
    dataset_id: str,
    *,
    client: OpenFinanceDbClient | None = None,
    page_limit: int = _PAGE_LIMIT,
    page_cap: int = FULL_PAGE_CAP,
) -> list[dict[str, Any]]:
    """按游标取完整数据集。409 或页数上限直接失败，不把半截结果当成全量。"""
    dataset_id = _require_dataset(dataset_id)
    if (
        not isinstance(page_limit, int)
        or isinstance(page_limit, bool)
        or page_limit < 1
        or page_limit > _PAGE_LIMIT
    ):
        raise OpenFinanceDbError("limit out of range")
    if not isinstance(page_cap, int) or isinstance(page_cap, bool) or page_cap < 1:
        raise OpenFinanceDbError("page cap out of range")
    http = _client(client)
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(page_cap):
        page = http.get_rows(dataset_id, cursor=cursor, limit=page_limit)
        collected.extend(page.rows)
        if not page.next_cursor or not page.rows:
            return collected
        cursor = page.next_cursor
    raise OpenFinanceDbError(
        f"{dataset_id} page cap reached",
        error_code="page_cap",
    )
