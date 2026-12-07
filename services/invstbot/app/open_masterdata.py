# -*- coding: utf-8 -*-
"""主数据和财务报表的只读适配。

只服务这一批里的同名数据集。查询参数是 ``code``、``start``、``end``。
行内小数、整数字符串和 null 保持上游 JSON 类型，不转成 float。
指数、港股、美股、周线月线、ETF 日线不经过这里。
"""
from __future__ import annotations

from typing import Any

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
}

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
}


def _client(client: OpenFinanceDbClient | None) -> OpenFinanceDbClient:
    return client or OpenFinanceDbClient()


def _require_dataset(dataset_id: str) -> str:
    if dataset_id not in DATE_FIELD:
        raise OpenFinanceDbError("dataset is outside this batch")
    return dataset_id


def _sort_key(dataset_id: str, row: dict[str, Any]) -> str:
    return str(row.get(DATE_FIELD[dataset_id]) or "")


def fetch_point(
    dataset_id: str,
    *,
    code: str,
    start: str | None = None,
    end: str | None = None,
    limit: int = 20,
    client: OpenFinanceDbClient | None = None,
    ignored: dict[str, str] | None = None,
) -> dict[str, Any]:
    """按代码读一页或几页。凑满 ``limit`` 即停，小数保持原类型。"""
    dataset_id = _require_dataset(dataset_id)
    cleaned = (code or "").strip()
    if not cleaned:
        raise OpenFinanceDbError("code required")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise OpenFinanceDbError("limit out of range")
    http = _client(client)
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    partial = False
    for _ in range(POINT_PAGE_CAP):
        page_limit = min(_PAGE_LIMIT, limit - len(collected))
        if page_limit < 1:
            break
        page: DatasetRows = http.get_rows(
            dataset_id,
            code=cleaned,
            start=start,
            end=end,
            cursor=cursor,
            limit=page_limit,
        )
        collected.extend(page.rows)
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
            "code": cleaned,
            "start": start,
            "end": end,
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
