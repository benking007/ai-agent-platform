# -*- coding: utf-8 -*-
"""工作流 data_api 里已经逐列核对过的只读请求。

对得上的请求走 OpenFinanceDbClient，小数保持上游原类型。
对不上的请求返回 None，调用方继续用原来的 fin-data 路径。
"""
from __future__ import annotations

from typing import Any

from ..a_share_open import (
    REALTIME_BATCH,
    REALTIME_DATASET,
    a_share_equity_open_code,
    map_realtime_row,
)
from ..open_financedb import OpenFinanceDbClient, OpenFinanceDbError
from ..open_same_name import (
    legacy_path_for,
    open_dataset_ids,
    open_read_or_none,
    route_for_path,
)

DAILY_PATH = "/v1/datasets/daily/rows"
DAILY_LEGACY = "/api/v1/findata/stock/quote/daily"
REALTIME_PATH = "/v1/realtime/rt_k"
REALTIME_LEGACY = "/api/v1/realtime/quotes"

_DAILY_PARAMS = frozenset(
    {
        "code",
        "ts_code",
        "symbol",
        "symbols",
        "start",
        "end",
        "start_date",
        "end_date",
        "trade_date",
        "fields",
        "limit",
    }
)
_REALTIME_PARAMS = frozenset(
    {"codes", "code", "ts_code", "symbol", "symbols", "fields", "limit"}
)


def is_open_workflow_path(path: str) -> bool:
    """画布可以选、运行期可以跑的开放库 GET 路径。"""
    from ..open_cutover import is_open_get_path

    if is_open_get_path(path):
        return True
    text = str(path or "").strip()
    if text == REALTIME_PATH:
        return True
    prefix = "/v1/datasets/"
    suffix = "/rows"
    if not (text.startswith(prefix) and text.endswith(suffix)):
        return False
    dataset_id = text[len(prefix) : -len(suffix)]
    return dataset_id == "daily" or dataset_id in open_dataset_ids()


def legacy_fin_path(path: str) -> str | None:
    """开放路径在对不上时退回的 fin-data 路径。"""
    text = str(path or "").strip()
    if text == DAILY_PATH:
        return DAILY_LEGACY
    if text == REALTIME_PATH:
        return REALTIME_LEGACY
    return legacy_path_for(text)


def workflow_open_payload(
    path: str,
    params: dict[str, Any] | None,
    *,
    client: OpenFinanceDbClient | None = None,
) -> dict[str, Any] | None:
    """返回开放库载荷。None 表示这次仍走 fin-data。"""
    text = str(path or "").strip()
    query = params if isinstance(params, dict) else {}
    if text in {DAILY_PATH, DAILY_LEGACY}:
        return _daily(query, client)
    if text == REALTIME_PATH:
        return _realtime(query, client)
    if route_for_path(text) is None:
        return None
    return open_read_or_none(text, query, client=client)


def _symbols(params: dict[str, Any], names: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for name in names:
        value = params.get(name)
        if value is None:
            continue
        parts = value if isinstance(value, list) else str(value).split(",")
        for part in parts:
            text = str(part).strip()
            if text and text not in found:
                found.append(text)
    return found


def _window(params: dict[str, Any]) -> tuple[str | None, str | None]:
    start = params.get("start") or params.get("start_date") or params.get("trade_date")
    end = params.get("end") or params.get("end_date") or params.get("trade_date")
    start_text = str(start).strip() if start is not None else ""
    end_text = str(end).strip() if end is not None else ""
    return start_text or None, end_text or None


def _limit(value: Any, *, default: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        if isinstance(value, str) and value.isdigit():
            value = int(value)
        else:
            raise OpenFinanceDbError("limit out of range")
    if value < 1 or value > 1000:
        raise OpenFinanceDbError("limit out of range")
    return value


def _keep_fields(rows: list[dict[str, Any]], fields: Any) -> list[dict[str, Any]]:
    if fields is None or fields == "":
        return rows
    if not isinstance(fields, str):
        raise OpenFinanceDbError("fields must be a string")
    wanted = [part.strip() for part in fields.split(",") if part.strip()]
    if not wanted:
        return rows
    return [{key: row.get(key) for key in wanted if key in row} for row in rows]


def _daily(
    params: dict[str, Any], client: OpenFinanceDbClient | None
) -> dict[str, Any] | None:
    if any(key not in _DAILY_PARAMS for key in params):
        return None
    symbols = _symbols(params, ("code", "ts_code", "symbol", "symbols"))
    if not symbols or any(a_share_equity_open_code(item) is None for item in symbols):
        return None
    start, end = _window(params)
    limit = _limit(params.get("limit"), default=20)
    from ..a_share_open import fetch_daily_rows

    items: list[dict[str, Any]] = []
    for symbol in symbols:
        items.extend(
            fetch_daily_rows(symbol, start=start, end=end, limit=limit, client=client)
        )
    return {
        "dataset_id": "daily",
        "items": _keep_fields(items, params.get("fields")),
        "decimal_json": "passthrough",
    }


def _realtime(
    params: dict[str, Any], client: OpenFinanceDbClient | None
) -> dict[str, Any] | None:
    if any(key not in _REALTIME_PARAMS for key in params):
        return None
    symbols = _symbols(params, ("codes", "code", "ts_code", "symbol", "symbols"))
    if (
        not symbols
        or len(symbols) > REALTIME_BATCH
        or any(a_share_equity_open_code(item) is None for item in symbols)
    ):
        return None
    http = client or OpenFinanceDbClient()
    originals = {
        code: symbol
        for symbol in symbols
        if (code := a_share_equity_open_code(symbol))
    }
    payload = http.get_realtime(REALTIME_DATASET, list(originals))
    rows = [
        map_realtime_row(
            row,
            original_symbol=originals.get(str(row.get("ts_code") or ""), symbols[0]),
        )
        for row in (payload.get("rows") or [])
        if isinstance(row, dict)
    ]
    if payload.get("status") == "partial" or payload.get("missing_codes"):
        return {
            "dataset_id": REALTIME_DATASET,
            "items": _keep_fields(rows, params.get("fields")),
            "partial": True,
            "missing_codes": list(payload.get("missing_codes") or []),
            "decimal_json": "passthrough",
        }
    return {
        "dataset_id": REALTIME_DATASET,
        "items": _keep_fields(rows, params.get("fields")),
        "partial": False,
        "decimal_json": "passthrough",
    }
