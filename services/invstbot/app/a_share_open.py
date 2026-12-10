# -*- coding: utf-8 -*-
"""A 股日线和实时报价适配。

只服务这两类读取。查询参数用 ``code``，日线小数保持上游 JSON 字符串。
实时 ``close`` 按当次响应的原类型保留。``last``、``change``、``change_percent``
不是实时源字段。
"""
from __future__ import annotations

from typing import Any

from .market_time import BEIJING_TZ, normalize_quote_as_of
from .open_financedb import (
    DatasetRows,
    OpenFinanceDbClient,
    OpenFinanceDbError,
)
from .tasksdk.symbols import tencent_symbol

REALTIME_DATASET = "rt_k"
DAILY_DATASET = "daily"
REALTIME_BATCH = 20
_DAILY_PAGE_CAP = 5

UNAVAILABLE_REALTIME_FIELDS = {
    "last": "源没有 last，适配层把 close 的原值放到 last，没有改类型",
    "change": "源没有该字段",
    "change_percent": "源没有该字段",
    "market_cap": "源没有该字段",
}

_PASSTHROUGH_RT_KEYS = (
    "ts_code",
    "name",
    "pre_close",
    "open",
    "high",
    "low",
    "close",
    "vol",
    "amount",
    "num",
    "ask_price1",
    "ask_volume1",
    "bid_price1",
    "bid_volume1",
    "source_time",
    "collected_at",
    "source",
    "source_layer",
    "age_seconds",
    "stale",
)


def a_share_equity_open_code(symbol: str) -> str | None:
    """把对外代码收成 ``600000.SH``。指数、ETF、港美股返回 None，留给 fin-data。"""
    raw = (symbol or "").strip()
    if not raw:
        return None
    if raw.upper().endswith(".SI"):
        return None
    low = raw.lower()
    if low.startswith(("hk", "us")):
        return None
    prefix = ""
    body = raw
    if low.startswith(("sh", "sz", "bj")) and (len(low) == 2 or not low[2].isalpha()):
        prefix = low[:2]
        body = raw[2:]
    head = body.split(".", 1)[0]
    digits = "".join(ch for ch in head if ch.isdigit())
    if len(digits) < 6:
        return None
    digits = digits[-6:]
    if prefix == "sh":
        if digits.startswith(("60", "68", "69")):
            return f"{digits}.SH"
        return None
    if prefix == "sz":
        if digits.startswith(("00", "30")) and not digits.startswith("399"):
            return f"{digits}.SZ"
        return None
    if prefix == "bj":
        return f"{digits}.BJ"
    if digits.startswith(("60", "68", "69")):
        return f"{digits}.SH"
    if digits.startswith(("4", "8")):
        return f"{digits}.BJ"
    if digits.startswith(("00", "30")) and not digits.startswith("399"):
        return f"{digits}.SZ"
    return None


def _tencent_for(open_code: str, original: str) -> str:
    low = (original or "").strip().lower()
    if low.startswith(("sh", "sz", "bj")):
        return low
    return tencent_symbol(open_code, "A")


def _client(client: OpenFinanceDbClient | None) -> OpenFinanceDbClient:
    return client or OpenFinanceDbClient()


def map_realtime_row(row: dict[str, Any], *, original_symbol: str) -> dict[str, Any]:
    """保留实时行的 JSON 类型。涨跌额和涨跌幅留空，不用 0。"""
    close = row.get("close")
    item: dict[str, Any] = {
        "symbol": _tencent_for(str(row.get("ts_code") or original_symbol), original_symbol),
        "last": close,
        "last_from": "close",
        "prev_close": row.get("pre_close"),
        "change": None,
        "change_percent": None,
        "time": normalize_quote_as_of(
            row.get("source_time") or row.get("collected_at"), naive_tz=BEIJING_TZ
        ),
        "as_of": normalize_quote_as_of(
            row.get("source_time") or row.get("collected_at"), naive_tz=BEIJING_TZ
        ),
        "quote_source": "open_financedb:rt_k",
        "unavailable_fields": dict(UNAVAILABLE_REALTIME_FIELDS),
    }
    for key in _PASSTHROUGH_RT_KEYS:
        if key in row:
            item[key] = row[key]
    return item


def fetch_realtime_quotes(
    symbols: list[str],
    *,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, Any]:
    """按最多 20 个代码分批读 ``rt_k``。任一批失败或出现 missing_codes 时 ``partial`` 为真。"""
    ordered: list[str] = []
    originals: dict[str, str] = {}
    for raw in symbols:
        code = a_share_equity_open_code(raw)
        if not code or code in originals:
            continue
        originals[code] = raw
        ordered.append(code)
    http = _client(client)
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    failed: list[dict[str, Any]] = []
    partial = False
    for start in range(0, len(ordered), REALTIME_BATCH):
        chunk = ordered[start : start + REALTIME_BATCH]
        try:
            payload = http.get_realtime(REALTIME_DATASET, chunk)
        except OpenFinanceDbError as exc:
            partial = True
            failed.append(
                {
                    "codes": list(chunk),
                    "status": exc.status,
                    "error_code": exc.error_code,
                }
            )
            continue
        if not isinstance(payload, dict):
            partial = True
            failed.append({"codes": list(chunk), "status": None, "error_code": "bad_payload"})
            continue
        chunk_missing = [
            str(code)
            for code in (payload.get("missing_codes") or [])
            if isinstance(code, str)
        ]
        if payload.get("status") == "partial" or chunk_missing:
            partial = True
        for code in chunk_missing:
            if code not in missing:
                missing.append(code)
        returned: set[str] = set()
        for row in payload.get("rows") or []:
            if not isinstance(row, dict):
                continue
            ts_code = row.get("ts_code")
            if isinstance(ts_code, str):
                returned.add(ts_code)
            rows.append(
                map_realtime_row(
                    row,
                    original_symbol=originals.get(str(ts_code), chunk[0]),
                )
            )
        for code in chunk:
            if code not in returned and code not in chunk_missing:
                partial = True
                missing.append(code)
    by_symbol = {
        str(row.get("symbol") or "").strip().lower(): row
        for row in rows
        if str(row.get("symbol") or "").strip()
    }
    return {
        "dataset_id": REALTIME_DATASET,
        "source": "open_financedb:rt_k",
        "items": rows,
        "items_by_symbol": by_symbol,
        "partial": partial,
        "missing_codes": missing,
        "failed_batches": failed,
        "unavailable_fields": dict(UNAVAILABLE_REALTIME_FIELDS),
    }


def fetch_daily_rows(
    symbol: str,
    *,
    start: str | None = None,
    end: str | None = None,
    limit: int = 250,
    client: OpenFinanceDbClient | None = None,
) -> list[dict[str, Any]]:
    """读 ``daily``。``code`` 精确匹配。小数串不会转成 float。"""
    code = a_share_equity_open_code(symbol)
    if not code:
        raise OpenFinanceDbError("not an A-share equity")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise OpenFinanceDbError("limit out of range")
    http = _client(client)
    # 在线核对：不带日期和带 start/end 时，第一页都是窗口内较新的交易日。
    # 只要凑满 limit 就停止，避免把更旧的游标页当成同一批成功结果。
    collected: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_DAILY_PAGE_CAP):
        page_limit = min(1000, limit - len(collected))
        if page_limit < 1:
            break
        page: DatasetRows = http.get_rows(
            DAILY_DATASET,
            code=code,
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
        raise OpenFinanceDbError("daily page cap reached", error_code="page_cap")
    collected.sort(key=lambda row: str(row.get("trade_date") or row.get("date") or ""))
    return collected[-limit:]
